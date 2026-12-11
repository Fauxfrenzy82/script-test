"""Per-opportunity read-only simulation and live per-chain gas verification.

Never fabricates calldata, gas units, wallet identity, or a profitable outcome.
"""
from __future__ import annotations

import json
import os
import statistics
import time
import urllib.request
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
from chain_registry import EVM_CHAINS, rpc_url

RPC_FALLBACKS = {
    "ethereum": ("https://ethereum-rpc.publicnode.com", "https://eth.llamarpc.com", "https://cloudflare-eth.com"),
    "arbitrum": ("https://arbitrum-one-rpc.publicnode.com", "https://arbitrum.drpc.org", "https://arb1.arbitrum.io/rpc"),
    "base": ("https://base-rpc.publicnode.com", "https://base.drpc.org", "https://mainnet.base.org"),
    "optimism": ("https://optimism-rpc.publicnode.com", "https://optimism.drpc.org", "https://mainnet.optimism.io"),
    "polygon": ("https://polygon-bor-rpc.publicnode.com", "https://polygon.drpc.org", "https://polygon-rpc.com", "https://polygon.llamarpc.com", "https://rpc.ankr.com/polygon"),
}

GAS_TABLE = "rewards.chain_gas_observations"
SIM_TABLE = "rewards.opportunity_simulations"
REWARD_KINDS = ("opportunity", "campaign", "boost", "bifi_pool", "airdrop_watch", "bifi_fee_share", "bifi_buyback")


def _now():
    return datetime.now(timezone.utc)


def _rpc(url, method, params=None, timeout=12):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "KRATOS-research/2.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode())
    if result.get("error"):
        error = result["error"]
        raise RuntimeError("RPC " + str(error.get("code")) + ": " + str(error.get("message", "request failed"))[:180])
    return result.get("result")


def _hexint(value):
    return int(value, 16) if isinstance(value, str) and value.startswith("0x") else None


def _address(value):
    return isinstance(value, str) and len(value) == 42 and value.startswith("0x") and all(c in "0123456789abcdefABCDEF" for c in value[2:])


_RPC_VALIDATED = set()


def _rpc_on_chain(chain, method, params=None, preferred=None):
    cfg = EVM_CHAINS[chain]
    candidates = []
    for endpoint in (preferred, rpc_url(chain), cfg.get("rpc")) + RPC_FALLBACKS.get(chain, ()):
        if endpoint and endpoint not in candidates:
            candidates.append(endpoint)
    errors = []
    for endpoint in candidates:
        host = urlsplit(endpoint).hostname or "rpc"
        try:
            if endpoint not in _RPC_VALIDATED:
                actual = _hexint(_rpc(endpoint, "eth_chainId"))
                if actual != cfg["id"]:
                    raise ValueError("RPC chain ID mismatch")
                _RPC_VALIDATED.add(endpoint)
            return _rpc(endpoint, method, params)
        except Exception as exc:
            errors.append(host + ":" + type(exc).__name__ + ":" + str(exc)[:100])
    raise RuntimeError("All RPC endpoints failed for " + chain + " " + method + ": " + "; ".join(errors[-5:]))


def _gas_snapshot(chain, cfg):
    configured = os.getenv(cfg["env"])
    preferred = rpc_url(chain)
    candidates = []
    for endpoint in (preferred, cfg.get("rpc")) + RPC_FALLBACKS.get(chain, ()):
        if endpoint and endpoint not in candidates:
            candidates.append(endpoint)
    errors = []
    for url in candidates:
        host = urlsplit(url).hostname or "rpc"
        started = time.perf_counter()
        try:
            expected = cfg["id"]
            actual = _hexint(_rpc(url, "eth_chainId"))
            if actual != expected:
                raise ValueError("RPC chain ID mismatch: expected " + str(expected) + ", got " + str(actual))
            block = _rpc(url, "eth_getBlockByNumber", ["latest", False]) or {}
            gas_price = _hexint(_rpc(url, "eth_gasPrice"))
            if gas_price is None:
                raise ValueError("eth_gasPrice returned no value")
            try:
                priority = _hexint(_rpc(url, "eth_maxPriorityFeePerGas"))
            except Exception:
                priority = None
            base_fee = _hexint(block.get("baseFeePerGas"))
            _RPC_VALIDATED.add(url)
            return {
                "_rpc_url": url,
                "chain_key": chain, "chain_id": expected, "actual_chain_id": actual,
                "block_number": _hexint(block.get("number")), "block_hash": block.get("hash"),
                "gas_price_wei": str(gas_price), "base_fee_wei": str(base_fee) if base_fee is not None else None,
                "priority_fee_wei": str(priority) if priority is not None else None,
                "native_symbol": cfg["native"], "rpc_latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "endpoint_host": host,
                "endpoint_class": "configured_rpc" if configured and url == configured else "public_fallback",
                "failover_errors": errors,
                "status": "measured", "observed_at": _now(),
            }
        except Exception as exc:
            errors.append(host + ":" + type(exc).__name__ + ":" + str(exc)[:100])
    raise RuntimeError("All RPC endpoints failed for " + chain + ": " + "; ".join(errors[-5:]))


def _tx_context(payload):
    """Only accept an explicit, complete transaction supplied by the opportunity source."""
    roots = [payload]
    if isinstance(payload, dict):
        roots.extend(payload.get(k) for k in ("raw", "transaction", "tx", "execution") if isinstance(payload.get(k), dict))
        raw = payload.get("raw")
        if isinstance(raw, dict):
            roots.extend(raw.get(k) for k in ("transaction", "tx", "execution") if isinstance(raw.get(k), dict))
    for item in roots:
        if not isinstance(item, dict):
            continue
        tx = item.get("transaction") if isinstance(item.get("transaction"), dict) else item.get("tx") if isinstance(item.get("tx"), dict) else item
        to = tx.get("to")
        sender = tx.get("from") or tx.get("sender")
        data = tx.get("data") or tx.get("input")
        if _address(to) and _address(sender) and isinstance(data, str) and data.startswith("0x") and len(data) >= 10:
            out = {"from": sender, "to": to, "data": data}
            value = tx.get("value")
            if isinstance(value, str) and value.startswith("0x"):
                out["value"] = value
            elif isinstance(value, (str, int)) and str(value).isdigit():
                out["value"] = hex(int(value))
            return out
    return None


def _median_gas_history(store, chain):
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT gas_price_wei::text FROM rewards.chain_gas_observations "
            "WHERE chain_key=%s AND status='measured' AND observed_at >= now()-interval '24 hours' "
            "ORDER BY observed_at DESC LIMIT 100", (chain,)
        ).fetchall()
    values = [Decimal(row[0]) for row in rows if row and row[0]]
    return statistics.median(values) if values else None


def _persist_gas(store, run_id, snapshot, median):
    private_rpc_url = snapshot.pop("_rpc_url", None)
    if isinstance(snapshot.get("observed_at"), datetime):
        snapshot["observed_at"] = snapshot["observed_at"].isoformat()
    gas = Decimal(snapshot["gas_price_wei"])
    if median is None:
        analysis = "baseline_no_24h_history"
        delta = None
    else:
        delta = float((gas - median) / median * Decimal(100)) if median else None
        analysis = "high_vs_24h_median" if delta is not None and delta >= 50 else "low_vs_24h_median" if delta is not None and delta <= -25 else "normal_vs_24h_median"
    snapshot["gas_price_gwei"] = str(gas / Decimal(10**9))
    snapshot["median_24h_gas_price_wei"] = str(median) if median is not None else None
    snapshot["vs_24h_median_percent"] = delta
    snapshot["gas_market_condition"] = analysis
    with store.connect() as conn:
        row = conn.execute(
            "INSERT INTO rewards.chain_gas_observations "
            "(run_id,observed_at,chain_key,chain_id,block_number,block_hash,gas_price_wei,base_fee_wei,"
            "priority_fee_wei,native_symbol,rpc_latency_ms,endpoint_class,status,gas_market_condition,"
            "median_24h_gas_price_wei,vs_24h_median_percent,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING gas_observation_id",
            (run_id, snapshot["observed_at"], snapshot["chain_key"], snapshot["chain_id"],
             snapshot.get("block_number"), snapshot.get("block_hash"), snapshot["gas_price_wei"],
             snapshot.get("base_fee_wei"), snapshot.get("priority_fee_wei"), snapshot["native_symbol"],
             snapshot["rpc_latency_ms"], snapshot["endpoint_class"], snapshot["status"], analysis,
             str(median) if median is not None else None, delta, json.dumps(snapshot))
        ).fetchone()
        conn.commit()
    snapshot["gas_observation_id"] = row[0]
    snapshot["_rpc_url"] = private_rpc_url
    return snapshot


def _load_unchecked_opportunities(store, limit):
    kinds = list(REWARD_KINDS)
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON (r.source,r.chain_key,r.reward_kind,r.reward_id)
                 r.reward_observation_id,r.source,r.chain_key,r.reward_kind,r.reward_id,
                 r.protocol,r.status,r.contract_address,r.eligibility_status,r.payload,r.end_at
               FROM rewards.reward_observations r
               WHERE r.reward_kind = ANY(%s)
                 AND NOT EXISTS (
                   SELECT 1 FROM rewards.opportunity_simulations s
                   WHERE s.source=r.source AND s.chain_key=r.chain_key
                     AND s.reward_kind=r.reward_kind AND s.reward_id=r.reward_id
                     AND s.status IN ('simulated_success','hold_no_transaction',
                       'contract_verified_needs_tx_context','insufficient_execution_context','contract_code_missing')
                 )
               ORDER BY r.source,r.chain_key,r.reward_kind,r.reward_id,r.observed_at DESC
               LIMIT %s""", (kinds, limit)
        ).fetchall()
    keys = ("reward_observation_id","source","chain_key","reward_kind","reward_id","protocol","source_status","contract_address","eligibility_status","payload","end_at")
    return [dict(zip(keys, row)) for row in rows]


def _simulate_one(store, run_id, opportunity, gas):
    chain = opportunity["chain_key"]
    cfg = EVM_CHAINS.get(chain)
    payload = opportunity.get("payload") if isinstance(opportunity.get("payload"), dict) else {}
    raw = payload.get("raw") if isinstance(payload.get("raw"), dict) else payload
    action = str(raw.get("action") or raw.get("howTo") or "").upper()
    address = opportunity.get("contract_address")
    result = {
        "run_id": run_id, "reward_observation_id": opportunity["reward_observation_id"],
        "source": opportunity["source"], "chain_key": chain, "chain_id": cfg["id"] if cfg else None,
        "reward_kind": opportunity["reward_kind"], "reward_id": opportunity["reward_id"],
        "protocol": opportunity.get("protocol"), "gas_observation_id": gas.get("gas_observation_id") if gas else None,
        "block_number": gas.get("block_number") if gas else None, "gas_price_wei": gas.get("gas_price_wei") if gas else None,
        "base_fee_wei": gas.get("base_fee_wei") if gas else None, "priority_fee_wei": gas.get("priority_fee_wei") if gas else None,
        "target_address": address, "status": "rpc_unavailable", "simulation_type": "read_only_preflight",
        "gas_limit": None, "gas_used": None, "gas_cost_wei": None, "gas_cost_native": None,
        "revert_reason": None, "payload": {"action": action or None, "eligibility_status": opportunity.get("eligibility_status")},
    }
    if not gas:
        result["payload"]["reason"] = "No verified RPC gas snapshot for this chain"
    elif action in ("HOLD", "HOLD_TOKEN", "HOLD_ASSET"):
        result["status"] = "hold_no_transaction"
        result["simulation_type"] = "no_transaction_required"
        result["payload"]["reason"] = "Holding the asset requires no on-chain transaction; acquisition and exit costs are separate."
    else:
        tx = _tx_context(payload)
        if tx:
            try:
                url = rpc_url(chain)
                _rpc_on_chain(chain, "eth_call", [tx, "latest"], gas.get("_rpc_url"))
                gas_units = _hexint(_rpc_on_chain(chain, "eth_estimateGas", [tx, "latest"], gas.get("_rpc_url")))
                if gas_units is None:
                    raise ValueError("eth_estimateGas returned no gas units")
                cost_wei = Decimal(gas_units) * Decimal(gas["gas_price_wei"])
                result.update({
                    "status": "simulated_success", "simulation_type": "eth_call_and_estimate_gas",
                    "gas_limit": gas_units, "gas_used": None, "gas_cost_wei": str(int(cost_wei)),
                    "gas_cost_native": str(cost_wei / Decimal(10**18)),
                    "payload": {**result["payload"], "transaction_context": "source_supplied_complete_transaction",
                                "gas_cost_basis": "eth_estimateGas gas units multiplied by same-snapshot eth_gasPrice; not a mined receipt or guaranteed final cost"},
                })
            except Exception as exc:
                result["status"] = "simulation_reverted_or_rpc_error"
                result["revert_reason"] = (type(exc).__name__ + ": " + str(exc))[:500]
        elif _address(address):
            try:
                code = _rpc_on_chain(chain, "eth_getCode", [address, "latest"], gas.get("_rpc_url"))
                if not isinstance(code, str) or code in ("0x", "0x0"):
                    result["status"] = "contract_code_missing"
                    result["payload"]["reason"] = "No deployed bytecode at the source-reported target address"
                else:
                    result["status"] = "contract_verified_needs_tx_context"
                    result["payload"]["reason"] = "Target bytecode exists, but source supplied no complete from/to/calldata; transaction simulation is intentionally not fabricated."
                    result["payload"]["bytecode_bytes"] = max(0, (len(code)-2)//2)
            except Exception as exc:
                result["status"] = "contract_check_failed"
                result["revert_reason"] = (type(exc).__name__ + ": " + str(exc))[:500]
        else:
            result["status"] = "insufficient_execution_context"
            result["payload"]["reason"] = "No executable contract address or complete transaction supplied by source."
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO rewards.opportunity_simulations
              (run_id,reward_observation_id,source,chain_key,chain_id,reward_kind,reward_id,protocol,
               gas_observation_id,block_number,gas_price_wei,base_fee_wei,priority_fee_wei,target_address,
               simulation_type,status,gas_limit,gas_used,gas_cost_wei,gas_cost_native,revert_reason,payload)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
              ON CONFLICT (run_id,reward_observation_id) DO NOTHING""",
            (result["run_id"], result["reward_observation_id"], result["source"], chain, result["chain_id"],
             result["reward_kind"], result["reward_id"], result["protocol"], result["gas_observation_id"],
             result["block_number"], result["gas_price_wei"], result["base_fee_wei"], result["priority_fee_wei"],
             result["target_address"], result["simulation_type"], result["status"], result["gas_limit"],
             result["gas_used"], result["gas_cost_wei"], result["gas_cost_native"], result["revert_reason"],
             json.dumps(result["payload"]))
        )
        conn.commit()
    return result


def collect_opportunity_simulations(store, run_id):
    limit = max(1, min(5000, int(os.getenv("OPPORTUNITY_SIMULATION_BACKFILL_LIMIT", "2000"))))
    pending = _load_unchecked_opportunities(store, limit)
    with store.connect() as conn:
        chain_rows = conn.execute(
            "SELECT DISTINCT chain_key FROM rewards.reward_observations WHERE reward_kind = ANY(%s)",
            (list(REWARD_KINDS),)
        ).fetchall()
    chains = sorted({row[0] for row in chain_rows if row and row[0] in EVM_CHAINS})
    gas = {}
    summary = {"ok": True, "gas_chains": {}, "opportunities_seen": len(pending), "simulated": 0, "preflight_only": 0, "hold_no_transaction": 0, "failures": [], "pending_limit": limit}
    for chain in chains:
        try:
            snapshot = _gas_snapshot(chain, EVM_CHAINS[chain])
            median = _median_gas_history(store, chain)
            snapshot = _persist_gas(store, run_id, snapshot, median)
            gas[chain] = snapshot
            summary["gas_chains"][chain] = {k: snapshot.get(k) for k in ("chain_id","block_number","gas_price_wei","gas_price_gwei","base_fee_wei","priority_fee_wei","native_symbol","rpc_latency_ms","endpoint_host","endpoint_class","gas_market_condition","vs_24h_median_percent")}
        except Exception as exc:
            summary["gas_chains"][chain] = {"status":"unavailable","error":type(exc).__name__ + ": " + str(exc)[:180]}
            summary["failures"].append(chain + ":" + type(exc).__name__)
    workers = max(1, min(8, int(os.getenv("OPPORTUNITY_SIMULATION_WORKERS", "4"))))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_simulate_one, store, run_id, row, gas.get(row["chain_key"])) for row in pending]
        for future in as_completed(futures):
            try:
                item = future.result()
                if item["status"] == "simulated_success": summary["simulated"] += 1
                elif item["status"] == "hold_no_transaction": summary["hold_no_transaction"] += 1
                else: summary["preflight_only"] += 1
            except Exception as exc:
                summary["failures"].append("persist_or_simulation:" + type(exc).__name__)
    summary["ok"] = not summary["failures"] and (bool(gas) or not chains)
    summary["interpretation"] = "Only source-supplied complete transactions are eth_call/eth_estimateGas simulated. Other opportunities receive live chain gas snapshots and contract/eligibility preflight; missing transaction context is never replaced with assumed gas units."
    return summary
