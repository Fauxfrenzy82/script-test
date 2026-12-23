#!/usr/bin/env python3
"""Polygon-only multi-protocol lending research worker with gated execution."""
from __future__ import annotations
import json, os, threading, time, uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from research_store import ResearchStore
from security_utils import redact_secrets
from advanced_research import collect_advanced_research
from collectors import collect_rpc
from reward_intelligence import collect_reward_intelligence
from reward_execution import run_polygon_merkl_claim
from wallet_diagnostic import run_polygon_wallet_diagnostic
from permissionless_harvest import scan_polygon_beefy_harvests
from continuous_scanner import PolygonBlockWatcher
from morpho_liquidation import scan_morpho_liquidations, ensure_morpho_schema
from morpho_opportunity_planner import plan_morpho_liquidations
from aave_liquidation import scan_aave_liquidations
from aave_v2_liquidation import scan_aave_v2_liquidations
from rnt_liquidation import scan_rnt_liquidations
from compound_v3_liquidation import scan_compound_v3_liquidations
from fluid_liquidation import scan_fluid_liquidations
from wepiggy_liquidation import scan_wepiggy_liquidations
from cream_liquidation import scan_cream_liquidations
from unitus_liquidation import scan_unitus_liquidations
from impermax_liquidation import scan_impermax_liquidations
from protocol_catalog import sync_polygon_protocol_catalog
from aave_execution import execute_aave_candidates, aave_execution_readiness
from morpho_execution import execute_morpho_candidates, morpho_execution_readiness, morpho_profit_milestone, configure_morpho_allowlist, update_morpho_market_allowlist, list_morpho_market_allowlist, set_morpho_executor_paused

ROOT=Path(__file__).resolve().parent
LOG_DIR=ROOT/"logs"; LOG_DIR.mkdir(exist_ok=True)
OUTPUT_LOG=LOG_DIR/"research-runner.log"
STATE={"status":"starting","started_at":None,"finished_at":None,"last_run_id":None,
       "last_error":None,"db":"unknown","active_chain":os.getenv("ACTIVE_CHAIN","polygon").lower(),"next_interval_seconds":int(os.getenv("RUN_INTERVAL_SECONDS","21600")),
       "layers":{},"scheduler_last_tick":None}
LOCK=threading.Lock()
ARTIFACT_LOCK=threading.Lock()
ARTIFACT_LAST_WRITTEN={}
RUN_LOCK=threading.Lock()
REWARD_LOCK=threading.Lock()
HARVEST_LOCK=threading.Lock()
NETWORK_SWITCH_LOCK=threading.Lock()
STORE=None
def _should_write_scheduled_artifact(layer, force=False):
    try:
        interval=max(60,min(3600,int(os.getenv("KRATOS_SUMMARY_ARTIFACT_INTERVAL_SECONDS","300"))))
    except (TypeError,ValueError):
        interval=300
    now=time.monotonic()
    with ARTIFACT_LOCK:
        last=ARTIFACT_LAST_WRITTEN.get(layer,0)
        if force or now-last>=interval:
            ARTIFACT_LAST_WRITTEN[layer]=now
            return True
    return False


def _continuous_interval(name, default, floor):
    try:
        return max(floor, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default

CONTINUOUS_INTERVALS = {
    "rewards": _continuous_interval("CONTINUOUS_MERKL_REFRESH_SECONDS", 15, 5),
    "profitability": _continuous_interval("CONTINUOUS_PROFITABILITY_REFRESH_SECONDS", 30, 10),
    "wallet_diagnostic": _continuous_interval("CONTINUOUS_WALLET_DIAGNOSTIC_SECONDS", 300, 60),
    "harvest": _continuous_interval("CONTINUOUS_BEEFY_REFRESH_SECONDS", 45, 15),
    "morpho_liquidations": _continuous_interval("CONTINUOUS_MORPHO_REFRESH_SECONDS", 120, 30),
    "morpho_planner": _continuous_interval("CONTINUOUS_MORPHO_PLANNER_SECONDS", 30, 10),
    "aave_v2_liquidations": _continuous_interval("CONTINUOUS_AAVE_V2_REFRESH_SECONDS", 45, 15),
    "aave_liquidations": _continuous_interval("CONTINUOUS_AAVE_REFRESH_SECONDS", 45, 15),
    "rnt_liquidations": _continuous_interval("CONTINUOUS_RNT_REFRESH_SECONDS", 60, 15),
    "compound_v3_liquidations": _continuous_interval("CONTINUOUS_COMPOUND_V3_REFRESH_SECONDS", 90, 30),
    "fluid_liquidations": _continuous_interval("CONTINUOUS_FLUID_REFRESH_SECONDS", 90, 30),
    "wepiggy_liquidations": _continuous_interval("CONTINUOUS_WEPIGGY_REFRESH_SECONDS", 90, 30),
    "cream_liquidations": _continuous_interval("CONTINUOUS_CREAM_REFRESH_SECONDS", 120, 30),
    "unitus_liquidations": _continuous_interval("CONTINUOUS_UNITUS_REFRESH_SECONDS", 150, 30),
    "impermax_liquidations": _continuous_interval("CONTINUOUS_IMPERMAX_REFRESH_SECONDS", 180, 30),
    "wepiggy_liquidations": _continuous_interval("CONTINUOUS_WEPIGGY_REFRESH_SECONDS", 90, 30),
    "morpho_execution": _continuous_interval("CONTINUOUS_MORPHO_EXECUTION_SECONDS", 15, 5),
}
_continuous_start = time.monotonic()
CONTINUOUS_LAST_RUN = {
    "rewards": _continuous_start - CONTINUOUS_INTERVALS["rewards"],
    "harvest": _continuous_start - CONTINUOUS_INTERVALS["harvest"],
    "profitability": _continuous_start - max(0, CONTINUOUS_INTERVALS["profitability"] - 15),
    "wallet_diagnostic": _continuous_start - max(0, CONTINUOUS_INTERVALS["wallet_diagnostic"] - 30),
    "morpho_liquidations": _continuous_start - CONTINUOUS_INTERVALS["morpho_liquidations"],
    "morpho_execution": _continuous_start - CONTINUOUS_INTERVALS["morpho_execution"],
}
# Initialize every registered continuous lane; new protocol scanners otherwise
# raise KeyError on the first Polygon block notification.
for _layer_name, _layer_interval in CONTINUOUS_INTERVALS.items():
    CONTINUOUS_LAST_RUN.setdefault(_layer_name, _continuous_start - _layer_interval)
CONTINUOUS_TRIGGER_LOCK = threading.Lock()

def _collect_rewards(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "reward scan already active"}
    try:
        return collect_reward_intelligence(STORE, run_id)
    finally:
        REWARD_LOCK.release()

def utc(): return datetime.now(timezone.utc).isoformat()
def log(message):
    line=f"{utc()} {message}"
    print(line,flush=True)
    with OUTPUT_LOG.open("a",encoding="utf-8") as f:
        f.write(line+"\n")
    if OUTPUT_LOG.exists() and OUTPUT_LOG.stat().st_size>8_000_000:
        old=OUTPUT_LOG.read_text(errors="replace")[-2_000_000:]
        OUTPUT_LOG.write_text(old,encoding="utf-8")

def safe_error(exc):
    return redact_secrets(type(exc).__name__ + ": " + str(exc))[:1500]


# Full multi-chain catalog and cross-DEX discovery were removed from the active KRATOS worker scope.

def research_cycle():
    """Production research cycle: Polygon RPC + Merkl reward evidence only."""
    if not RUN_LOCK.acquire(blocking=False):
        return {"started": False, "reason": "cycle already running"}
    run_id = str(uuid.uuid4())
    with LOCK:
        STATE.update({"status": "running", "active_chain": "polygon", "started_at": utc(),
                      "last_run_id": run_id, "last_error": None})
    errors = []
    try:
        STORE.migrate()
        protocol_catalog = sync_polygon_protocol_catalog(STORE)
        config = dict(os.environ)
        config.update({"ACTIVE_CHAIN": "polygon", "RESEARCH_LAYER": "polygon_merkl_rewards"})
        STORE.start_run(run_id, config, os.getenv("RENDER_GIT_COMMIT"))
        rpc_rows = collect_rpc(STORE, run_id)
        if not rpc_rows or not any(row.get("success") for row in rpc_rows):
            errors.append("polygon_rpc_unavailable")
        rewards = _collect_rewards(run_id, "polygon")
        if not rewards.get("ok"):
            errors.append("merkl_reward_collection_failed")
        summary = {
            "run_id": run_id, "status": "completed_with_errors" if errors else "completed",
            "scope": {"chain": "polygon", "chain_id": 137, "reward_source": "merkl",
                      "cross_chain": False, "cross_dex": False},
            "rpc": rpc_rows, "reward_intelligence": rewards,
            "protocol_catalog": protocol_catalog, "errors": errors,
            "transactions_submitted": False,
        }
        STORE.artifact(run_id, "run_summary", "run-summary.json", json.dumps(summary, sort_keys=True, default=str))
        STORE.finish_run(run_id, summary["status"], "; ".join(errors) if errors else None)
        with LOCK:
            STATE.update({"status": summary["status"], "finished_at": utc(), "active_chain": "polygon",
                          "db": "connected", "last_error": "; ".join(errors) if errors else None})
        log(f"[run:{run_id}] {json.dumps(summary, sort_keys=True, default=str)[:4000]}")
        return summary
    except Exception as exc:
        err = safe_error(exc)
        log(f"[run:{run_id}] FATAL {err}")
        try:
            STORE.artifact(run_id, "orchestrator_error", "orchestrator-error.txt", err)
            STORE.finish_run(run_id, "failed", err)
        except Exception:
            pass
        with LOCK:
            STATE.update({"status": "failed", "finished_at": utc(), "last_error": err,
                          "active_chain": "polygon"})
        return {"run_id": run_id, "status": "failed", "error": err}
    finally:
        RUN_LOCK.release()



def _log_external_archive_status():
    try:
        from storage_archive import archive_from_environment
        archive=archive_from_environment()
        status=archive.usage_status(refresh=True)
        log("[storage-archive] "+json.dumps(status,default=str))
    except Exception as exc:
        log("[storage-archive] status unavailable: "+type(exc).__name__)


def _startup_morpho_setup():
    """Resolve the executor; deployment and on-chain allowlist sync require explicit flags."""
    try:
        address=os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS") or STORE.get_setting("morpho_executor_address")
        if not address:
            with STORE.connect() as conn, conn.cursor() as cur:
                cur.execute("""SELECT contract_address FROM contract_deployments
                    WHERE contract_key='morpho' AND chain_id=137 AND status='verified'
                    ORDER BY deployed_at DESC LIMIT 1""")
                row=cur.fetchone()
                address=row[0] if row else None
        if address:
            # V1 has an immutable 300-Gwei ceiling. V2 is uncapped at contract
            # level, but the worker and admin paths retain the same hard ceiling.
            # V2 starts paused with no market/token permissions.
            try:
                from polygon_rpc import connect_polygon_web3
                probe_w3, _probe_rpc = connect_polygon_web3(timeout=10)
                from web3 import Web3
                selector = Web3.keccak(text="MAX_GAS_PRICE_WEI()")[:4]
                raw_cap = probe_w3.eth.call({"to":address,"data":selector})
                legacy_cap = int.from_bytes(raw_cap[-32:],"big") if len(raw_cap) >= 32 else 0
            except Exception:
                legacy_cap = 0
            auto_deploy=os.getenv("KRATOS_MORPHO_AUTO_DEPLOY","false").lower() in ("1","true","yes")
            if legacy_cap > 0 and auto_deploy:
                from contract_deployment import deploy, readiness
                preflight=readiness("morpho")
                safe_preflight={k:preflight.get(k) for k in (
                    "ok","deployment_enabled","deployer_key_configured","deployer_key_valid",
                    "deployer_address","deployment_gas_price_wei","deployment_gas_price_cap_wei",
                    "deployment_gas_estimate","deployment_gas_limit","deployment_cost_pol","missing")}
                log("[morpho-setup] legacy executor detected; V2 deployment preflight: "+json.dumps(safe_preflight,default=str))
                if preflight.get("ok"):
                    deployed=deploy(STORE,"morpho","DEPLOY_POLYGON_MAINNET")
                    address=deployed["address"]
                    log("[morpho-setup] V2 deployed and verified (paused, empty allowlist): "+address)
                else:
                    log("[morpho-setup] V2 deployment blocked safely; no transaction was broadcast")
            elif legacy_cap > 0:
                log("[morpho-setup] legacy executor gas ceiling detected; V2 auto-deploy flag is off")
            os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"]=str(address)
            STORE.set_setting("morpho_executor_address",str(address))
        if not address:
            from contract_deployment import deploy, readiness
            preflight=readiness("morpho")
            safe_preflight={k:preflight.get(k) for k in (
                "ok","deployment_enabled","deployer_key_configured","deployer_key_valid","deployer_key_source",
                "deployer_address","deployer_native_balance_wei","deployment_gas_price_wei",
                "deployment_gas_price_cap_wei","deployment_gas_estimate","deployment_gas_limit",
                "deployment_cost_wei","deployment_cost_pol","missing")}
            log("[morpho-setup] deployment preflight: "+json.dumps(safe_preflight,default=str))
            auto_deploy=os.getenv("KRATOS_MORPHO_AUTO_DEPLOY","false").lower() in ("1","true","yes")
            if not auto_deploy:
                log("[morpho-setup] preflight only; automatic deployment is off and no transaction was broadcast")
            elif not preflight.get("ok"):
                log("[morpho-setup] deployment remains blocked; no transaction was broadcast")
            else:
                log("[morpho-setup] guarded one-time Polygon executor deployment requested")
                deployed=deploy(STORE,"morpho","DEPLOY_POLYGON_MAINNET")
                address=deployed["address"]
                os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"]=address
                STORE.set_setting("morpho_executor_address",address)
                log("[morpho-setup] verified executor deployed: "+address)
        allowlist_sync_enabled=os.getenv("KRATOS_MORPHO_ALLOWLIST_SYNC_ENABLED","false").strip().lower() in ("1","true","yes","on")
        if allowlist_sync_enabled:
            assets=[x.strip() for x in os.getenv("MORPHO_ALLOWED_ASSETS","").split(",") if x.strip()]
            if address and assets:
                configured=configure_morpho_allowlist(STORE,assets,True)
                log("[morpho-setup] token allowlist sync: "+json.dumps(configured,default=str)[:1800])
            markets=[x.strip() for x in os.getenv("MORPHO_ALLOWED_MARKETS","").split(",") if x.strip()]
            if markets:
                configured=update_morpho_market_allowlist(STORE,markets,True)
                log("[morpho-setup] market allowlist sync: "+json.dumps(configured,default=str)[:1800])
        else:
            log("[morpho-setup] explicit allowlist sync is disabled; no on-chain allowlist transactions submitted")
        log("[morpho-setup] "+json.dumps(morpho_execution_readiness(STORE),default=str)[:2500])
    except Exception as exc:
        log("[morpho-setup] blocked/failed safely: "+safe_error(exc))


def _strategy_activation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok":True,"status":"polygon_only","broadcast":False}
    enabled=os.getenv("KRATOS_STRATEGY_ACTIVATION_ENABLED","false").strip().lower() in ("1","true","yes","on")
    if not enabled:
        return {"ok":True,"status":"disabled_by_default","broadcast":False}
    from contract_deployment import readiness as deployment_readiness, deploy as deploy_contract
    outcomes=[]
    for kind,deploy_kind,flag in (("aave","aave","KRATOS_AAVE_AUTO_DEPLOY"),):
        if os.getenv(flag,"false").strip().lower() not in ("1","true","yes","on"):
            outcomes.append({"contract":kind,"status":"not_authorized_by_flag"}); continue
        with STORE.connect() as conn,conn.cursor() as cur:
            cur.execute("SELECT contract_address FROM contract_deployments WHERE contract_key=%s AND chain_id=137 AND status='verified' ORDER BY deployed_at DESC LIMIT 1",(deploy_kind,))
            row=cur.fetchone()
        if row:
            outcomes.append({"contract":kind,"status":"already_verified","address":row[0]}); continue
        preflight=deployment_readiness(deploy_kind)
        if not preflight.get("ok"):
            outcomes.append({"contract":kind,"status":"blocked_preflight","missing":preflight.get("missing",[])})
            continue
        try:
            deployed=deploy_contract(STORE,deploy_kind,"DEPLOY_POLYGON_MAINNET")
            outcomes.append({"contract":kind,"status":"deployed","result":deployed})
        except Exception as exc:
            outcomes.append({"contract":kind,"status":"deployment_failed","error":safe_error(exc)})
    allowlist_sync=os.getenv("KRATOS_STRATEGY_ALLOWLIST_SYNC_ENABLED","false").strip().lower() in ("1","true","yes","on")
    sync_result={"status":"not_authorized_by_flag","broadcast":False}
    if allowlist_sync:
        confirmation=os.getenv("KRATOS_STRATEGY_ALLOWLIST_SYNC_CONFIRMATION","")
        try:
            from strategy_admin import configure_polygon_strategy_allowlists
            sync_result=configure_polygon_strategy_allowlists(STORE,confirmation)
        except Exception as exc:
            sync_result={"ok":False,"broadcast":False,"status":"sync_failed","error":safe_error(exc)}
    return {"ok":True,"status":"activation_checked","broadcast":any(x.get("status")=="deployed" for x in outcomes) or bool(sync_result.get("broadcast")),
            "deployments":outcomes,"allowlist_sync":sync_result,"execution_flags_unchanged":True}

def _aave_v2_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Aave V2 adapter is Polygon-only", "broadcast": False}
    return scan_aave_v2_liquidations(STORE, run_id)


def _aave_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Aave V3 adapter is Polygon-only", "broadcast": False}
    discovery = scan_aave_liquidations(STORE, run_id)
    if not discovery.get("ok"):
        return {"ok": False, "discovery": discovery, "execution": {"enabled": False, "broadcast": False}}
    execution = execute_aave_candidates(STORE, limit=int(os.getenv("AAVE_EXECUTION_BATCH_LIMIT", "2")))
    return {"ok": True, "discovery": discovery, "execution": execution,
            "readiness": aave_execution_readiness(STORE)}


def _rnt_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "RNT Lend adapter is Polygon-only", "broadcast": False}
    # RNT Lend is a separate Aave V3 fork with its own Pool, DataProvider and oracle.
    # It is discovery-only: never route RNT candidates into the official Aave executor.
    return scan_rnt_liquidations(STORE, run_id)


def _compound_v3_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Compound V3 adapter is Polygon-only", "broadcast": False}
    return scan_compound_v3_liquidations(STORE, run_id)


def _fluid_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Fluid adapter is Polygon-only", "broadcast": False}
    return scan_fluid_liquidations(STORE, run_id)


def _wepiggy_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "WePiggy adapter is Polygon-only", "broadcast": False}
    return scan_wepiggy_liquidations(STORE, run_id)


def _cream_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "CREAM adapter is Polygon-only", "broadcast": False}
    return scan_cream_liquidations(STORE, run_id)


def _unitus_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Unitus adapter is Polygon-only", "broadcast": False}
    return scan_unitus_liquidations(STORE, run_id)


def _impermax_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Impermax adapter is Polygon-only", "broadcast": False}
    return scan_impermax_liquidations(STORE, run_id)


def _morpho_deployment_layer(run_id, network=None):
    """Retry the guarded Morpho executor deployment when gas and wallet gates permit."""
    if (network or "polygon").lower() != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only deployment"}
    if os.getenv("KRATOS_MORPHO_AUTO_DEPLOY", "false").lower() not in ("1", "true", "yes"):
        return {"ok": True, "skipped": True, "reason": "automatic deployment flag is off"}
    # The Neon setting is updated atomically with verified deployments and
    # takes precedence over a stale Render env address.
    address = STORE.get_setting("morpho_executor_address") or os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS")
    if address:
        return {"ok": True, "skipped": True, "reason": "verified executor address already configured", "address": address}
    from contract_deployment import deploy, readiness
    preflight = readiness("morpho")
    if not preflight.get("ok"):
        return {"ok": True, "skipped": True, "reason": "deployment preflight blocked",
                "missing": preflight.get("missing", []),
                "gas_price_wei": preflight.get("deployment_gas_price_wei"),
                "gas_price_cap_wei": preflight.get("deployment_gas_price_cap_wei")}
    deployed = deploy(STORE, "morpho", "DEPLOY_POLYGON_MAINNET")
    address = deployed["address"]
    os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"] = address
    STORE.set_setting("morpho_executor_address", address)
    return {"ok": True, "status": "verified", "address": address,
            "transaction_hash": deployed.get("transaction_hash"),
            "block_number": deployed.get("block_number")}


def startup_research():
    """Run the normal startup cycle, then one independent advanced research pass."""
    cycle_result=research_cycle()
    if isinstance(cycle_result,dict) and cycle_result.get("started") is False:
        return cycle_result
    advanced_result=_scheduled_run("advanced_research",_advanced_research_layer)
    log("[startup] advanced research: "+json.dumps(advanced_result,default=str)[:2200])
    return {"cycle":cycle_result,"advanced_research":advanced_result}


def _interval(name, default):
    try: return max(30, int(os.getenv(name, str(default))))
    except (TypeError, ValueError): return default

SCHEDULE = {
    "rpc": _interval("RPC_INTERVAL_SECONDS", 120),
    "rewards": _interval("REWARD_INTELLIGENCE_INTERVAL_SECONDS", 120),
    "profitability": _interval("REWARD_PROFITABILITY_INTERVAL_SECONDS", 300),
    "wallet_diagnostic": _interval("WALLET_DIAGNOSTIC_INTERVAL_SECONDS", 600),
    "harvest": _interval("PERMISSIONLESS_HARVEST_INTERVAL_SECONDS", 900),
    "advanced_research": _interval("ADVANCED_RESEARCH_INTERVAL_SECONDS", 21600),
    "morpho_deployment": _interval("MORPHO_DEPLOY_RETRY_INTERVAL_SECONDS", 600),
    "aave_v2_liquidations": _interval("AAVE_V2_SCAN_INTERVAL_SECONDS", 300),
    "aave_liquidations": _interval("AAVE_SCAN_INTERVAL_SECONDS", 300),
    "rnt_liquidations": _interval("RNT_SCAN_INTERVAL_SECONDS", 300),
    "compound_v3_liquidations": _interval("COMPOUND_V3_SCAN_INTERVAL_SECONDS", 300),
    "fluid_liquidations": _interval("FLUID_SCAN_INTERVAL_SECONDS", 300),
    "wepiggy_liquidations": _interval("WEPIGGY_SCAN_INTERVAL_SECONDS", 300),
    "cream_liquidations": _interval("CREAM_SCAN_INTERVAL_SECONDS", 300),
    "unitus_liquidations": _interval("UNITUS_SCAN_INTERVAL_SECONDS", 300),
    "impermax_liquidations": _interval("IMPERMAX_SCAN_INTERVAL_SECONDS", 600),
    "protocol_catalog": _interval("PROTOCOL_CATALOG_REFRESH_SECONDS", 21600),
    "strategy_activation": _interval("KRATOS_STRATEGY_ACTIVATION_INTERVAL_SECONDS", 600),
}
STATE["schedule"] = dict(SCHEDULE)
STATE["continuous_schedule_seconds"] = dict(CONTINUOUS_INTERVALS)
STATE["scan_mode"] = "polygon_new_heads_stream"
STATE["next_interval_seconds"] = min(CONTINUOUS_INTERVALS.values())
STATE["continuous_scan"] = {
    "mode": "starting", "chain_id": 137, "latest_block": None,
    "latest_block_hash": None, "last_block_at": None,
    "last_merkl_scan_at": None, "last_beefy_scan_at": None,
    "last_profitability_at": None, "last_morpho_scan_at": None, "last_aave_v2_scan_at": None, "last_aave_scan_at": None,
    "last_rnt_scan_at": None, "last_compound_v3_scan_at": None, "last_fluid_scan_at": None, "last_error": None,
}
COMPOUND_V2_FORK_LOCK = threading.Lock()
LAYER_LOCKS = {name: threading.Lock() for name in set(SCHEDULE) | set(CONTINUOUS_INTERVALS)}

def _scheduled_run(layer, operation):
    layer_lock = LAYER_LOCKS[layer]
    owns_run_lock = layer not in ("rewards", "profitability", "wallet_diagnostic", "harvest", "morpho_liquidations", "morpho_planner", "morpho_execution", "morpho_deployment", "aave_v2_liquidations", "aave_liquidations", "rnt_liquidations", "compound_v3_liquidations", "fluid_liquidations", "wepiggy_liquidations", "cream_liquidations", "unitus_liquidations", "impermax_liquidations", "strategy_activation")
    if owns_run_lock and not RUN_LOCK.acquire(blocking=False):
        log(f"[scheduler:{layer}] deferred: another research cycle is active")
        return None
    if not layer_lock.acquire(blocking=False):
        if owns_run_lock:
            RUN_LOCK.release()
        log(f"[scheduler:{layer}] deferred: same layer is active")
        return None
    compound_v2_lane = layer in ("wepiggy_liquidations", "cream_liquidations")
    if compound_v2_lane and not COMPOUND_V2_FORK_LOCK.acquire(blocking=False):
        layer_lock.release()
        if owns_run_lock:
            RUN_LOCK.release()
        log(f"[scheduler:{layer}] deferred: another Compound V2-family scan is active")
        return None
    run_id = str(uuid.uuid4())
    started = time.monotonic()
    with LOCK:
        STATE.update({"status": "running:" + layer, "started_at": utc(),
                      "last_run_id": run_id, "last_error": None})
        STATE.setdefault("layers", {})[layer] = {"status":"running","started_at":utc(),"run_id":run_id,"last_error":None}
    network = STATE.get("active_chain", "polygon")
    try:
        run_config=dict(os.environ); run_config["ACTIVE_CHAIN"]=network; run_config["RESEARCH_LAYER"]=layer
        STORE.start_run(run_id, run_config, os.getenv("RENDER_GIT_COMMIT"))
        log(f"[scheduler:{layer}] started run={run_id} active_chain={network}")
        result = operation(run_id, network)
        failed = isinstance(result, dict) and result.get("ok") is False
        status = "completed_with_errors" if failed else "completed"
        if _should_write_scheduled_artifact(layer, force=failed):
            STORE.artifact(run_id, "scheduled_layer_summary", layer + "-summary.json",
                           json.dumps({"layer": layer, "result": result}, sort_keys=True, default=str))
        STORE.finish_run(run_id, status, result.get("error") if failed else None)
        with LOCK:
            finished_at=utc()
            STATE.update({"status": status + ":" + layer, "finished_at": finished_at,
                          "last_error": result.get("error") if failed else None})
            STATE.setdefault("layers", {})[layer] = {"status":status,"started_at":STATE["layers"].get(layer,{}).get("started_at"),
                "finished_at":finished_at,"run_id":run_id,"last_error":result.get("error") if failed else None,
                "summary":{k:result.get(k) for k in ("ok","status","markets_scanned","unhealthy_candidates","processed","accounts_checked","liquidatable_accounts","candidate_collateral_pairs","available_liquidation_swaps","persisted_swaps","broadcast") if isinstance(result,dict) and k in result}}
        log(f"[scheduler:{layer}] finished duration={time.monotonic()-started:.2f}s result={json.dumps(result,default=str)[:1800]}")
        return result if not failed else None
    except Exception as exc:
        err = safe_error(exc)
        try:
            STORE.artifact(run_id, "scheduled_layer_error", layer + "-error.txt", err)
            STORE.finish_run(run_id, "failed", err)
        except Exception: pass
        with LOCK:
            finished_at=utc()
            STATE.update({"status": "failed:" + layer, "finished_at": finished_at, "last_error": err})
            STATE.setdefault("layers", {})[layer] = {"status":"failed","finished_at":finished_at,"run_id":run_id,"last_error":err}
        log(f"[scheduler:{layer}] ERROR {err}")
        return None
    finally:
        layer_lock.release()
        if compound_v2_lane:
            COMPOUND_V2_FORK_LOCK.release()
        if owns_run_lock:
            RUN_LOCK.release()

def _wallet_diagnostic_layer(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "reward scan or execution already active", "broadcast": False}
    try:
        return run_polygon_wallet_diagnostic(store=STORE, run_id=run_id)
    finally:
        REWARD_LOCK.release()

def _reward_profitability_layer(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "another wallet reward operation is active", "broadcast": False}
    try:
        if network != "polygon":
            return {"ok": True, "skipped": True, "reason": "Polygon-only scope", "broadcast": False}
        return run_polygon_merkl_claim(store=STORE, run_id=run_id, allow_broadcast=False)
    finally:
        REWARD_LOCK.release()

def _reward_execution_layer(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "reward scan or execution already active", "broadcast": False}
    try:
        if network != "polygon":
            return {"ok": True, "skipped": True, "reason": "execution is Polygon-only", "broadcast": False}
        return run_polygon_merkl_claim(store=STORE, run_id=run_id)
    finally:
        REWARD_LOCK.release()


def _permissionless_harvest_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "permissionless harvest is Polygon-only", "broadcast": False}
    if os.getenv("KRATOS_BEEFY_RESEARCH_ENABLED", "false").strip().lower() not in ("1","true","yes","on"):
        return {"ok": True, "skipped": True, "status": "disabled_by_scope",
                "reason": "Beefy harvest research is disabled; the active reward scope is Polygon Merkl.",
                "broadcast": False}
    if not HARVEST_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "permissionless harvest scan already active", "broadcast": False}
    try:
        return scan_polygon_beefy_harvests(STORE, run_id)
    finally:
        HARVEST_LOCK.release()

def _morpho_liquidation_layer(run_id, network=None):
    """Discovery only: scan market/borrower pages without holding up planning."""
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho discovery", "broadcast": False}
    discovery = scan_morpho_liquidations(STORE, run_id)
    return {"ok": discovery.get("ok") is not False,
            "discovery": discovery,
            "unhealthy_candidates": discovery.get("unhealthy_candidates"),
            "broadcast": False}


def _morpho_planner_layer(run_id, network=None):
    """Plan from the latest persisted candidates independently of discovery pagination."""
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho planning", "broadcast": False}
    planner = plan_morpho_liquidations(STORE, run_id)
    log("[morpho-planner] plan pass: " + json.dumps({
        "ok": planner.get("ok"),
        "status": planner.get("status"),
        "plans_created": planner.get("plans_created"),
        "candidates_checked": planner.get("candidates_checked"),
        "execution_gas_eligible": planner.get("execution_gas_eligible"),
    }, default=str))
    return {"ok": planner.get("ok") is not False, "planner": planner, "broadcast": False}


def _morpho_execution_layer(run_id, network=None):
    """Fast lane: consume existing plans only; never run discovery or planning here."""
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho execution", "broadcast": False}
    batch_limit = int(os.getenv("MORPHO_EXECUTION_BATCH_LIMIT", "50"))
    log("[morpho-fast-lane] checking existing plans")
    execution = execute_morpho_candidates(STORE, limit=batch_limit)
    log("[morpho-fast-lane] execution pass: " + json.dumps({
        "status": execution.get("status"),
        "processed": execution.get("processed"),
        "broadcast": execution.get("broadcast"),
        "profitable_simulations": execution.get("profitable_simulations"),
    }, default=str))
    enabled = os.getenv("KRATOS_MORPHO_EXECUTION_ENABLED", "false").strip().lower() in ("1","true","yes","on")
    execution_ok = execution.get("ok") is not False
    if not enabled:
        execution_ok = True
    return {"ok": execution_ok, "execution": execution,
            "profit_milestone": morpho_profit_milestone(STORE),
            "broadcast": bool(execution.get("broadcast"))}

def _protocol_catalog_layer(run_id, network=None):
    """Refresh all 50+ Polygon lending protocol profiles and public metadata."""
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon lending catalogue is Polygon-scoped"}
    return sync_polygon_protocol_catalog(STORE)


def _rpc_layer(run_id, network=None):
    rows = collect_rpc(STORE, run_id)
    return {"ok": bool(rows) and all(r.get("success") for r in rows), "endpoints_checked": len(rows),
            "successful": sum(1 for r in rows if r.get("success")),
            "failures": [r.get("chain_key") for r in rows if not r.get("success")]}

_LAST_DISCOVERY_FINGERPRINT = None

def _discovery_layer(run_id, network=None):
    return {"ok":True,"status":"disabled_by_scope","reason":"Full multi-chain cataloguing is not part of Polygon Morpho execution."}

def _advanced_research_layer(run_id, network=None):
    return collect_advanced_research(STORE,run_id,include_base_markets=False)

def _continuous_block_received(block_number, block_hash, mode):
    """A new Polygon block is the trigger; source adapters are debounced in seconds."""
    now = time.monotonic()
    with LOCK:
        scan = STATE.setdefault("continuous_scan", {})
        scan.update({
            "mode": mode, "chain_id": 137, "latest_block": block_number,
            "latest_block_hash": block_hash, "last_block_at": utc(),
            "last_error": None,
        })
    operations = {
        "rewards": _collect_rewards,
        "profitability": _reward_profitability_layer,
        "wallet_diagnostic": _wallet_diagnostic_layer,
        "harvest": _permissionless_harvest_layer,
        "morpho_liquidations": _morpho_liquidation_layer,
        "morpho_planner": _morpho_planner_layer,
        "morpho_execution": _morpho_execution_layer,
        "aave_v2_liquidations": _aave_v2_liquidation_layer,
        "aave_liquidations": _aave_liquidation_layer,
        "rnt_liquidations": _rnt_liquidation_layer,
        "compound_v3_liquidations": _compound_v3_liquidation_layer,
        "fluid_liquidations": _fluid_liquidation_layer,
        "wepiggy_liquidations": _wepiggy_liquidation_layer,
        "cream_liquidations": _cream_liquidation_layer,
        "unitus_liquidations": _unitus_liquidation_layer,
        "impermax_liquidations": _impermax_liquidation_layer,
    }
    for name, operation in operations.items():
        with CONTINUOUS_TRIGGER_LOCK:
            if now - CONTINUOUS_LAST_RUN[name] < CONTINUOUS_INTERVALS[name]:
                continue
            CONTINUOUS_LAST_RUN[name] = now
        def launch(layer=name, fn=operation):
            result = _scheduled_run(layer, fn)
            with LOCK:
                scan = STATE.setdefault("continuous_scan", {})
                if isinstance(result, dict):
                    if layer == "rewards":
                        scan["last_merkl_scan_at"] = utc()
                    elif layer == "harvest":
                        scan["last_beefy_scan_at"] = utc()
                    elif layer == "profitability":
                        scan["last_profitability_at"] = utc()
                    elif layer == "morpho_liquidations":
                        scan["last_morpho_scan_at"] = utc()
                    elif layer == "morpho_planner":
                        scan["last_morpho_planner_at"] = utc()
                    elif layer == "morpho_execution":
                        scan["last_morpho_execution_at"] = utc()
                    elif layer == "aave_v2_liquidations":
                        scan["last_aave_v2_scan_at"] = utc()
                    elif layer == "aave_liquidations":
                        scan["last_aave_scan_at"] = utc()
                    elif layer == "rnt_liquidations":
                        scan["last_rnt_scan_at"] = utc()
                    elif layer == "compound_v3_liquidations":
                        scan["last_compound_v3_scan_at"] = utc()
                    elif layer == "fluid_liquidations":
                        scan["last_fluid_scan_at"] = utc()
                    elif layer == "wepiggy_liquidations":
                        scan["last_wepiggy_scan_at"] = utc()
                    elif layer == "cream_liquidations":
                        scan["last_cream_scan_at"] = utc()
                    elif layer == "unitus_liquidations":
                        scan["last_unitus_scan_at"] = utc()
                    elif layer == "impermax_liquidations":
                        scan["last_impermax_scan_at"] = utc()
                    if result.get("ok") is False:
                        scan["last_error"] = str(result.get("error") or result.get("status") or "scan_failed")[:300]
        threading.Thread(target=launch, daemon=True, name="continuous-" + name).start()


def continuous_block_stream():
    watcher = PolygonBlockWatcher(_continuous_block_received, log=log)
    with LOCK:
        STATE.setdefault("continuous_scan", {})["mode"] = "connecting"
    watcher.run()


def scheduler():
    # Polygon newHeads plus HTTP polling drive fast lanes; this loop schedules only slow maintenance.
    operations = {
        "rpc": _rpc_layer,
        "advanced_research": _advanced_research_layer,
        "morpho_deployment": _morpho_deployment_layer,
        "aave_v2_liquidations": _aave_v2_liquidation_layer,
        "aave_liquidations": _aave_liquidation_layer,
        "rnt_liquidations": _rnt_liquidation_layer,
        "compound_v3_liquidations": _compound_v3_liquidation_layer,
        "fluid_liquidations": _fluid_liquidation_layer,
        "wepiggy_liquidations": _wepiggy_liquidation_layer,
        "cream_liquidations": _cream_liquidation_layer,
        "unitus_liquidations": _unitus_liquidation_layer,
        "impermax_liquidations": _impermax_liquidation_layer,
        "protocol_catalog": _protocol_catalog_layer,
        "strategy_activation": _strategy_activation_layer,
    }
    # Stagger Polygon-only Morpho/Aave work and keep deployment/activation behind explicit flags.
    offsets = {
               "aave_v2_liquidations": 150, "aave_liquidations": 180, "rnt_liquidations": 210,
               "compound_v3_liquidations": 240, "fluid_liquidations": 270, "wepiggy_liquidations": 300, "cream_liquidations": 330, "unitus_liquidations": 360, "impermax_liquidations": 390,
               "strategy_activation": 360}
    now = time.monotonic()
    due = {name: now + offsets.get(name, SCHEDULE[name]) for name in operations}

    def execute_and_reschedule(name, operation):
        result = _scheduled_run(name, operation)
        interval = result.get("next_interval_seconds", SCHEDULE[name]) if isinstance(result, dict) else SCHEDULE[name]
        due[name] = time.monotonic() + max(30, int(interval))

    while True:
        now = time.monotonic()
        with LOCK:
            STATE["scheduler_last_tick"] = utc()
        for name, operation in operations.items():
            if now >= due[name]:
                due[name] = now + SCHEDULE[name]
                threading.Thread(target=execute_and_reschedule, args=(name, operation),
                                 daemon=True, name="research-" + name).start()
        time.sleep(1)

class Handler(BaseHTTPRequestHandler):
    def respond(self,status,body,ctype="application/json"):
        data=body.encode()
        self.send_response(status); self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(data))); self.end_headers()
        self.wfile.write(data)
    def do_HEAD(self):
        if self.path not in ("/","/health","/ping"):
            self.send_response(404); self.end_headers(); return
        if self.path=="/ping":
            status=200
        else:
            try:
                with STORE.connect() as conn: conn.execute("SELECT 1")
                status=200
            except Exception:
                status=503
        self.send_response(status)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length","0")
        self.end_headers()
    def do_GET(self):
        if self.path=="/ping":
            self.respond(200,json.dumps({"ok":True,"service":"script-test-research","probe":"lightweight"}))
        elif self.path in ("/","/health"):
            try:
                with STORE.connect() as conn: conn.execute("SELECT 1")
                db="connected"
            except Exception as exc: db="error: "+safe_error(exc)
            with LOCK:
                STATE["db"]="connected" if db=="connected" else "error"
                payload={"ok":db=="connected","service":"script-test-research","status":STATE["status"],"db":STATE["db"],
                         "scheduler_last_tick":STATE.get("scheduler_last_tick"),
                         "layers":STATE.get("layers",{}),"continuous_scan":STATE.get("continuous_scan",{})}
            self.respond(200 if payload["ok"] else 503,json.dumps(payload))
        elif self.path=="/status":
            with LOCK: self.respond(200,json.dumps(STATE,default=str))
        elif self.path=="/network":
            network=STATE.get("active_chain","polygon")
            self.respond(200,json.dumps({"ok":True,"active_chain":"polygon","chain_id":137,
                "supported_chains":{"polygon":137},"network_lock":"polygon_only",
                "rpc_configured":bool(os.getenv("POLYGON_RPC_URL")),
                "reward_source":"merkl",
                "opportunity_scanner":"disabled_by_scope","opportunity_interval_seconds":0,
                "cross_dex_enabled":False,"cross_chain_enabled":False,
                "opportunity_execution_enabled":False,"aave_v2_liquidation_discovery_enabled":True,
                "aave_v2_scan_interval_seconds":SCHEDULE["aave_v2_liquidations"],
                "aave_liquidation_discovery_enabled":True,
                "rnt_liquidation_discovery_enabled":True,
                "compound_v3_liquidation_discovery_enabled":True,
                "fluid_liquidation_discovery_enabled":True,
                "aave_liquidation_execution_enabled":os.getenv("KRATOS_AAVE_EXECUTION_ENABLED","false").lower() in ("1","true","yes"),
                                "aave_scan_interval_seconds":SCHEDULE["aave_liquidations"]}))

        elif self.path=="/aave/execution-readiness":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                self.respond(200,json.dumps(aave_execution_readiness(STORE),default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/aave/candidates":
            try:
                with STORE.connect() as conn, conn.cursor() as cur:
                    cur.execute("SELECT borrower_address,debt_asset,collateral_asset,health_factor::text,estimated_net_profit_usd,verified_block,observed_at,status FROM aave_liquidation_candidates ORDER BY observed_at DESC LIMIT 100")
                    rows=[dict(zip([x.name for x in cur.description],row)) for row in cur.fetchall()]
                self.respond(200,json.dumps({"ok":True,"chain_id":137,"candidates":rows},default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/morpho/execution-readiness":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                self.respond(200,json.dumps(morpho_execution_readiness(STORE),default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/morpho/market-allowlist":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                self.respond(200,json.dumps({"ok":True,"markets":list_morpho_market_allowlist(STORE)},default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/morpho/profit-milestone":
            try:
                self.respond(200,json.dumps({"ok":True,**morpho_profit_milestone(STORE)},default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/morpho/candidates":
            try:
                with STORE.connect() as conn, conn.cursor() as cur:
                    cur.execute("""SELECT market_id, borrower_address, borrow_shares::text, collateral_assets::text,
                      verified_block, observed_at, status FROM morpho_liquidation_candidates
                      WHERE status='unhealthy_candidate' ORDER BY observed_at DESC LIMIT 100""")
                    columns=[item.name for item in cur.description]
                    rows=[dict(zip(columns,row)) for row in cur.fetchall()]
                self.respond(200,json.dumps({"ok":True,"chain_id":137,"candidates":rows},default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/contracts/deployment-readiness":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            from contract_deployment import readiness
            try:
                kind="morpho"
                self.respond(200,json.dumps({"ok":True,"targets":{
                    "aave":readiness("aave"),"morpho":readiness("morpho")}},default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/contracts/deployments":
            try:
                from contract_deployment import list_deployments
                self.respond(200,json.dumps({"ok":True,"deployments":list_deployments(STORE)},default=str))
            except Exception as exc:
                self.respond(500,json.dumps({"ok":False,"error":safe_error(exc)}))
        elif self.path=="/logs":
            content=OUTPUT_LOG.read_text(errors="replace")[-100000:] if OUTPUT_LOG.exists() else "No logs yet."
            self.respond(200,content,"text/plain; charset=utf-8")
        else: self.respond(404,json.dumps({"error":"not_found"}))
    def do_POST(self):

        if self.path=="/contracts/deploy":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if length>8192: raise ValueError("request too large")
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                from contract_deployment import deploy, readiness
                kind=str(body.get("contract","")).lower()
                if body.get("mode")=="preflight":
                    self.respond(200,json.dumps({"ok":True,"readiness":readiness(kind)},default=str)); return
                result=deploy(STORE,kind,body.get("confirmation"))
                if result.get("status") in ("verified","already_verified") and result.get("address"):
                    if kind=="morpho":
                        os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"]=result["address"]
                        STORE.set_setting("morpho_executor_address",result["address"])
                    elif kind=="aave":
                        STORE.set_setting("aave_executor_address",result["address"])
                log("[contract-deploy] "+json.dumps({k:v for k,v in result.items() if k!="broadcast_output"},default=str))
                self.respond(200,json.dumps(result,default=str))
            except Exception as exc:
                log("[contract-deploy] blocked/failed: "+safe_error(exc))
                self.respond(400,json.dumps({"ok":False,"error":safe_error(exc)}))
            return
        if self.path=="/morpho/executor-pause":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if length>8192: raise ValueError("request too large")
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                paused=body.get("paused")
                if not isinstance(paused,bool): raise ValueError("paused must be a JSON boolean")
                result=set_morpho_executor_paused(STORE,paused)
                log("[morpho-pause] "+json.dumps(result,default=str))
                self.respond(200,json.dumps(result,default=str))
            except Exception as exc:
                log("[morpho-pause] blocked/failed: "+safe_error(exc))
                self.respond(400,json.dumps({"ok":False,"error":safe_error(exc)}))
            return
        if self.path=="/morpho/market-allowlist":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if length>8192: raise ValueError("request too large")
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                market_ids=body.get("market_ids")
                if not isinstance(market_ids,list): raise ValueError("market_ids must be a JSON array")
                enabled=body.get("enabled",True)
                if not isinstance(enabled,bool): raise ValueError("enabled must be a JSON boolean")
                result=update_morpho_market_allowlist(STORE,market_ids,enabled)
                self.respond(200,json.dumps(result,default=str))
            except Exception as exc:
                self.respond(400,json.dumps({"ok":False,"error":safe_error(exc)}))
            return
        if self.path=="/morpho/allowlist":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if length>8192: raise ValueError("request too large")
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                assets=body.get("assets")
                if not isinstance(assets,list): raise ValueError("assets must be a JSON array")
                allowed=body.get("allowed",True)
                if not isinstance(allowed,bool): raise ValueError("allowed must be a JSON boolean")
                result=configure_morpho_allowlist(STORE,assets,allowed)
                self.respond(200,json.dumps(result,default=str))
            except Exception as exc:
                self.respond(400,json.dumps({"ok":False,"error":safe_error(exc)}))
            return
        if self.path=="/strategies/allowlist-sync":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if length>8192: raise ValueError("request too large")
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                from strategy_admin import configure_polygon_strategy_allowlists
                result=configure_polygon_strategy_allowlists(STORE,body.get("confirmation"))
                log("[strategy-admin] "+json.dumps(result,default=str)[:3000])
                self.respond(200 if result.get("ok") else 409,json.dumps(result,default=str))
            except Exception as exc:
                log("[strategy-admin] blocked/failed: "+safe_error(exc))
                self.respond(400,json.dumps({"ok":False,"broadcast":False,"error":safe_error(exc)}))
            return
        if self.path=="/network":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                network=str(body.get("chain","")).lower()
                if network != "polygon":
                    self.respond(400,json.dumps({"error":"network_locked","supported":["polygon"],"chain_id":137})); return
                with NETWORK_SWITCH_LOCK:
                    STORE.set_setting("active_chain","polygon")
                    with LOCK:
                        STATE["active_chain"]="polygon"
                        STATE["network_changed_at"]=utc()
                self.respond(200,json.dumps({"ok":True,"active_chain":"polygon","chain_id":137,"network_lock":"polygon_only"}))
            except Exception as exc:
                self.respond(400,json.dumps({"error":safe_error(exc)}))
            return
        if self.path!="/run": self.respond(404,json.dumps({"error":"not_found"})); return
        token=os.getenv("CONTROL_TOKEN")
        if not token or self.headers.get("Authorization")!="Bearer "+token:
            self.respond(401,json.dumps({"error":"unauthorized"})); return
        threading.Thread(target=research_cycle,daemon=True,name="manual-research-cycle").start()
        self.respond(202,json.dumps({"accepted":True,"message":"research cycle queued"}))
    def log_message(self,fmt,*args): log("[http] "+fmt%args)

if __name__=="__main__":
    STORE=ResearchStore()
    port=int(os.getenv("PORT","10000"))
    server=ThreadingHTTPServer(("0.0.0.0",port),Handler)
    threading.Thread(target=server.serve_forever,daemon=True,name="http-server").start()
    log(f"HTTP service listening on 0.0.0.0:{port}")
    _log_external_archive_status()

    try:
        if (os.getenv("KRATOS_ARCHIVE_LEGACY","0").lower() in ("1","true","yes") and os.getenv("KRATOS_ENABLE_EXTERNAL_ARCHIVE","false").lower() in ("1","true","yes")):
            with LOCK: STATE.update({"status":"archiving_legacy_evidence","db":"archiving"})
            log("[archive] starting verified legacy evidence migration")
            from archive_existing import run_legacy_archive
            archive_result=run_legacy_archive(STORE)
            log("[archive] legacy evidence archive: "+json.dumps(archive_result,default=str)[:2500])
        STORE.migrate()
        ensure_morpho_schema(STORE)
        _startup_morpho_setup()
        persisted_chain=STORE.get_setting("active_chain")
        selected_chain="polygon"
        if persisted_chain != "polygon":
            STORE.set_setting("active_chain","polygon")
        with LOCK:
            STATE["db"]="connected"
            STATE["active_chain"]=selected_chain
            STATE["status"]="ready"
    except Exception as exc:
        with LOCK: STATE.update({"db":"error","last_error":safe_error(exc),"status":"startup_error"})
        log("[startup] database unavailable: "+safe_error(exc))

    if STATE.get("db")=="connected":
        # Run one complete evidence cycle immediately after boot; stagger independent clocks.
        threading.Thread(target=startup_research,daemon=True,name="startup-research-cycle").start()
        threading.Thread(target=scheduler,daemon=True,name="research-scheduler").start()
        threading.Thread(target=continuous_block_stream,daemon=True,name="polygon-block-stream").start()
    server.serve_forever()
