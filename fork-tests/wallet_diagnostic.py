"""Read-only Polygon wallet identity, balances, and wallet-specific Merkl rewards."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from web3 import Web3
from wallet_keys import resolve_polygon_execution_key
from polygon_rpc import connect_polygon_web3

MERKL_API = "https://api.merkl.xyz/v4"
PRICE_API = "https://coins.llama.fi/prices/current"
POLYGON_CHAIN_ID = 137
POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
)
ERC20_ABI = [{
    "name": "balanceOf", "type": "function", "stateMutability": "view",
    "inputs": [{"name": "account", "type": "address"}],
    "outputs": [{"type": "uint256"}],
}]


def _http_json(url: str, timeout: int = 18):
    request = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": "KRATOS-wallet-diagnostic/1.0"
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _wallet_from_key(private_key: str) -> str:
    if not private_key:
        raise ValueError("POLYGON_EXECUTION_PRIVATE_KEY is not configured")
    return Web3().eth.account.from_key(private_key).address


def _merkl_rewards(wallet: str):
    url = MERKL_API + "/users/" + wallet.lower() + "/rewards?" + urllib.parse.urlencode(
        {"chainId": POLYGON_CHAIN_ID}
    )
    response = _http_json(url)
    if not isinstance(response, list):
        raise ValueError("Merkl wallet rewards response has an unsupported shape")
    rows = []
    for entry in response:
        if not isinstance(entry, dict):
            continue
        chain = entry.get("chain") or {}
        if isinstance(chain, dict) and int(chain.get("id", -1)) == POLYGON_CHAIN_ID:
            rewards = entry.get("rewards")
            if isinstance(rewards, list):
                rows.extend(row for row in rewards if isinstance(row, dict))
    return rows


def _claimable_summary(rows):
    output = []
    for row in rows:
        token = row.get("token") or {}
        if not isinstance(token, dict):
            continue
        address = token.get("address")
        amount = _decimal(row.get("amount"))
        claimed = _decimal(row.get("claimed"))
        decimals = token.get("decimals")
        proofs = row.get("proofs")
        if not isinstance(address, str) or not Web3.is_address(address):
            continue
        if amount is None or claimed is None or amount <= claimed or claimed < 0:
            continue
        if not isinstance(decimals, int) or not 0 <= decimals <= 36:
            continue
        has_proof = isinstance(proofs, list) and bool(proofs) and all(
            isinstance(proof, str) and re.fullmatch(r"0x[a-fA-F0-9]{64}", proof) is not None
            for proof in proofs
        )
        delta = amount - claimed
        output.append({
            "token_address": Web3.to_checksum_address(address),
            "symbol": token.get("symbol"),
            "decimals": decimals,
            "claimable_raw": str(int(delta)),
            "claimable_units": str(delta / (Decimal(10) ** decimals)),
            "proof_present": has_proof,
            "claimability": "amount_delta_and_proof_present" if has_proof else "amount_delta_but_proof_missing",
        })
    return output


def _connect_polygon():
    return connect_polygon_web3(timeout=12)


def _price_map(addresses):
    keys = ["coingecko:polygon-ecosystem-token"]
    keys.extend("polygon:" + address.lower() for address in addresses)
    url = PRICE_API + "/" + urllib.parse.quote(",".join(dict.fromkeys(keys)), safe=":,")
    try:
        response = _http_json(url, timeout=15)
    except Exception:
        return {}
    coins = response.get("coins", {}) if isinstance(response, dict) else {}
    now = time.time()
    result = {}
    if not isinstance(coins, dict):
        return result
    for key, item in coins.items():
        if not isinstance(item, dict):
            continue
        price, timestamp = _decimal(item.get("price")), _decimal(item.get("timestamp"))
        if price is not None and price > 0 and timestamp is not None and now - float(timestamp) <= 3600:
            result[key] = str(price)
    return result


def run_polygon_wallet_diagnostic(*, store=None, run_id=None):
    """Read-only report; never signs, sends, or claims."""
    wallet = None
    try:
        private_key, key_source = resolve_polygon_execution_key()
        configured = (os.getenv("REWARD_WALLET_ADDRESS") or os.getenv("MERKL_WALLET_ADDRESS") or "").strip()
        wallet = _wallet_from_key(private_key)
        if configured and not Web3.is_address(configured):
            raise ValueError("REWARD_WALLET_ADDRESS is malformed")
        if configured and wallet.lower() != configured.lower():
            raise ValueError("REWARD_WALLET_ADDRESS does not match key-derived address")

        web3, rpc_source = _connect_polygon()
        native_wei = int(web3.eth.get_balance(wallet))
        native_pol = Decimal(native_wei) / Decimal(10**18)
        try:
            rewards = _merkl_rewards(wallet)
            merkl_error = None
        except Exception as exc:
            rewards = []
            merkl_error = type(exc).__name__ + ": " + str(exc)[:180]

        claimables = _claimable_summary(rewards)
        token_addresses = sorted({row["token_address"] for row in claimables})
        token_balances = []
        for address in token_addresses:
            contract = web3.eth.contract(address=address, abi=ERC20_ABI)
            try:
                raw = int(contract.functions.balanceOf(wallet).call())
                decimals = next(row["decimals"] for row in claimables if row["token_address"] == address)
                token_balances.append({
                    "address": address,
                    "symbol": next(row["symbol"] for row in claimables if row["token_address"] == address),
                    "balance_raw": str(raw),
                    "balance_units": str(Decimal(raw) / (Decimal(10) ** decimals)),
                    "decimals": decimals,
                })
            except Exception as exc:
                token_balances.append({"address": address, "balance_error": type(exc).__name__})

        prices = _price_map(token_addresses)
        pol_price = _decimal(prices.get("coingecko:polygon-ecosystem-token"))
        native_usd = native_pol * pol_price if pol_price is not None else None
        priced_claimables = []
        for row in claimables:
            price = _decimal(prices.get("polygon:" + row["token_address"].lower()))
            units = _decimal(row["claimable_units"])
            row_usd = units * price if units is not None and price is not None else None
            priced_claimables.append({
                **row,
                "price_usd": str(price) if price is not None else None,
                "claimable_value_usd": str(row_usd) if row_usd is not None else None,
            })

        report = {
            "ok": True,
            "mode": "read_only",
            "broadcast": False,
            "chain_id": POLYGON_CHAIN_ID,
            "wallet": wallet,
            "wallet_source": "derived_from_render_secret", "key_source": key_source,
            "configured_reward_wallet_matches": (wallet.lower() == configured.lower()) if configured else None,
            "configured_reward_wallet_address_present": bool(configured),
            "rpc_source": "configured" if rpc_source == (os.getenv("POLYGON_RPC_URL") or "").strip() else "public_fallback",
            "native_balance": {"symbol": "POL", "raw": str(native_wei), "units": str(native_pol),
                               "price_usd": str(pol_price) if pol_price is not None else None,
                               "value_usd": str(native_usd) if native_usd is not None else None},
            "token_balances": token_balances,
            "token_balance_scope": "claimable_reward_tokens_only; this is not a complete ERC20 wallet inventory",
            "merkl": {"records_returned": len(rewards), "claimable_records": len(claimables),
                      "claimables": priced_claimables, "error": merkl_error},
            "execution_enabled": any(os.getenv(flag,"false").strip().lower() in ("1","true","yes","on")
                for flag in ("KRATOS_MORPHO_EXECUTION_ENABLED","KRATOS_AAVE_EXECUTION_ENABLED","KRATOS_ARBITRAGE_EXECUTION_ENABLED")),
            "execution_flags": {
                "morpho_liquidation": os.getenv("KRATOS_MORPHO_EXECUTION_ENABLED","false").strip().lower() in ("1","true","yes","on"),
                "aave_liquidation": os.getenv("KRATOS_AAVE_EXECUTION_ENABLED","false").strip().lower() in ("1","true","yes","on"),
                "morpho_arbitrage": os.getenv("KRATOS_ARBITRAGE_EXECUTION_ENABLED","false").strip().lower() in ("1","true","yes","on"),
                "contract_deployment": os.getenv("KRATOS_CONTRACT_DEPLOYMENTS_ENABLED","false").strip().lower() in ("1","true","yes","on")
            },
            "private_key_exposed": False,
        }
        if store is not None and run_id:
            store.artifact(run_id, "wallet_diagnostic", "polygon-wallet-diagnostic.json",
                           json.dumps(report, sort_keys=True))
        return report
    except Exception as exc:
        report = {"ok": False, "mode": "read_only", "broadcast": False,
                  "wallet": wallet, "error": type(exc).__name__ + ": " + str(exc)[:240],
                  "private_key_exposed": False}
        if store is not None and run_id:
            store.artifact(run_id, "wallet_diagnostic_error", "polygon-wallet-diagnostic-error.json",
                           json.dumps(report, sort_keys=True))
        return report
