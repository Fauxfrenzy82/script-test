#!/usr/bin/env python3
"""Research orchestrator: immutable Neon evidence + read-only RPC/catalog scans + local fork simulations."""
from __future__ import annotations
import json, os, re, subprocess, threading, time, uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from research_store import ResearchStore
from security_utils import redact_secrets
from market_discovery import collect_market_discovery, collect_market_quotes
from opportunity_engine import collect_opportunities
from advanced_research import collect_advanced_research
from gas_intelligence import collect_gas_intelligence
from capital_intelligence import collect_capital_universe, collect_capital_allocation
from storage_archive import EvidenceArchive
from collectors import collect_rpc, collect_beefy_catalog, collect_defillama_protocols, collect_beefy_economics, beefy_config, discover_beefy_fork_target
from reward_intelligence import collect_reward_intelligence
from reward_execution import run_polygon_merkl_claim
from wallet_diagnostic import run_polygon_wallet_diagnostic
from opportunity_simulation import collect_opportunity_simulations
from permissionless_harvest import scan_polygon_beefy_harvests
from continuous_scanner import PolygonBlockWatcher
from morpho_liquidation import scan_morpho_liquidations, ensure_morpho_schema
from morpho_opportunity_planner import plan_morpho_liquidations
from aave_liquidation import scan_aave_liquidations
from aave_execution import execute_aave_candidates, aave_execution_readiness
from arbitrage_execution import execute_arbitrage_candidates, arbitrage_execution_readiness
from morpho_execution import execute_morpho_candidates, morpho_execution_readiness, morpho_profit_milestone, configure_morpho_allowlist, update_morpho_market_allowlist, list_morpho_market_allowlist

ROOT=Path(__file__).resolve().parent
LOG_DIR=ROOT/"logs"; LOG_DIR.mkdir(exist_ok=True)
OUTPUT_LOG=LOG_DIR/"research-runner.log"
STATE={"status":"starting","started_at":None,"finished_at":None,"last_run_id":None,
       "last_error":None,"db":"unknown","active_chain":os.getenv("ACTIVE_CHAIN","polygon").lower(),"next_interval_seconds":int(os.getenv("RUN_INTERVAL_SECONDS","21600")),
       "layers":{},"scheduler_last_tick":None}
LOCK=threading.Lock()
RUN_LOCK=threading.Lock()
REWARD_LOCK=threading.Lock()
HARVEST_LOCK=threading.Lock()
NETWORK_SWITCH_LOCK=threading.Lock()
STORE=None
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
    "morpho_liquidations": _continuous_interval("CONTINUOUS_MORPHO_REFRESH_SECONDS", 15, 5),
}
_continuous_start = time.monotonic()
CONTINUOUS_LAST_RUN = {
    "rewards": _continuous_start - CONTINUOUS_INTERVALS["rewards"],
    "harvest": _continuous_start - CONTINUOUS_INTERVALS["harvest"],
    "profitability": _continuous_start - max(0, CONTINUOUS_INTERVALS["profitability"] - 15),
    "wallet_diagnostic": _continuous_start - max(0, CONTINUOUS_INTERVALS["wallet_diagnostic"] - 30),
    "morpho_liquidations": _continuous_start - CONTINUOUS_INTERVALS["morpho_liquidations"],
}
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

def redact(text):
    value=str(text)
    for key,secret in os.environ.items():
        if secret and re.search(r"(URL|DATABASE|KEY|TOKEN|SECRET|PASSWORD)",key,re.I): value=value.replace(secret,"[REDACTED]")
    return value

def safe_error(exc):
    return redact_secrets(type(exc).__name__ + ": " + str(exc))[:1500]


def _storage_guard():
    limit_mb=max(128,int(os.getenv("DB_STORAGE_SOFT_LIMIT_MB","900")))
    size=STORE.database_size_bytes()
    limit=limit_mb*1024*1024
    archive_status=EvidenceArchive().usage_status()
    archive_allowed=(not archive_status.get("enabled") or archive_status.get("writes_allowed",False))
    return {"database_bytes":size,"database_mb":round(size/1024/1024,2),
            "soft_limit_mb":limit_mb,"archive_storage":archive_status,
            "catalog_writes_allowed":size<limit and archive_allowed}

def run_forge(run_id, suite, test_path, rpc_env, target_env=None, measured_gas_price=None, network=None):
    network = network or STATE.get("active_chain", "polygon")
    cfg = beefy_config(network) if suite == "beefy" else {}
    if suite == "beefy":
        rpc = cfg.get("rpc_url")
        target = cfg.get("strategy")
        vault_target = None
        if not rpc:
            log(f"[suite:{suite}] skipped: no {network} Beefy RPC configured")
            return {"suite":suite,"outcome":"skipped","reason":f"{network} Beefy RPC not configured","chain_key":network}
        if not target and network=="polygon":
            selection=discover_beefy_fork_target(STORE,run_id,network)
            if selection.get("ok") and selection.get("kind")=="vault":
                vault_target=selection["address"]
                log(f"[suite:{suite}] selected Polygon Beefy vault={selection['vault_id']} TVL_USD={selection.get('tvl_usd')} selection={selection.get('selection')}")
            elif selection.get("ok") and selection.get("kind")=="none":
                reason=selection.get("reason","No active Polygon Beefy vault candidate")
                STORE.simulation(run_id,{"suite":"beefy","chain_key":"polygon","chain_id":137,
                    "test_name":test_path,"outcome":"passed_no_candidate","metrics":{"target_selection":selection}})
                log(f"[suite:{suite}] passed_no_candidate: {reason}")
                return {"suite":suite,"outcome":"passed_no_candidate","reason":reason,"chain_key":network,"chain_id":137}
            elif not selection.get("ok"):
                log(f"[suite:{suite}] skipped: Polygon target discovery failed: {selection.get('error')}")
                return {"suite":suite,"outcome":"skipped","reason":selection.get("error"),"chain_key":network}
        if not target and not vault_target:
            log(f"[suite:{suite}] skipped: no chain-specific Beefy strategy or Polygon vault target available")
            return {"suite":suite,"outcome":"skipped","reason":"no chain-specific Beefy fork target configured or discoverable","chain_key":network}
    else:
        rpc=os.getenv(rpc_env)
        target=os.getenv(target_env) if target_env else None
    if not rpc:
        log(f"[suite:{suite}] skipped: {rpc_env} not configured")
        return {"suite":suite,"outcome":"skipped","reason":f"{rpc_env} not configured"}
    if target_env and suite != "beefy" and not target:
        log(f"[suite:{suite}] skipped: {target_env} not configured")
        return {"suite":suite,"outcome":"skipped","reason":f"{target_env} not configured"}
    cmd=["forge","test","--match-path",test_path,"-vvvv"]
    env=os.environ.copy(); env.setdefault("FOUNDRY_PROFILE","ci")
    if suite == "beefy":
        env["BEEFY_RPC_URL"] = rpc
        if target:
            env["BEEFY_STRATEGY"] = target
            env.pop("BEEFY_VAULT_ADDRESS",None)
        else:
            env.pop("BEEFY_STRATEGY",None)
            env["BEEFY_VAULT_ADDRESS"] = vault_target
        env["BEEFY_CHAIN_KEY"] = network
        env["BEEFY_GAS_TOKEN_SYMBOL"] = cfg["gas_token_symbol"]
        env["BEEFY_REWARD_TOKEN_SYMBOL"] = cfg["reward_token_symbol"]
    if not env.get("SIM_GAS_PRICE_WEI") and measured_gas_price: env["SIM_GAS_PRICE_WEI"]=str(measured_gas_price)
    log(f"[suite:{suite}] start path={test_path}")
    started=time.monotonic()
    try:
        proc=subprocess.run(cmd,cwd=ROOT,env=env,text=True,stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,timeout=int(os.getenv("FORGE_TIMEOUT_SECONDS","1800")))
        output=redact(proc.stdout or "")
        artifact_id=STORE.artifact(run_id,"forge_trace",suite+"-forge-output.log",output[-2_000_000:])
        (LOG_DIR/(suite+"-forge-output.log")).write_text(output,encoding="utf-8",errors="replace")
        outcome="passed" if proc.returncode==0 else "failed"
        if outcome=="passed" and suite=="liquity" and not re.search(r"liquidatable=\d+ at simulated drop",output):
            outcome="passed_no_candidate"
        block_match=re.search(r"fork chainid=(\d+) block=(\d+)",output)
        if not block_match: block_match=re.search(r"fork block=(\d+)",output)
        chain_id=int(block_match.group(1)) if block_match and len(block_match.groups())>1 else (cfg["chain_id"] if suite=="beefy" else 1 if suite=="liquity" else None)
        fork_block=int(block_match.group(2)) if block_match and len(block_match.groups())>1 else (int(block_match.group(1)) if block_match else None)
        gas_match=re.search(r"(?:harvest ok|batchLiquidateTroves ok),? gas~(\d+)",output)
        reward_match=re.search(r"(?:fee-token|harvester native) delta=(\d+)",output)
        gas_price_match=re.search(r"simulated gas price wei=(\d+)",output)
        cost_match=re.search(r"estimated internal gas cost wei=(\d+)",output)
        reward_wei=int(reward_match.group(1)) if reward_match else None
        gas_cost_wei=int(cost_match.group(1)) if cost_match else None
        net_fee_token=(reward_wei-gas_cost_wei)/1e18 if reward_wei is not None and gas_cost_wei is not None else None
        drop_match=re.search(r"simulated drop bps=(\d+)",output)
        liquidatable_match=re.search(r"liquidatable=(\d+)",output)
        preview_match=re.search(r"callReward\(\) preview=(\d+)",output)
        reward_asset_match=re.search(r"\[reward-asset\] address=(0x[a-fA-F0-9]{40})",output)
        reward_token_address=reward_asset_match.group(1) if reward_asset_match else None
        resolved_strategy_match=re.search(r"\[resolved-strategy\] address=(0x[a-fA-F0-9]{40})",output)
        resolved_strategy=resolved_strategy_match.group(1) if resolved_strategy_match else target
        reward_decimals_match=re.search(r"\[reward-asset\] decimals=(\d+)",output)
        reward_token_decimals=int(reward_decimals_match.group(1)) if reward_decimals_match else None
        STORE.simulation(run_id,{
          "suite":suite,"chain_key":"ethereum" if suite=="liquity" else network,"chain_id":chain_id,
          "fork_block":fork_block,"target_address":resolved_strategy if suite=="beefy" else (os.getenv(target_env) if target_env else None),
          "test_name":test_path,"outcome":outcome,"gas_used":int(gas_match.group(1)) if gas_match else None,
          "simulated_gas_price_wei":gas_price_match.group(1) if gas_price_match else None,
          "estimated_gas_cost_native":(gas_cost_wei/1e18) if gas_cost_wei is not None else None,
          "native_reward_delta_wei":str(reward_wei) if reward_wei is not None else None,
          "metrics":{"exit_code":proc.returncode,"duration_seconds":round(time.monotonic()-started,3),
                     "forge_test_summary":re.findall(r"(?:Suite result:|Ran \d+ test suite)",output)[-5:],
                     "simulated_price_drop_bps":int(drop_match.group(1)) if drop_match else None,
                     "liquidatable_troves":int(liquidatable_match.group(1)) if liquidatable_match else 0 if suite=="liquity" else None,
                     "actual_liquidation_executed":bool(re.search(r"liquidatable=\d+ at simulated drop",output)) if suite=="liquity" else None,
                     "no_candidate_reason":"single_trove_guard_or_none_in_scan" if suite=="liquity" and not re.search(r"liquidatable=\d+ at simulated drop",output) else None,
                     "call_reward_preview_base_units":preview_match.group(1) if preview_match else None,
                     "reward_token_address":reward_token_address,"reward_token_decimals":reward_token_decimals,"vault_address":vault_target,
                     "net_fee_token_before_outer_overhead":net_fee_token,
                     
                     "economic_scope":"internal-call gas estimate only; USD valuation is stored separately in economic_estimates; excludes transaction intrinsic/outer overhead",
                     "reward_token_symbol":cfg["reward_token_symbol"] if suite=="beefy" else "WETH","gas_token_symbol":cfg["gas_token_symbol"] if suite=="beefy" else "ETH",
                     "net_native_equivalent_before_outer_overhead":net_fee_token,
                     "net_equivalence_assumption":"diagnostic only: reward and gas units are native/wrapped-native; use chain-specific USD valuation for comparison",
                     "trace_artifact_id":artifact_id}
        })
        log(f"[suite:{suite}] {outcome} exit={proc.returncode} duration={time.monotonic()-started:.2f}s artifact={artifact_id}")
        if proc.returncode: log(f"[suite:{suite}] tail={output[-1800:]}")
        return {"suite":suite,"outcome":outcome,"exit_code":proc.returncode,"duration_seconds":round(time.monotonic()-started,3),"artifact_id":artifact_id,
                "fork_block":fork_block,"gas_used":int(gas_match.group(1)) if gas_match else None,
                "simulated_gas_price_wei":gas_price_match.group(1) if gas_price_match else None,
                "native_reward_delta_wei":reward_wei,"estimated_gas_cost_wei":gas_cost_wei,"reward_token_address":reward_token_address,"reward_token_decimals":reward_token_decimals,"target_address":resolved_strategy,"vault_address":vault_target}
    except Exception as exc:
        err=safe_error(exc); STORE.artifact(run_id,"suite_error",suite+"-error.txt",err)
        STORE.simulation(run_id,{"suite":suite,"chain_key":network if suite=="beefy" else "ethereum",
            "chain_id":137 if suite=="beefy" and network=="polygon" else 1 if suite=="beefy" or suite=="liquity" else None,
            "test_name":test_path,"outcome":"error","metrics":{"error":err}})
        log(f"[suite:{suite}] ERROR {err}")
        return {"suite":suite,"outcome":"error","error":err}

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
            "rpc": rpc_rows, "reward_intelligence": rewards, "errors": errors,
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



def _startup_morpho_setup():
    """Resolve/deploy the executor once, then sync explicit operator allowlists."""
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
            os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"]=str(address)
            STORE.set_setting("morpho_executor_address",str(address))
        if not address and os.getenv("KRATOS_MORPHO_AUTO_DEPLOY","false").lower() in ("1","true","yes"):
            from contract_deployment import deploy, readiness
            preflight=readiness("morpho")
            safe_preflight={k:preflight.get(k) for k in (
                "ok","deployment_enabled","deployer_key_configured","deployer_key_valid","deployer_key_source",
                "deployer_address","deployer_native_balance_wei","deployment_gas_price_wei",
                "deployment_gas_price_cap_wei","missing")}
            log("[morpho-setup] deployment preflight: "+json.dumps(safe_preflight,default=str))
            if not preflight.get("ok"):
                log("[morpho-setup] deployment remains blocked; no transaction was broadcast")
            else:
                log("[morpho-setup] guarded one-time Polygon executor deployment requested")
                deployed=deploy(STORE,"morpho","DEPLOY_POLYGON_MAINNET")
                address=deployed["address"]
                os.environ["KRATOS_MORPHO_EXECUTOR_ADDRESS"]=address
                STORE.set_setting("morpho_executor_address",address)
                log("[morpho-setup] verified executor deployed: "+address)
        assets=[x.strip() for x in os.getenv("MORPHO_ALLOWED_ASSETS","").split(",") if x.strip()]
        if address and assets:
            configured=configure_morpho_allowlist(STORE,assets,True)
            log("[morpho-setup] token allowlist sync: "+json.dumps(configured,default=str)[:1800])
        markets=[x.strip() for x in os.getenv("MORPHO_ALLOWED_MARKETS","").split(",") if x.strip()]
        if markets:
            configured=update_morpho_market_allowlist(STORE,markets,True)
            log("[morpho-setup] market allowlist sync: "+json.dumps(configured,default=str)[:1800])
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
    for kind,deploy_kind,flag in (("aave","AAVE","KRATOS_AAVE_AUTO_DEPLOY"),("morpho_arbitrage","MORPHO_ARB","KRATOS_MORPHO_ARB_AUTO_DEPLOY")):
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

def _aave_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Aave V3 adapter is Polygon-only", "broadcast": False}
    discovery = scan_aave_liquidations(STORE, run_id)
    if not discovery.get("ok"):
        return {"ok": False, "discovery": discovery, "execution": {"enabled": False, "broadcast": False}}
    execution = execute_aave_candidates(STORE, limit=int(os.getenv("AAVE_EXECUTION_BATCH_LIMIT", "2")))
    return {"ok": True, "discovery": discovery, "execution": execution,
            "readiness": aave_execution_readiness(STORE)}


def _morpho_deployment_layer(run_id, network=None):
    """Retry the guarded Morpho executor deployment when gas and wallet gates permit."""
    if (network or "polygon").lower() != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only deployment"}
    if os.getenv("KRATOS_MORPHO_AUTO_DEPLOY", "false").lower() not in ("1", "true", "yes"):
        return {"ok": True, "skipped": True, "reason": "automatic deployment flag is off"}
    address = os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS") or STORE.get_setting("morpho_executor_address")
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
    "morpho_liquidations": _interval("MORPHO_SCAN_INTERVAL_SECONDS", 120),
    "morpho_deployment": _interval("MORPHO_DEPLOY_RETRY_INTERVAL_SECONDS", 600),
    # Independent Polygon cross-DEX / triangular-cycle discovery. Read-only; no signer.
    "opportunities": _interval("OPPORTUNITY_SCAN_INTERVAL_SECONDS", 120),
    "aave_liquidations": _interval("AAVE_SCAN_INTERVAL_SECONDS", 300),
    # Public pool discovery refreshes evidence consumed by the faster cycle scanner.
    "market_discovery": _interval("MARKET_DISCOVERY_INTERVAL_SECONDS", 300),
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
    "last_profitability_at": None, "last_morpho_scan_at": None, "last_error": None,
}
LAYER_LOCKS = {name: threading.Lock() for name in SCHEDULE}

def _scheduled_run(layer, operation):
    layer_lock = LAYER_LOCKS[layer]
    owns_run_lock = layer not in ("rewards", "profitability", "wallet_diagnostic", "harvest", "morpho_liquidations", "morpho_deployment", "opportunities", "aave_liquidations", "market_discovery", "strategy_activation")
    if owns_run_lock and not RUN_LOCK.acquire(blocking=False):
        log(f"[scheduler:{layer}] deferred: another research cycle is active")
        return None
    if not layer_lock.acquire(blocking=False):
        if owns_run_lock:
            RUN_LOCK.release()
        log(f"[scheduler:{layer}] deferred: same layer is active")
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
        STORE.artifact(run_id, "scheduled_layer_summary", layer + "-summary.json",
                       json.dumps({"layer": layer, "result": result}, sort_keys=True, default=str))
        STORE.finish_run(run_id, status, result.get("error") if failed else None)
        with LOCK:
            finished_at=utc()
            STATE.update({"status": status + ":" + layer, "finished_at": finished_at,
                          "last_error": result.get("error") if failed else None})
            STATE.setdefault("layers", {})[layer] = {"status":status,"started_at":STATE["layers"].get(layer,{}).get("started_at"),
                "finished_at":finished_at,"run_id":run_id,"last_error":result.get("error") if failed else None,
                "summary":{k:result.get(k) for k in ("ok","status","markets_scanned","unhealthy_candidates","processed","broadcast") if isinstance(result,dict) and k in result}}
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
    if not HARVEST_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "permissionless harvest scan already active", "broadcast": False}
    try:
        return scan_polygon_beefy_harvests(STORE, run_id)
    finally:
        HARVEST_LOCK.release()

def _morpho_liquidation_layer(run_id, network=None):
    if network != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho liquidation worker", "broadcast": False}
    discovery = scan_morpho_liquidations(STORE, run_id)
    if not discovery.get("ok"):
        return {"ok": False, "discovery": discovery, "planner": {"ok": False},
                "execution": {"enabled": False, "broadcast": False},
                "profit_milestone": morpho_profit_milestone(STORE)}
    planner = plan_morpho_liquidations(
        STORE, run_id, limit=int(os.getenv("MORPHO_PLANNER_CANDIDATE_LIMIT", "5"))
    )
    execution = execute_morpho_candidates(STORE, limit=int(os.getenv("MORPHO_EXECUTION_BATCH_LIMIT", "50")))
    execution_ok = execution.get("ok") is not False
    if not os.getenv("KRATOS_MORPHO_EXECUTION_ENABLED", "false").lower() in ("1","true","yes","on"):
        execution_ok = True
    return {"ok": planner.get("ok") is not False and execution_ok,
            "discovery": discovery, "planner": planner, "execution": execution,
            "profit_milestone": morpho_profit_milestone(STORE)}

def _rpc_layer(run_id, network=None):
    rows = collect_rpc(STORE, run_id)
    return {"ok": bool(rows) and all(r.get("success") for r in rows), "endpoints_checked": len(rows),
            "successful": sum(1 for r in rows if r.get("success")),
            "failures": [r.get("chain_key") for r in rows if not r.get("success")]}

_LAST_DISCOVERY_FINGERPRINT = None

def _discovery_layer(run_id, network=None):
    global _LAST_DISCOVERY_FINGERPRINT
    storage_guard=_storage_guard()
    markets=collect_market_discovery(STORE,run_id,network)
    if not storage_guard["catalog_writes_allowed"]:
        reason=("archive storage hard limit reached; new full catalog snapshots deferred"
                if storage_guard.get("archive_storage", {}).get("enabled")
                and not storage_guard["archive_storage"].get("writes_allowed", False)
                else "database storage soft limit reached; full catalog snapshots deferred")
        return {"ok":markets.get("ok",False),"active_chain":network,
            "beefy":{"ok":True,"skipped":True,"reason":reason},
            "defillama":{"ok":True,"skipped":True,"reason":reason},
            "markets":markets,"catalogue_changed":None,"storage_guard":storage_guard,
            "next_interval_seconds":21600}
    beefy=collect_beefy_catalog(STORE,run_id)
    defi=collect_defillama_protocols(STORE,run_id)
    ok=beefy.get("ok",False) and defi.get("ok",False) and markets.get("ok",False)
    fingerprints={"beefy":beefy.get("content_hashes"),"defillama":defi.get("content_hash"),"markets":markets.get("endpoints")}
    changed=None
    if ok:
        fingerprint=json.dumps(fingerprints,sort_keys=True)
        changed=_LAST_DISCOVERY_FINGERPRINT is not None and fingerprint!=_LAST_DISCOVERY_FINGERPRINT
        _LAST_DISCOVERY_FINGERPRINT=fingerprint
    next_interval=21600 if changed is None or not changed else 3600
    return {"ok":ok,"active_chain":network,"beefy":beefy,"defillama":defi,
        "markets":markets,"catalogue_changed":changed,"storage_guard":storage_guard,
        "next_interval_seconds":next_interval}

def _market_discovery_layer(run_id, network=None):
    return collect_market_discovery(STORE,run_id,network)

def _base_market_layer(run_id, network=None):
    from advanced_research import collect_base_market_research
    return collect_base_market_research(STORE,run_id)

def _opportunity_layer(run_id, network=None):
    discovery = collect_opportunities(STORE,run_id,network)
    if not discovery.get("ok") or network != "polygon":
        return discovery
    execution = execute_arbitrage_candidates(STORE, limit=int(os.getenv("ARBITRAGE_EXECUTION_BATCH_LIMIT", "2")))
    return {"ok": True, "discovery": discovery, "execution": execution,
            "readiness": arbitrage_execution_readiness(STORE)}

def _market_quote_layer(run_id, network=None):
    return collect_market_quotes(STORE,run_id,network)

def _advanced_research_layer(run_id, network=None):
    return collect_advanced_research(STORE,run_id,include_base_markets=False)

def _economics_layer(run_id, network=None):
    # Process only fresh simulation evidence; a 15m scheduler tick must not duplicate old estimates.
    with STORE.connect() as conn:
        row = conn.execute("""SELECT s.fork_block, s.native_reward_delta_wei,
            (s.estimated_gas_cost_native::numeric * 1000000000000000000)::numeric(78,0)::text,
            s.simulated_gas_price_wei::text, s.gas_used, s.metrics->>'reward_token_address', s.metrics->>'reward_token_decimals', s.observed_at
            FROM simulation_results s
            WHERE s.suite='beefy' AND s.chain_key=%s AND s.outcome='passed' AND s.fork_block IS NOT NULL
              AND s.native_reward_delta_wei IS NOT NULL AND s.estimated_gas_cost_native IS NOT NULL
            ORDER BY s.observed_at DESC LIMIT 1""", (network,)).fetchone()
        latest_estimate = conn.execute("""SELECT observed_at FROM economic_estimates
            WHERE opportunity_key='beefy-harvest-caller-reward' AND chain_key=%s
            ORDER BY observed_at DESC LIMIT 1""", (network,)).fetchone()
    if not row:
        return {"ok": True, "skipped": True, "reason": "no successful Beefy fork evidence yet"}
    if latest_estimate and latest_estimate[0] >= row[7]:
        return {"ok": True, "skipped": True, "reason": "latest simulation already has an economic estimate"}
    return collect_beefy_economics(STORE, run_id, beefy_config(network).get("rpc_url"),
                                   row[0], str(row[1]), str(row[2]), row[3], row[4], network, row[5], int(row[6]) if row[6] is not None else None)

def _deep_verification_layer(run_id, network=None):
    rpc_rows = collect_rpc(STORE, run_id)
    gas_row = next((r for r in rpc_rows if r.get("chain_key") == network and r.get("gas_price_wei")), None)
    measured_gas = gas_row.get("gas_price_wei") if gas_row else None
    beefy_result = run_forge(run_id, "beefy", "test/BeefyHarvest.t.sol", "BEEFY_RPC_URL", "BEEFY_STRATEGY", measured_gas, network)
    results = [beefy_result]
    results.append(run_forge(run_id, "liquity", "test/LiquityLiquidate.t.sol", "MAINNET_RPC_URL") if network=="ethereum" else {"suite":"liquity","outcome":"skipped","reason":"Liquity V2 suite is Ethereum-specific","chain_key":"ethereum"})
    beefy_ok=beefy_result.get("outcome") in ("passed","passed_no_candidate")
    liquity=results[1]
    liquity_ok=liquity.get("outcome") in ("passed","passed_no_candidate","skipped")
    return {"ok": beefy_ok and liquity_ok, "active_chain":network, "suites": results}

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
                    if result.get("ok") is False:
                        scan["last_error"] = str(result.get("error") or result.get("status") or "scan_failed")[:300]
        threading.Thread(target=launch, daemon=True, name="continuous-" + name).start()


def continuous_block_stream():
    watcher = PolygonBlockWatcher(_continuous_block_received, log=log)
    with LOCK:
        STATE.setdefault("continuous_scan", {})["mode"] = "connecting"
    watcher.run()


def scheduler():
    # The low-latency rewards and harvest lanes are driven by Polygon newHeads.
    # This fallback scheduler retains only slower RPC health sampling.
    operations = {
        "rpc": _rpc_layer,
        "advanced_research": _advanced_research_layer,
        "morpho_liquidations": _morpho_liquidation_layer,
        "morpho_deployment": _morpho_deployment_layer,
        "opportunities": _opportunity_layer,
        "aave_liquidations": _aave_liquidation_layer,
        "market_discovery": _market_discovery_layer,
        "strategy_activation": _strategy_activation_layer,
    }
    # Refresh the pool universe first, stagger RPC-heavy scans, and run gated activation separately.
    offsets = {"market_discovery": 0, "morpho_liquidations": 30,
               "opportunities": 60, "aave_liquidations": 180, "strategy_activation": 300}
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
            cfg=beefy_config(network)
            self.respond(200,json.dumps({"ok":True,"active_chain":"polygon","chain_id":137,
                "supported_chains":{"polygon":137},"network_lock":"polygon_only",
                "rpc_configured":bool(os.getenv("POLYGON_RPC_URL")),
                "reward_source":"merkl","cross_chain_enabled":False,"cross_dex_enabled":True,
                "opportunity_scanner":"polygon_cycle_arbitrage","opportunity_interval_seconds":SCHEDULE["opportunities"],
                "opportunity_execution_enabled":False,"aave_liquidation_discovery_enabled":True,
                "aave_liquidation_execution_enabled":os.getenv("KRATOS_AAVE_EXECUTION_ENABLED","false").lower() in ("1","true","yes"),
                "arbitrage_execution_enabled":os.getenv("KRATOS_ARBITRAGE_EXECUTION_ENABLED","false").lower() in ("1","true","yes"),
                "aave_scan_interval_seconds":SCHEDULE["aave_liquidations"]}))

        elif self.path=="/arbitrage/execution-readiness":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                self.respond(200,json.dumps(arbitrage_execution_readiness(STORE),default=str))
            except Exception as exc:
                self.respond(503,json.dumps({"ok":False,"error":safe_error(exc)}))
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
                    "aave":readiness("aave"),"morpho":readiness("morpho"),"morpho_arbitrage":readiness("morpho_arbitrage")}},default=str))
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
                log("[contract-deploy] "+json.dumps({k:v for k,v in result.items() if k!="broadcast_output"},default=str))
                self.respond(200,json.dumps(result,default=str))
            except Exception as exc:
                log("[contract-deploy] blocked/failed: "+safe_error(exc))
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
