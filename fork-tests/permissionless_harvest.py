"""Polygon-only, read-only Beefy caller-fee scanner.

This module never signs or broadcasts. It discovers active vaults, verifies the
strategy contract, reads callReward(), simulates the exact harvest entry point,
and persists conservative gas-adjusted caller economics.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any

BEEFY_API = "https://api.beefy.finance"
PRICE_API = "https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token"
ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
POLYGON_CHAIN_ID = 137
CALL_REWARD_ABI = [{
    "type": "function", "name": "callReward", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "uint256"}],
}]
HARVEST_ABI = [
    {"type": "function", "name": "harvest", "stateMutability": "nonpayable",
     "inputs": [{"name": "callFeeRecipient", "type": "address"}], "outputs": []},
    {"type": "function", "name": "harvest", "stateMutability": "nonpayable",
     "inputs": [], "outputs": []},
]


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _http_json(url: str, timeout: int = 20) -> Any:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "KRATOS/permissionless-harvest"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _vault_chain(vault: dict) -> str:
    return str(vault.get("chain") or vault.get("network") or "").strip().lower()

def _strategy_address(vault: dict) -> str | None:
    value = vault.get("strategy") or vault.get("strategyAddress")
    return value if isinstance(value, str) and ADDRESS_RE.fullmatch(value) else None

def _active_polygon_vault(vault: dict) -> bool:
    if not isinstance(vault, dict):
        return False
    vault_id = vault.get("id") or vault.get("vaultId")
    status = str(vault.get("status") or vault.get("vaultStatus") or "").strip().lower()
    return (_vault_chain(vault) == "polygon" and status == "active"
            and isinstance(vault_id, str) and bool(vault_id)
            and _strategy_address(vault) is not None)

def _live_polygon_vault_candidates(vaults: list) -> list:
    """Fallback candidate universe when the historical Databarn catalogue is unavailable."""
    return [dict(vault) for vault in vaults if _active_polygon_vault(vault)]

def _catalogue_diagnostics(vaults: list) -> dict:
    from collections import Counter
    chains = Counter(_vault_chain(v) or "<missing>" for v in vaults if isinstance(v, dict))
    statuses = Counter(str(v.get("status") or v.get("vaultStatus") or "<missing>").lower()
                        for v in vaults if isinstance(v, dict))
    polygon_statuses = Counter(str(v.get("status") or v.get("vaultStatus") or "<missing>").lower()
                               for v in vaults if isinstance(v, dict) and _vault_chain(v) == "polygon")
    strategy_fields = sum(1 for v in vaults if isinstance(v, dict) and _strategy_address(v))
    polygon_samples = [{"id": v.get("id") or v.get("vaultId"), "chain": v.get("chain"),
                        "network": v.get("network"), "status": v.get("status"),
                        "strategy": v.get("strategy"), "strategyAddress": v.get("strategyAddress")}
                       for v in vaults if isinstance(v, dict) and _vault_chain(v) == "polygon"][:5]
    return {"chain_counts": dict(chains.most_common(20)), "status_counts": dict(statuses.most_common(20)),
            "polygon_status_counts": dict(polygon_statuses), "strategy_address_count": strategy_fields,
            "polygon_samples": polygon_samples}


def _product_data(product: dict) -> dict:
    value = product.get("productData") or product.get("product_data") or {}
    return value if isinstance(value, dict) else {}


def _product_type(product: dict) -> str:
    data = _product_data(product)
    return str(data.get("type") or product.get("type") or "unknown").strip().lower()


def _product_vault_config(product: dict) -> dict:
    value = _product_data(product).get("vault")
    return value if isinstance(value, dict) else {}


def _product_is_eol(product: dict) -> bool:
    vault = _product_vault_config(product)
    return bool(vault.get("eol") or vault.get("isEol") or vault.get("is_eol"))


def _product_is_dashboard_eol(product: dict) -> bool:
    data = _product_data(product)
    return bool(data.get("dashboardEol") or data.get("dashboard_eol"))


def _nested_boolean_flag(value: Any, names: set[str]) -> bool | None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).replace("_", "").lower() in names and isinstance(item, bool):
                return item
        for item in value.values():
            found = _nested_boolean_flag(item, names)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _nested_boolean_flag(item, names)
            if found is not None:
                return found
    return None


def _harvest_on_deposit(product: dict, live_vault: dict | None = None) -> bool | None:
    return _nested_boolean_flag({"product": product, "live_vault": live_vault or {}}, {
        "harvestondeposit", "harvestondepositenabled", "harvestondepositonly"
    })


def _databarn_polygon_inventory(products: list, live_vaults: list) -> tuple[list[dict], dict]:
    """Join Databarn's typed product inventory to live vault execution metadata."""
    from collections import Counter
    live_by_id, live_by_contract = {}, {}
    for vault in live_vaults:
        if not isinstance(vault, dict) or _vault_chain(vault) != "polygon":
            continue
        key = str(vault.get("id") or vault.get("vaultId") or "").lower()
        contract = str(vault.get("earnContractAddress") or vault.get("vaultAddress") or "").lower()
        if key:
            live_by_id[key] = vault
        if contract:
            live_by_contract[contract] = vault

    type_counts, eol_counts, dashboard_eol_counts, hod_counts = Counter(), Counter(), Counter(), Counter()
    selected, unmatched_standard = [], 0
    for product in products:
        if not isinstance(product, dict) or str(product.get("chain") or "").lower() != "polygon":
            continue
        ptype = _product_type(product)
        type_counts[ptype] += 1
        eol = _product_is_eol(product)
        eol_counts["eol" if eol else "not_eol"] += 1
        dashboard_eol_counts["dashboard_eol" if _product_is_dashboard_eol(product) else "listed"] += 1
        if ptype != "beefy:vault" or eol:
            continue
        config = _product_vault_config(product)
        product_key = str(product.get("productKey") or product.get("product_key") or config.get("id") or "").lower()
        contract = str(config.get("contract_address") or config.get("contractAddress") or "").lower()
        live = live_by_id.get(product_key) or live_by_contract.get(contract)
        if not live or not _active_polygon_vault(live):
            unmatched_standard += 1
            continue
        merged = dict(live)
        merged["_databarn_product_key"] = product.get("productKey") or product_key
        merged["_databarn_product_type"] = ptype
        merged["_databarn_product_eol"] = eol
        merged["_databarn_harvest_on_deposit"] = _harvest_on_deposit(product, live)
        merged["_databarn_product"] = product
        hod = merged["_databarn_harvest_on_deposit"]
        hod_counts["true" if hod is True else "false" if hod is False else "unknown"] += 1
        selected.append(merged)

    inventory = {
        "databarn_products_returned": len(products),
        "product_type_counts": dict(type_counts),
        "eol_counts": dict(eol_counts),
        "dashboard_eol_counts": dict(dashboard_eol_counts),
        "standard_active_products_joined_to_live_vaults": len(selected),
        "standard_active_products_without_live_vault_match": unmatched_standard,
        "harvest_on_deposit_counts": dict(hod_counts),
        "boost_products": type_counts.get("beefy:boost", 0),
        "governance_products": type_counts.get("beefy:gov-vault", 0),
        "standard_vault_products": type_counts.get("beefy:vault", 0),
    }
    return selected, inventory


def evaluate_economics(
    caller_reward_wei: int,
    gas_units: int,
    gas_price_wei: int,
    native_price_usd: Decimal | str | float | None,
    reward_haircut: Decimal = Decimal("0.90"),
    gas_buffer: Decimal = Decimal("1.20"),
) -> dict:
    price = _decimal(native_price_usd)
    if caller_reward_wei <= 0 or gas_units <= 0 or gas_price_wei <= 0 or price is None or price <= 0:
        return {"priced": False, "gross_usd": None, "gas_cost_usd": None, "net_usd": None}
    reward_native = Decimal(caller_reward_wei) / Decimal(10**18)
    gas_native = Decimal(gas_units) * Decimal(gas_price_wei) * gas_buffer / Decimal(10**18)
    gross = reward_native * price * reward_haircut
    gas_cost = gas_native * price
    return {
        "priced": True,
        "gross_usd": gross,
        "gas_cost_native": gas_native,
        "gas_cost_usd": gas_cost,
        "net_usd": gross - gas_cost,
        "reward_haircut": reward_haircut,
        "gas_buffer": gas_buffer,
    }


def _wallet_address() -> str:
    configured = (os.getenv("REWARD_WALLET_ADDRESS") or "").strip()
    private_key = (os.getenv("POLYGON_EXECUTION_PRIVATE_KEY") or "").strip()
    if private_key:
        from web3 import Web3
        derived = Web3().eth.account.from_key(private_key).address
        if configured and configured.lower() != derived.lower():
            raise ValueError("REWARD_WALLET_ADDRESS does not match the Polygon execution key")
        return derived
    if ADDRESS_RE.fullmatch(configured):
        return configured
    raise ValueError("Polygon reward wallet is not configured")


def _native_price() -> Decimal | None:
    response = _http_json(PRICE_API)
    coin = (response.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}
    price = _decimal(coin.get("price"))
    timestamp = _decimal(coin.get("timestamp"))
    import time
    if price is None or price <= 0 or timestamp is None or abs(Decimal(str(time.time())) - timestamp) > 900:
        return None
    return price


def _simulate_harvest(strategy, wallet: str, web3) -> tuple[str, int]:
    # The explicit recipient overload is preferred: it makes the caller payout
    # destination unambiguous. The no-argument overload is simulated only as the
    # strategy's legacy caller path, with msg.sender fixed to the KRATOS wallet.
    explicit = strategy.get_function_by_signature("harvest(address)")(wallet)
    try:
        explicit.call({"from": wallet})
        return "harvest(address)", int(explicit.estimate_gas({"from": wallet}))
    except Exception as explicit_error:
        legacy = strategy.get_function_by_signature("harvest()")()
        try:
            legacy.call({"from": wallet})
            return "harvest()", int(legacy.estimate_gas({"from": wallet}))
        except Exception as legacy_error:
            raise RuntimeError(
                "harvest simulation failed for both recipient and legacy entry points: "
                + type(legacy_error).__name__
            ) from explicit_error


def scan_polygon_beefy_harvests(store, run_id: str) -> dict:
    """Scan active Polygon Beefy vaults and persist caller-fee simulations only."""
    from web3 import Web3
    from web3.middleware import ExtraDataToPOAMiddleware

    rpc_url = (os.getenv("POLYGON_RPC_URL") or "").strip()
    if not rpc_url:
        return {"ok": False, "status": "rpc_not_configured", "chain_id": POLYGON_CHAIN_ID}
    try:
        wallet = _wallet_address()
        web3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 18}))
        if not web3.is_connected():
            raise ConnectionError("Polygon RPC connection failed")
        if int(web3.eth.chain_id) != POLYGON_CHAIN_ID:
            raise ValueError("Polygon RPC chain ID mismatch")
        # Normalize Polygon Bor's extended consensus extraData before block decoding.
        web3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        native_price = _native_price()
        gas_price = int(web3.eth.gas_price)
        block = web3.eth.get_block("latest")
        block_number = int(block["number"])
        vaults = _http_json(BEEFY_API + "/vaults")
        if not isinstance(vaults, list):
            raise ValueError("Beefy /vaults endpoint returned an unsupported response shape")
        catalogue_diagnostics = _catalogue_diagnostics(vaults)
        databarn_base = (os.getenv("BEEFY_DATABARN_API_BASE") or BEEFY_API).rstrip("/")
        databarn_error = None
        inventory_source = "beefy_databarn_polygon_products_plus_live_vault_metadata"
        try:
            products = _http_json(databarn_base + "/api/v1/beefy/product/polygon?include_eol=true")
            if not isinstance(products, list):
                raise ValueError("Beefy Databarn product endpoint returned an unsupported response shape")
            candidates, product_inventory = _databarn_polygon_inventory(products, vaults)
        except Exception as exc:
            # Databarn is historical enrichment, not the live source of vault status.
            # A Databarn outage must not discard the independently fetched /vaults universe.
            products = []
            databarn_error = type(exc).__name__ + ": " + str(exc)[:300]
            candidates = _live_polygon_vault_candidates(vaults)
            inventory_source = "beefy_live_vaults_fallback_databarn_unavailable"
            product_inventory = {
                "inventory_status": "unavailable",
                "source": "live_vaults_fallback",
                "active_polygon_vaults": len(candidates),
                "standard_vault_products": None,
                "boost_products": None,
                "governance_products": None,
                "eol_counts": None,
                "dashboard_eol_counts": None,
                "harvest_on_deposit_counts": None,
            }
        # Persist the full product catalogue on every successful scan, including zero-candidate runs.
        # This preserves evidence of active/EOL products and type counts for historical comparison.
        inventory_artifact = store.artifact(
            run_id, "beefy_databarn_inventory", "polygon-products.json",
            json.dumps({
                "source": "beefy_databarn_polygon_products",
                "chain": "polygon",
                "snapshot_kind": "product_configuration_catalogue",
                "inventory": product_inventory,
                "catalogue_diagnostics": catalogue_diagnostics,
                "products": products,
            }, sort_keys=True, separators=(",", ":"), default=str),
        )
        limit = max(1, min(150, int(os.getenv("POLYGON_BEEFY_SCAN_LIMIT", "80"))))
        candidates = candidates[:limit]
        min_net = _decimal(os.getenv("KRATOS_MIN_HARVEST_NET_USD", "0.05")) or Decimal("0.05")
        min_multiple = _decimal(os.getenv("KRATOS_MIN_HARVEST_NET_GAS_MULTIPLE", "1.5")) or Decimal("1.5")
        assessments = []
        errors = []
        if databarn_error:
            errors.append({"source": "beefy_databarn", "error": databarn_error})
        for vault in candidates:
            vault_id = vault.get("id") or vault.get("vaultId")
            strategy_address = Web3.to_checksum_address(_strategy_address(vault))
            vault_address = vault.get("earnContractAddress") or vault.get("vaultAddress")
            if not isinstance(vault_address, str) or not ADDRESS_RE.fullmatch(vault_address):
                continue
            evidence = {
                "vault_id": vault_id, "vault_status": vault.get("status"),
                "vault_name": vault.get("name"), "strategy_address": strategy_address,
                "last_harvest": vault.get("lastHarvest"), "chain_id": POLYGON_CHAIN_ID,
                "databarn_product_key": vault.get("_databarn_product_key"),
                "databarn_product_type": vault.get("_databarn_product_type"),
                "product_eol": vault.get("_databarn_product_eol"),
                "harvest_on_deposit": vault.get("_databarn_harvest_on_deposit"),
            }
            row = {
                "chain_key": "polygon", "chain_id": POLYGON_CHAIN_ID, "vault_id": vault_id,
                "vault_address": vault_address, "strategy_address": strategy_address,
                "recipient_address": wallet, "block_number": block_number,
                "gas_price_wei": gas_price, "native_price_usd": native_price,
                "caller_reward_wei": None, "gas_units": None, "gas_cost_native": None,
                "gas_cost_usd": None, "gross_reward_usd": None, "expected_net_usd": None,
                "call_method": None, "simulation_status": "not_simulated",
                "verdict": "rejected", "reason": None, "strategy_code_hash": None,
                "evidence": evidence,
            }
            try:
                code = web3.eth.get_code(strategy_address)
                if not code:
                    raise ValueError("strategy_has_no_bytecode")
                row["strategy_code_hash"] = Web3.keccak(code).hex()
                strategy = web3.eth.contract(
                    address=strategy_address, abi=CALL_REWARD_ABI + HARVEST_ABI
                )
                caller_reward = int(strategy.functions.callReward().call({"from": wallet}))
                row["caller_reward_wei"] = caller_reward
                row["evidence"]["call_reward_source"] = "strategy.callReward()"
                if caller_reward <= 0:
                    row["simulation_status"] = "zero_caller_reward"
                    row["reason"] = "callReward returned zero"
                else:
                    method, gas_units = _simulate_harvest(strategy, wallet, web3)
                    row["call_method"] = method
                    row["gas_units"] = gas_units
                    row["simulation_status"] = "simulated"
                    economics = evaluate_economics(caller_reward, gas_units, gas_price, native_price)
                    if economics["priced"]:
                        row["gross_reward_usd"] = str(economics["gross_usd"])
                        row["gas_cost_native"] = str(economics["gas_cost_native"])
                        row["gas_cost_usd"] = str(economics["gas_cost_usd"])
                        row["expected_net_usd"] = str(economics["net_usd"])
                        multiple = economics["gross_usd"] / economics["gas_cost_usd"] if economics["gas_cost_usd"] else Decimal("0")
                        if economics["net_usd"] >= min_net and multiple >= min_multiple:
                            row["verdict"] = "candidate"
                            row["reason"] = "positive conservative caller-fee estimate"
                        else:
                            row["verdict"] = "uneconomic"
                            row["reason"] = "caller fee does not clear net-value and gross/gas thresholds"
                        row["evidence"]["gross_to_gas_multiple"] = str(multiple)
                    else:
                        row["simulation_status"] = "unpriced"
                        row["reason"] = "native POL price is missing or stale"
            except Exception as exc:
                row["simulation_status"] = "failed"
                row["reason"] = (type(exc).__name__ + ": " + str(exc))[:500]
                errors.append({"vault_id": vault_id, "error": row["reason"]})
            assessments.append(row)
        persisted = store.permissionless_harvest_assessments(run_id, assessments)
        candidates_out = [
            {**{k: row.get(k) for k in ("vault_id", "vault_address", "strategy_address", "caller_reward_wei",
                                        "gas_units", "gross_reward_usd", "gas_cost_usd", "expected_net_usd",
                                        "verdict", "reason", "call_method")},
             "harvest_on_deposit": (row.get("evidence") or {}).get("harvest_on_deposit"),
             "opportunity_class": "harvest_on_deposit" if (row.get("evidence") or {}).get("harvest_on_deposit") is True
                                  else "independent_public_harvest" if (row.get("evidence") or {}).get("harvest_on_deposit") is False
                                  else "caller_reward_verified_hod_unknown"}
            for row in assessments if row.get("verdict") == "candidate"
        ]
        candidates_out.sort(key=lambda item: Decimal(item["expected_net_usd"]), reverse=True)
        return {
            "ok": True, "status": "scan_complete_partial" if databarn_error else "scan_complete", "chain": "polygon", "chain_id": POLYGON_CHAIN_ID,
            "wallet": wallet, "block_number": block_number, "vaults_returned": len(vaults),
            "active_polygon_vaults": len([v for v in vaults if _active_polygon_vault(v)]),
            "catalogue_diagnostics": catalogue_diagnostics, "product_inventory": product_inventory,
            "inventory_source": inventory_source, "databarn_error": databarn_error,
            "inventory_artifact_id": inventory_artifact,
            "inventory_products_persisted": len(products),
            "vaults_scanned": len(assessments), "simulations_passed": sum(1 for r in assessments if r["simulation_status"] == "simulated"),
            "candidate_count": len(candidates_out),
            "independent_public_harvest_candidate_count": sum(1 for item in candidates_out if item.get("opportunity_class") == "independent_public_harvest"),
            "harvest_on_deposit_candidate_count": sum(1 for item in candidates_out if item.get("opportunity_class") == "harvest_on_deposit"),
            "hod_unknown_candidate_count": sum(1 for item in candidates_out if item.get("opportunity_class") == "caller_reward_verified_hod_unknown"),
            "priced_count": sum(1 for r in assessments if r["expected_net_usd"] is not None),
            "persisted": persisted, "native_price_usd": str(native_price) if native_price is not None else None,
            "gas_price_wei": str(gas_price), "top_candidates": candidates_out[:10], "errors": errors[:20],
            "broadcast": False, "transactions_submitted": False,
        }
    except Exception as exc:
        return {"ok": False, "status": "scan_failed", "error": type(exc).__name__ + ": " + str(exc)[:500],
                "chain": "polygon", "chain_id": POLYGON_CHAIN_ID, "broadcast": False}
