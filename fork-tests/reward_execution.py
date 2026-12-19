"""Controlled Polygon Merkl claim executor.

This module is deliberately fail-closed. It can inspect and simulate wallet claims
without a key. Broadcasting requires KRATOS_EXECUTION_ENABLED=true, a signer whose
derived address exactly matches REWARD_WALLET_ADDRESS, and Polygon chain ID 137.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any
from polygon_rpc import connect_polygon_web3, max_gas_price_wei
from private_tx import send_polygon_raw_transaction

MERKL_API = "https://api.merkl.xyz/v4"
PRICE_API = "https://coins.llama.fi/prices/current"
POLYGON_CHAIN_ID = 137
MERKL_DISTRIBUTOR = "0x3Ef3D8bA38EBe18DB133cEc108f4D14CE00Dd9Ae"
POLYGON_NATIVE_PRICE_ID = "coingecko:polygon-ecosystem-token"
ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
PROOF_RE = re.compile(r"^0x[a-fA-F0-9]{64}$")

ERC20_ABI = [
    {"name": "balanceOf", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "transfer", "type": "function", "stateMutability": "nonpayable",
     "inputs": [{"name": "recipient", "type": "address"}, {"name": "amount", "type": "uint256"}],
     "outputs": [{"type": "bool"}]},
]

MERKL_ABI = [{
    "inputs": [
        {"name": "users", "type": "address[]"},
        {"name": "tokens", "type": "address[]"},
        {"name": "amounts", "type": "uint256[]"},
        {"name": "proofs", "type": "bytes32[][]"},
    ],
    "name": "claim",
    "outputs": [],
    "stateMutability": "nonpayable",
    "type": "function",
}]


def _http_json(url: str, timeout: int = 20) -> Any:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "KRATOS-profit-engine/1.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _resolve_wallet(private_key: str, configured_wallet: str = "") -> tuple[str, Any]:
    """Derive the wallet from the Render key and validate an optional configured address."""
    from web3 import Web3
    account = Web3().eth.account.from_key(private_key) if private_key else None
    derived = account.address.lower() if account is not None else ""
    configured = configured_wallet.strip().lower()
    if configured and not ADDRESS_RE.fullmatch(configured):
        raise ValueError("REWARD_WALLET_ADDRESS is malformed")
    if derived and configured and derived != configured:
        raise ValueError("REWARD_WALLET_ADDRESS does not match the execution key")
    return derived or configured, account


def _wallet_rewards(wallet: str) -> list[dict]:
    url = MERKL_API + "/users/" + wallet.lower() + "/rewards?" + urllib.parse.urlencode(
        {"chainId": POLYGON_CHAIN_ID}
    )
    response = _http_json(url)
    if not isinstance(response, list):
        raise ValueError("Merkl wallet endpoint returned an unsupported response shape")
    rows = []
    for chain_entry in response:
        if not isinstance(chain_entry, dict):
            continue
        chain = chain_entry.get("chain") or {}
        if not isinstance(chain, dict) or int(chain.get("id", -1)) != POLYGON_CHAIN_ID:
            continue
        rewards = chain_entry.get("rewards")
        if isinstance(rewards, list):
            rows.extend(row for row in rewards if isinstance(row, dict))
    return rows


def _claimable_rows(wallet: str, rewards: list[dict]) -> list[dict]:
    claimable = []
    for row in rewards:
        token = row.get("token") or {}
        if not isinstance(token, dict):
            continue
        address = token.get("address")
        amount = _decimal(row.get("amount"))
        claimed = _decimal(row.get("claimed"))
        proofs = row.get("proofs")
        decimals = token.get("decimals")
        if not isinstance(address, str) or not ADDRESS_RE.fullmatch(address):
            continue
        if amount is None or claimed is None or amount <= claimed or claimed < 0:
            continue
        if not isinstance(decimals, int) or not 0 <= decimals <= 36:
            continue
        if not isinstance(proofs, list) or not proofs or not all(
            isinstance(proof, str) and PROOF_RE.fullmatch(proof) for proof in proofs
        ):
            continue
        claimable.append({
            "user": wallet,
            "token": address,
            # Merkl expects the cumulative amount, NOT amount minus claimed.
            "amount": int(amount),
            "newly_claimable_raw": int(amount - claimed),
            "proofs": proofs,
            "symbol": token.get("symbol"),
            "decimals": decimals,
        })
    return claimable


def _prices_usd(claimable: list[dict]) -> tuple[dict[str, Decimal], Decimal]:
    keys = [POLYGON_NATIVE_PRICE_ID]
    keys.extend("polygon:" + row["token"].lower() for row in claimable)
    url = PRICE_API + "/" + urllib.parse.quote(",".join(dict.fromkeys(keys)), safe=":,")
    response = _http_json(url)
    coins = response.get("coins") if isinstance(response, dict) else {}
    if not isinstance(coins, dict):
        raise ValueError("Price provider returned no coin map")
    now = __import__("time").time()
    prices: dict[str, Decimal] = {}
    for key in keys:
        coin = coins.get(key) or {}
        price = _decimal(coin.get("price"))
        timestamp = _decimal(coin.get("timestamp"))
        if price is None or price <= 0 or timestamp is None or now - float(timestamp) > 3600:
            continue
        prices[key] = price
    native = prices.get(POLYGON_NATIVE_PRICE_ID)
    if native is None:
        raise ValueError("Fresh POL/USD price unavailable; refusing profitability decision")
    return prices, native


def run_polygon_merkl_claim(*, store=None, run_id: str | None = None, allow_broadcast: bool = False) -> dict:
    """Inspect and simulate a Polygon Merkl claim; broadcasting requires an explicit caller opt-in."""
    configured_wallet = (os.getenv("REWARD_WALLET_ADDRESS") or "").strip()
    private_key = (os.getenv("POLYGON_EXECUTION_PRIVATE_KEY") or "").strip()
    execution_enabled = bool(allow_broadcast) and os.getenv("KRATOS_EXECUTION_ENABLED", "false").lower() == "true"
    wallet = configured_wallet.lower() if ADDRESS_RE.fullmatch(configured_wallet) else ""
    try:
        # Derive the public address inside the worker; never log or return the key.
        wallet, account = _resolve_wallet(private_key, configured_wallet)
        from web3 import Web3
        if not wallet:
            return {"ok": False, "status": "execution_key_or_wallet_address_required",
                    "claimable_count": None, "broadcast": False}
        rewards = _wallet_rewards(wallet)
        claimable = _claimable_rows(wallet, rewards)
        if not claimable:
            result = {"ok": True, "status": "no_verified_polygon_claims",
                      "claimable_count": 0, "broadcast": False, "wallet": wallet}
            return result

        web3, rpc_source = connect_polygon_web3(timeout=20, require_code=(MERKL_DISTRIBUTOR,))
        chain_id = int(web3.eth.chain_id)
        if chain_id != POLYGON_CHAIN_ID:
            raise ValueError(f"RPC chain ID mismatch: expected 137, received {chain_id}")

        prices, pol_price = _prices_usd(claimable)
        gross_usd = Decimal("0")
        priced_claims = []
        for row in claimable:
            price = prices.get("polygon:" + row["token"].lower())
            if price is None:
                raise ValueError("Unpriced reward token; refusing profitability assessment")
            units = Decimal(row["newly_claimable_raw"]) / (Decimal(10) ** row["decimals"])
            row_gross_usd = units * price
            gross_usd += row_gross_usd
            priced_claims.append({"claim": row, "price_usd": price, "units": units, "gross_usd": row_gross_usd})

        contract = web3.eth.contract(
            address=Web3.to_checksum_address(MERKL_DISTRIBUTOR), abi=MERKL_ABI
        )
        users = [Web3.to_checksum_address(row["user"]) for row in claimable]
        tokens = [Web3.to_checksum_address(row["token"]) for row in claimable]
        amounts = [row["amount"] for row in claimable]
        proofs = [[bytes.fromhex(proof[2:]) for proof in row["proofs"]] for row in claimable]
        function = contract.functions.claim(users, tokens, amounts, proofs)

        signer_address = account.address if account is not None else None

        # The read-only simulation uses the reward wallet as msg.sender, matching the
        # documented Merkl restriction against an unauthorised third-party claim sender.
        call_from = Web3.to_checksum_address(wallet)
        if not web3.eth.get_code(Web3.to_checksum_address(MERKL_DISTRIBUTOR)):
            raise ValueError("Merkl distributor has no bytecode on Polygon")
        for token_address in {row["token"].lower() for row in claimable}:
            if not web3.eth.get_code(Web3.to_checksum_address(token_address)):
                raise ValueError("Reward token has no bytecode on Polygon: " + token_address)
        function.call({"from": call_from})
        gas_limit = int(function.estimate_gas({"from": call_from}) * Decimal("1.20"))
        latest = web3.eth.get_block("latest")
        base_fee = latest.get("baseFeePerGas")
        gas_price_cap = max_gas_price_wei()
        if gas_price_cap <= 0:
            raise ValueError("Polygon gas-price ceiling is disabled")
        if base_fee is not None:
            priority = min(int(os.getenv("KRATOS_MAX_PRIORITY_FEE_WEI", "30000000000")), gas_price_cap)
            base_fee=int(base_fee)
            if base_fee+priority>gas_price_cap:
                raise ValueError("Polygon base fee plus priority exceeds the 300 Gwei hard ceiling")
            max_fee=min(base_fee*2+priority,gas_price_cap)
            fee_fields = {"maxPriorityFeePerGas": priority, "maxFeePerGas": max_fee}
            max_fee_per_gas = max_fee
        else:
            gas_price = int(web3.eth.gas_price)
            if gas_price > gas_price_cap:
                raise ValueError("Polygon gas price exceeds the 300 Gwei hard ceiling")
            fee_fields = {"gasPrice": gas_price}
            max_fee_per_gas = gas_price
        # Reward tokens remain in the execution wallet. No treasury transfer is made.
        gas_cost_pol = Decimal(gas_limit * max_fee_per_gas) / Decimal(10**18)
        gas_cost_usd = gas_cost_pol * pol_price
        net_usd = gross_usd - gas_cost_usd
        wallet_native_balance = Decimal(web3.eth.get_balance(call_from)) / Decimal(10**18)
        gas_coverage_sufficient = wallet_native_balance >= gas_cost_pol
        # Persist one auditable assessment per claimable reward. Shared claim gas is
        # allocated by each reward's share of the simulated gross value.
        if store is not None and run_id:
            for item in priced_claims:
                row = item["claim"]
                share = item["gross_usd"] / gross_usd if gross_usd > 0 else Decimal("0")
                allocated_gas_pol = gas_cost_pol * share
                allocated_gas_usd = gas_cost_usd * share
                allocated_net_usd = item["gross_usd"] - allocated_gas_usd
                store.claim_profitability_assessment(run_id, {
                    "wallet_address": wallet, "source": "merkl", "chain_key": "polygon",
                    "reward_id": row.get("campaign_id") or row.get("reward_id") or row["token"].lower(),
                    "token_address": row["token"], "token_symbol": row.get("symbol"),
                    "token_decimals": row["decimals"], "amount_raw": row["newly_claimable_raw"],
                    "amount_units": item["units"], "token_price_usd": item["price_usd"],
                    "gross_reward_usd": item["gross_usd"], "gas_price_wei": max_fee_per_gas,
                    "gas_units": gas_limit, "gas_cost_native": allocated_gas_pol,
                    "native_price_usd": pol_price, "gas_cost_usd": allocated_gas_usd,
                    "net_claim_value_usd": allocated_net_usd,
                    "claimability_status": "claimable_confirmed_by_api",
                    "simulation_status": "eth_call_and_gas_estimate_passed",
                    "verdict": "positive_estimate_after_gas_not_authorization" if allocated_net_usd > 0 else "non_positive_after_gas",
                    "evidence": {
                        "chain_id": POLYGON_CHAIN_ID, "distributor": MERKL_DISTRIBUTOR,
                        "proof_count": len(row.get("proofs") or []),
                        "cumulative_claim_amount_raw": str(row.get("amount")),
                        "claimed_cumulative_raw": str(row.get("claimed")),
                        "newly_claimable_raw": str(row["newly_claimable_raw"]),
                        "gas_limit_includes_20_percent_margin": True,
                        "gas_price_basis": "maxFeePerGas" if base_fee is not None else "gasPrice",
                        "gas_cost_allocation": "proportional_to_gross_reward_usd",
                        "broadcast": False,
                    },
                })
        minimum_net = _decimal(os.getenv("KRATOS_MIN_NET_CLAIM_USD", "0.05")) or Decimal("0.05")
        max_gas_usd = _decimal(os.getenv("KRATOS_MAX_CLAIM_GAS_USD", "0.10")) or Decimal("0.10")

        result = {
            "ok": True, "status": "simulated_only", "wallet": wallet,
            "chain_id": chain_id, "claimable_count": len(claimable),
            "tokens": [{"address": row["token"], "symbol": row["symbol"],
                        "newly_claimable_raw": str(row["newly_claimable_raw"])} for row in claimable],
            "gross_reward_usd": str(gross_usd), "estimated_gas_limit": gas_limit,
            "estimated_gas_cost_pol": str(gas_cost_pol), "estimated_gas_cost_usd": str(gas_cost_usd),
            "estimated_net_usd": str(net_usd), "minimum_net_usd": str(minimum_net),
            "maximum_gas_usd": str(max_gas_usd), "signer_address": signer_address,
            "wallet_native_balance_pol": str(wallet_native_balance),
            "gas_coverage_sufficient": gas_coverage_sufficient,
            "profit_destination": wallet, "broadcast": False,
        }
        if not execution_enabled:
            economically_eligible = gross_usd > 0 and net_usd >= minimum_net and gas_cost_usd <= max_gas_usd and gas_coverage_sufficient
            result["status"] = "simulated_only_economically_eligible" if economically_eligible else "simulated_only_not_economically_eligible"
            result["reason"] = "broadcasting is disabled; simulation result is evidence only"
        elif account is None:
            result["status"] = "blocked_missing_execution_key"
        elif gross_usd <= 0 or net_usd < minimum_net or gas_cost_usd > max_gas_usd:
            result["status"] = "blocked_unprofitable_or_gas_cap"
        else:
            if not gas_coverage_sufficient:
                result["status"] = "blocked_insufficient_native_gas"
                result["reason"] = "Execution wallet cannot cover claim gas"
                if store is not None and run_id:
                    store.artifact(run_id, "reward_execution", "polygon-merkl-execution.json",
                                   json.dumps(result, sort_keys=True, default=str))
                return result
            before_balances = {}
            for row in claimable:
                token_contract = web3.eth.contract(
                    address=Web3.to_checksum_address(row["token"]), abi=ERC20_ABI
                )
                before_balances[row["token"].lower()] = int(
                    token_contract.functions.balanceOf(account.address).call()
                )
            nonce = web3.eth.get_transaction_count(account.address, "pending")
            tx = function.build_transaction({
                "from": account.address, "chainId": POLYGON_CHAIN_ID,
                "nonce": nonce, "gas": gas_limit, **fee_fields,
            })
            signed = account.sign_transaction(tx)
            tx_hash = send_polygon_raw_transaction(signed.raw_transaction,web3)
            receipt = web3.eth.wait_for_transaction_receipt(
                tx_hash, timeout=int(os.getenv("KRATOS_TX_RECEIPT_TIMEOUT_SECONDS", "180"))
            )
            result.update({
                "status": "claim_confirmed" if int(receipt.status) == 1 else "claim_reverted",
                "broadcast": True, "transaction_hash": tx_hash.hex(),
                "block_number": int(receipt.blockNumber), "receipt_status": int(receipt.status),
                "actual_gas_used": int(receipt.gasUsed),
            })
            result["ok"] = int(receipt.status) == 1
            if result["ok"]:
                # No sweep: claimed tokens intentionally remain in the execution wallet.
                result["status"] = "claim_confirmed_profit_retained_in_execution_wallet"
                after_balances = {}
                for token_address in before_balances:
                    token_contract = web3.eth.contract(
                        address=Web3.to_checksum_address(token_address), abi=ERC20_ABI
                    )
                    after_balances[token_address] = int(
                        token_contract.functions.balanceOf(account.address).call()
                    )
                result["received_token_deltas_raw"] = {
                    token: str(max(0, after_balances[token] - before_balances[token]))
                    for token in before_balances
                }
                result["profit_destination"] = account.address


        if store is not None and run_id:
            store.artifact(run_id, "reward_execution", "polygon-merkl-execution.json",
                           json.dumps(result, sort_keys=True, default=str))
        return result
    except Exception as exc:
        result = {"ok": False, "status": "execution_error", "broadcast": False,
                  "error": type(exc).__name__ + ": " + str(exc)[:300], "wallet": wallet}
        if store is not None and run_id:
            store.artifact(run_id, "reward_execution_error", "polygon-merkl-execution-error.json",
                           json.dumps(result, sort_keys=True))
        return result
