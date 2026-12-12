#!/usr/bin/env python3
"""Research orchestrator: immutable Neon evidence + read-only RPC/catalog scans + local fork simulations."""
from __future__ import annotations
import json, os, re, subprocess, threading, time, uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from research_store import ResearchStore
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

ROOT=Path(__file__).resolve().parent
LOG_DIR=ROOT/"logs"; LOG_DIR.mkdir(exist_ok=True)
OUTPUT_LOG=LOG_DIR/"research-runner.log"
STATE={"status":"starting","started_at":None,"finished_at":None,"last_run_id":None,
       "last_error":None,"db":"unknown","active_chain":os.getenv("ACTIVE_CHAIN","polygon").lower(),"next_interval_seconds":int(os.getenv("RUN_INTERVAL_SECONDS","21600"))}
LOCK=threading.Lock()
RUN_LOCK=threading.Lock()
REWARD_LOCK=threading.Lock()
NETWORK_SWITCH_LOCK=threading.Lock()
STORE=None

def _collect_rewards(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "reward scan already active"}
    try:
        rewards = collect_reward_intelligence(STORE, run_id)
        simulations = collect_opportunity_simulations(STORE, run_id)
        return {"ok": rewards.get("ok", False) and simulations.get("ok", False),
                "reward_intelligence": rewards, "opportunity_simulations": simulations}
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
    msg=str(exc)
    for key in ("DATABASE_URL","MAINNET_RPC_URL","BEEFY_RPC_URL","BEEFY_RPC_URL_POLYGON","BEEFY_RPC_URL_ETHEREUM","ARBITRUM_RPC_URL","BASE_RPC_URL","OPTIMISM_RPC_URL","POLYGON_RPC_URL"):
        value=os.getenv(key)
        if value: msg=msg.replace(value,"[REDACTED]")
    return (type(exc).__name__+": "+msg)[:1500]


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
    network=STATE.get("active_chain","polygon")
    if not RUN_LOCK.acquire(blocking=False):
        return {"started":False,"reason":"cycle already running"}
    run_id=str(uuid.uuid4())
    with LOCK:
        STATE.update({"status":"running","started_at":utc(),"last_run_id":run_id,"last_error":None})
    errors=[]; warnings=[]; results=[]
    try:
        STORE.migrate()
        run_config=dict(os.environ); run_config["ACTIVE_CHAIN"]=network; run_config["RESEARCH_LAYER"]="full_cycle"
        STORE.start_run(run_id,run_config,os.getenv("RENDER_GIT_COMMIT"))
        log(f"[run:{run_id}] started active_chain={network}")
        advanced=collect_advanced_research(STORE,run_id)
        log(f"[run:{run_id}] Advanced research={json.dumps(advanced,sort_keys=True,default=str)[:5000]}")
        if not advanced.get("ok"): warnings.append("advanced_research:one or more sources unavailable or awaiting configuration")
        gas_intelligence=collect_gas_intelligence(STORE,run_id)
        log(f"[run:{run_id}] Gas intelligence={json.dumps(gas_intelligence,sort_keys=True,default=str)[:3500]}")
        if not gas_intelligence.get("ok"): warnings.append("gas_intelligence:one or more EVM RPCs or native prices unavailable")
        capital_universe=collect_capital_universe(STORE,run_id)
        log(f"[run:{run_id}] Capital universe={json.dumps(capital_universe,sort_keys=True,default=str)[:3500]}")
        if not capital_universe.get("ok"): warnings.append("capital_universe:protocol directory unavailable")
        capital_allocation=collect_capital_allocation(STORE,run_id)
        log(f"[run:{run_id}] Capital allocation={json.dumps(capital_allocation,sort_keys=True,default=str)[:2500]}")
        if not capital_allocation.get("ok"): warnings.append("capital_allocation:economic evidence query unavailable")
        rpc_rows=collect_rpc(STORE,run_id)
        log(f"[run:{run_id}] rpc endpoints checked={len(rpc_rows)} successful={sum(1 for r in rpc_rows if r.get('success'))}")
        for r in rpc_rows:
            if not r.get("success"): errors.append(f"rpc:{r.get('chain_key')}:{r.get('error_message','failed')}")
        storage_guard=_storage_guard()
        if not storage_guard["catalog_writes_allowed"]:
            reason="database storage soft limit reached; full catalog snapshots deferred"
            beefy={"ok":True,"skipped":True,"reason":reason}
            defi={"ok":True,"skipped":True,"reason":reason}
            warnings.append("catalogs_skipped_storage_guard")
            log(f"[run:{run_id}] storage guard={json.dumps(storage_guard)}; skipping full Beefy/DefiLlama catalogs")
        else:
            beefy=collect_beefy_catalog(STORE,run_id)
            log(f"[run:{run_id}] Beefy catalog={json.dumps(beefy,sort_keys=True)}")
            if not beefy.get("ok"): errors.append("beefy_catalog:"+beefy.get("error","failed"))
            defi=collect_defillama_protocols(STORE,run_id)
            log(f"[run:{run_id}] DefiLlama catalog={json.dumps(defi,sort_keys=True)}")
            if not defi.get("ok"): errors.append("defillama_catalog:"+defi.get("error","failed"))
        markets=collect_market_discovery(STORE,run_id,network)
        log(f"[run:{run_id}] Market discovery={json.dumps(markets,sort_keys=True)}")
        if not markets.get("ok"): warnings.append("market_discovery:"+str(markets.get("errors") or markets.get("reason") or "unavailable"))
        opportunities=collect_opportunities(STORE,run_id,network)
        log(f"[run:{run_id}] Opportunity engine={json.dumps(opportunities,sort_keys=True)}")
        if not opportunities.get("ok"): warnings.append("opportunities:"+str(opportunities.get("error") or opportunities.get("reason") or "unavailable"))
        market_quotes=collect_market_quotes(STORE,run_id,network)
        log(f"[run:{run_id}] Market quotes={json.dumps(market_quotes,sort_keys=True)}")
        if not market_quotes.get("ok"): warnings.append("market_quotes:"+str(market_quotes.get("reason") or "unavailable"))
        gas_row=next((r for r in rpc_rows if r.get("chain_key")==network and r.get("gas_price_wei")),None)
        measured_gas=gas_row.get("gas_price_wei") if gas_row else None
        beefy_result=run_forge(run_id,"beefy","test/BeefyHarvest.t.sol","BEEFY_RPC_URL","BEEFY_STRATEGY",measured_gas,network)
        results.append(beefy_result)
        if beefy_result.get("outcome")=="passed":
            economics=collect_beefy_economics(STORE,run_id,beefy_config(network).get("rpc_url"),
                beefy_result.get("fork_block"),beefy_result.get("native_reward_delta_wei"),
                beefy_result.get("estimated_gas_cost_wei"),beefy_result.get("simulated_gas_price_wei"),
                beefy_result.get("gas_used"),network,beefy_result.get("reward_token_address"),beefy_result.get("reward_token_decimals"))
            log(f"[run:{run_id}] Beefy economics={json.dumps(economics,sort_keys=True)}")
            if not economics.get("ok"): warnings.append("beefy_economics:"+economics.get("error","unavailable"))
        results.append(run_forge(run_id,"liquity","test/LiquityLiquidate.t.sol","MAINNET_RPC_URL") if network=="ethereum" else {"suite":"liquity","outcome":"skipped","reason":"Liquity V2 suite is Ethereum-specific","chain_key":"ethereum"})
        rewards=_collect_rewards(run_id,network)
        log(f"[run:{run_id}] Reward intelligence={json.dumps(rewards,sort_keys=True,default=str)[:5000]}")
        if not rewards.get("ok"): warnings.append("reward_intelligence:one or more reward sources unavailable or persistence failed")
        failed=[r for r in results if r["outcome"] in ("failed","error")]
        skipped=[r for r in results if r["outcome"]=="skipped"]
        status="completed_with_errors" if errors or failed else ("completed_partial" if skipped else "completed")
        summary={"run_id":run_id,"status":status,"rpc":len(rpc_rows),"catalog":beefy,"defillama":defi,"market_discovery":markets,"opportunities":opportunities,"market_quotes":market_quotes,"advanced_research":advanced,"reward_intelligence":rewards,"gas_intelligence":gas_intelligence,"capital_universe":capital_universe,"capital_allocation":capital_allocation,"suites":results,"errors":errors,"warnings":warnings}
        STORE.artifact(run_id,"run_summary","run-summary.json",json.dumps(summary,sort_keys=True,default=str))
        STORE.finish_run(run_id,status,"; ".join(errors+[r.get("error","") for r in failed if r.get("error")]))
        with LOCK: STATE.update({"status":status,"finished_at":utc(),"db":"connected","last_error":None if not errors else "; ".join(errors)[:1200]})
        log(f"[run:{run_id}] finished {json.dumps(summary,sort_keys=True,default=str)}")
        return summary
    except Exception as exc:
        err=safe_error(exc)
        log(f"[run:{run_id}] FATAL {err}")
        try:
            if STORE: STORE.artifact(run_id,"orchestrator_error","orchestrator-error.txt",err)
            STORE.finish_run(run_id,"failed",err)
        except Exception: pass
        with LOCK: STATE.update({"status":"failed","finished_at":utc(),"last_error":err})
        return {"run_id":run_id,"status":"failed","error":err}
    finally:
        RUN_LOCK.release()

def _interval(name, default):
    try: return max(30, int(os.getenv(name, str(default))))
    except (TypeError, ValueError): return default

SCHEDULE = {
    "rpc": _interval("RPC_INTERVAL_SECONDS", 120),
    "discovery": _interval("DISCOVERY_INTERVAL_SECONDS", 21600),
    "market_discovery": _interval("MARKET_DISCOVERY_INTERVAL_SECONDS", 1800),
    "base_market": _interval("BASE_MARKET_DISCOVERY_INTERVAL_SECONDS", 3600),
    "economics": _interval("ECONOMICS_INTERVAL_SECONDS", 900),
    "deep_verification": _interval("DEEP_VERIFICATION_INTERVAL_SECONDS", 1200),
    "market_quotes": _interval("MARKET_QUOTE_INTERVAL_SECONDS", 21600),
    "opportunities": _interval("OPPORTUNITY_SCAN_INTERVAL_SECONDS", 120),
    "advanced_research": _interval("ADVANCED_RESEARCH_INTERVAL_SECONDS", 900),
    "rewards": _interval("REWARD_INTELLIGENCE_INTERVAL_SECONDS", 120),
    "reward_execution": _interval("REWARD_EXECUTION_INTERVAL_SECONDS", 300),
    "wallet_diagnostic": _interval("WALLET_DIAGNOSTIC_INTERVAL_SECONDS", 600),
    "gas_intelligence": _interval("GAS_INTELLIGENCE_INTERVAL_SECONDS", 900),
    "capital_universe": _interval("CAPITAL_UNIVERSE_INTERVAL_SECONDS", 21600),
    "capital_allocation": _interval("CAPITAL_ALLOCATION_INTERVAL_SECONDS", 1800),
}
STATE["schedule"] = dict(SCHEDULE)
STATE["next_interval_seconds"] = min(SCHEDULE.values())
LAYER_LOCKS = {name: threading.Lock() for name in SCHEDULE}

def _scheduled_run(layer, operation):
    layer_lock = LAYER_LOCKS[layer]
    owns_run_lock = layer not in ("rewards", "reward_execution", "wallet_diagnostic")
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
            STATE.update({"status": status + ":" + layer, "finished_at": utc(),
                          "last_error": result.get("error") if failed else None})
        log(f"[scheduler:{layer}] finished duration={time.monotonic()-started:.2f}s result={json.dumps(result,default=str)[:1800]}")
        return result if not failed else None
    except Exception as exc:
        err = safe_error(exc)
        try:
            STORE.artifact(run_id, "scheduled_layer_error", layer + "-error.txt", err)
            STORE.finish_run(run_id, "failed", err)
        except Exception: pass
        with LOCK:
            STATE.update({"status": "failed:" + layer, "finished_at": utc(), "last_error": err})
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

def _reward_execution_layer(run_id, network=None):
    if not REWARD_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True, "reason": "reward scan or execution already active", "broadcast": False}
    try:
        if network != "polygon":
            return {"ok": True, "skipped": True, "reason": "execution is Polygon-only", "broadcast": False}
        return run_polygon_merkl_claim(store=STORE, run_id=run_id)
    finally:
        REWARD_LOCK.release()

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
    return collect_opportunities(STORE,run_id,network)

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

def scheduler():
    # Separate clocks and worker threads: a long fork test must not stall 2-minute RPC sampling.
    operations = {
        "rpc": _rpc_layer,
        "discovery": _discovery_layer,
        "market_discovery": _market_discovery_layer,
        "base_market": _base_market_layer,
        "economics": _economics_layer,
        "deep_verification": _deep_verification_layer,
        "market_quotes": _market_quote_layer,
        "opportunities": _opportunity_layer,
        "advanced_research": _advanced_research_layer,
        "rewards": _collect_rewards,
        "reward_execution": _reward_execution_layer,
        "wallet_diagnostic": _wallet_diagnostic_layer,
        "gas_intelligence": lambda run_id, network=None: collect_gas_intelligence(STORE, run_id),
        "capital_universe": lambda run_id, network=None: collect_capital_universe(STORE, run_id),
        "capital_allocation": lambda run_id, network=None: collect_capital_allocation(STORE, run_id),
    }
    due = {name: time.monotonic() + (0 if name == "wallet_diagnostic" else SCHEDULE[name]) for name in operations}

    def execute_and_reschedule(name, operation):
        result = _scheduled_run(name, operation)
        interval = result.get("next_interval_seconds", SCHEDULE[name]) if isinstance(result, dict) else SCHEDULE[name]
        due[name] = time.monotonic() + max(30, int(interval))

    while True:
        now = time.monotonic()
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
                payload={"ok":db=="connected","service":"script-test-research","status":STATE["status"],"db":STATE["db"]}
            self.respond(200 if payload["ok"] else 503,json.dumps(payload))
        elif self.path=="/status":
            with LOCK: self.respond(200,json.dumps(STATE,default=str))
        elif self.path=="/network":
            network=STATE.get("active_chain","polygon")
            cfg=beefy_config(network)
            self.respond(200,json.dumps({"ok":True,"active_chain":network,"supported_chains":{k:v["id"] for k,v in __import__("chain_registry").EVM_CHAINS.items()},
                "chain_id":cfg["chain_id"],"rpc_configured":bool(cfg.get("rpc_url")),
                "strategy_configured":bool(cfg.get("strategy")) or network=="polygon",
                "fork_target_mode":"explicit_strategy" if cfg.get("strategy") else "automatic_active_vault_discovery" if network=="polygon" else "explicit_ethereum_strategy_required",
                "vault_id_configured":bool(os.getenv("BEEFY_VAULT_ID_POLYGON")),
                "strategy_required_for_fork_test":True}))
        elif self.path=="/logs":
            content=OUTPUT_LOG.read_text(errors="replace")[-100000:] if OUTPUT_LOG.exists() else "No logs yet."
            self.respond(200,content,"text/plain; charset=utf-8")
        else: self.respond(404,json.dumps({"error":"not_found"}))
    def do_POST(self):
        if self.path=="/network":
            token=os.getenv("CONTROL_TOKEN")
            if not token or self.headers.get("Authorization")!="Bearer "+token:
                self.respond(401,json.dumps({"error":"unauthorized"})); return
            try:
                length=int(self.headers.get("Content-Length","0"))
                body=json.loads(self.rfile.read(length).decode("utf-8"))
                network=str(body.get("chain","")).lower()
                if network not in ("polygon","ethereum"):
                    self.respond(400,json.dumps({"error":"unsupported_chain","supported":["polygon","ethereum"]})); return
                with NETWORK_SWITCH_LOCK:
                    STORE.set_setting("active_chain",network)
                    with LOCK:
                        STATE["active_chain"]=network
                        STATE["network_changed_at"]=utc()
                log(f"[network] active chain switched to {network}; in-flight runs retain their captured network")
                self.respond(200,json.dumps({"ok":True,"active_chain":network,"chain_id":137 if network=="polygon" else 1}))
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
        persisted_chain=STORE.get_setting("active_chain")
        selected_chain=persisted_chain or os.getenv("ACTIVE_CHAIN","polygon").lower()
        if selected_chain not in ("polygon","ethereum"): selected_chain="polygon"
        with LOCK:
            STATE["db"]="connected"
            STATE["active_chain"]=selected_chain
            STATE["status"]="ready"
    except Exception as exc:
        with LOCK: STATE.update({"db":"error","last_error":safe_error(exc),"status":"startup_error"})
        log("[startup] database unavailable: "+safe_error(exc))

    if STATE.get("db")=="connected":
        # Run one complete evidence cycle immediately after boot; stagger independent clocks.
        threading.Thread(target=research_cycle,daemon=True,name="startup-research-cycle").start()
        threading.Thread(target=scheduler,daemon=True,name="research-scheduler").start()
    server.serve_forever()
