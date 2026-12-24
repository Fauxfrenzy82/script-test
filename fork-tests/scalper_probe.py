"""Fast Polygon scalping research and forward paper-compounding lane.

Read-only by construction: no private-key imports, signing, approvals, or transaction
broadcasts. Market discovery is periodic; on-chain opportunity checks are triggered by
Polygon newHeads with a bounded cadence. Only net-positive, token-screen-passing
opportunities enter the paper account. A unique opportunity can compound once.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from continuous_scanner import PolygonBlockWatcher
from market_discovery import collect_market_discovery
from opportunity_engine import collect_opportunities

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS scalper_probe_runs (
        run_id uuid PRIMARY KEY REFERENCES research_runs(run_id),
        started_at timestamptz NOT NULL,
        finished_at timestamptz,
        block_number bigint,
        trigger_mode text,
        discovery_duration_ms double precision,
        quote_duration_ms double precision,
        total_duration_ms double precision,
        pools_observed integer NOT NULL DEFAULT 0,
        pools_quoteable integer NOT NULL DEFAULT 0,
        cycles_tested integer NOT NULL DEFAULT 0,
        opportunities_seen integer NOT NULL DEFAULT 0,
        paper_trades_added integer NOT NULL DEFAULT 0,
        error text,
        evidence jsonb NOT NULL DEFAULT '{}'::jsonb
    )""",
    """CREATE TABLE IF NOT EXISTS scalper_paper_account (
        account_id smallint PRIMARY KEY CHECK (account_id = 1),
        currency text NOT NULL DEFAULT 'USD',
        initial_balance_usd numeric(30,12) NOT NULL,
        balance_usd numeric(30,12) NOT NULL,
        realised_net_profit_usd numeric(30,12) NOT NULL DEFAULT 0,
        trades_count bigint NOT NULL DEFAULT 0,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS scalper_paper_trades (
        trade_id bigserial PRIMARY KEY,
        opportunity_id text NOT NULL UNIQUE,
        run_id uuid NOT NULL REFERENCES research_runs(run_id),
        observed_at timestamptz NOT NULL DEFAULT now(),
        block_number bigint,
        token_address text,
        notional_usd numeric(30,12),
        gross_profit_usd numeric(30,12),
        gas_cost_usd numeric(30,12),
        uncertainty_buffer_usd numeric(30,12),
        net_profit_usd numeric(30,12),
        balance_after_usd numeric(30,12),
        status text NOT NULL,
        route jsonb NOT NULL DEFAULT '[]'::jsonb,
        evidence jsonb NOT NULL DEFAULT '{}'::jsonb
    )""",
    "CREATE INDEX IF NOT EXISTS scalper_probe_runs_started_idx ON scalper_probe_runs(started_at DESC)",
    "CREATE INDEX IF NOT EXISTS scalper_paper_trades_observed_idx ON scalper_paper_trades(observed_at DESC)",
)

def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def ensure_schema(store) -> None:
    initial = Decimal(os.getenv("KRATOS_SCALPER_PAPER_BANKROLL_USD", "1.00"))
    if initial <= 0:
        raise ValueError("KRATOS_SCALPER_PAPER_BANKROLL_USD must be positive")
    with store.connect() as conn, conn.cursor() as cur:
        for statement in SCHEMA:
            cur.execute(statement)
        cur.execute(
            """INSERT INTO scalper_paper_account
               (account_id, initial_balance_usd, balance_usd)
               VALUES (1, %s, %s) ON CONFLICT (account_id) DO NOTHING""",
            (initial, initial),
        )
        conn.commit()

def dynamic_notionals(balance: Decimal) -> list[Decimal]:
    """Probe from cents upward, scaling every size with the current paper equity."""
    if balance <= 0:
        return []
    fractions = (Decimal("0.01"), Decimal("0.10"), Decimal("0.50"), Decimal("1.00"))
    values = set()
    for fraction in fractions:
        value = (balance * fraction).quantize(Decimal("0.000001"))
        if value > 0:
            values.add(min(value, balance))
    return sorted(values)

def _account_balance(store) -> Decimal:
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT balance_usd FROM scalper_paper_account WHERE account_id=1")
        row = cur.fetchone()
    if not row:
        raise RuntimeError("paper account was not initialized")
    return Decimal(str(row[0]))

def _json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}

def _select_best_route_candidates(candidates):
    """Treat sizes as alternatives: only the best size per route/block can paper-fill."""
    best = {}
    for opportunity_id, raw_payload in candidates:
        payload = _json_value(raw_payload)
        route = payload.get("route") or []
        route_key = json.dumps(
            [str(payload.get("start_token") or "").lower(),
             [(str(hop.get("pool") or "").lower(), str(hop.get("token_out") or "").lower())
              for hop in route if isinstance(hop, dict)]],
            sort_keys=True,
        )
        try:
            net = Decimal(str(payload.get("net_profit_estimate_usd", "0")))
        except (InvalidOperation, TypeError):
            continue
        prior = best.get(route_key)
        if prior is None or net > prior[2]:
            best[route_key] = (opportunity_id, payload, net)
    return [(opportunity_id, payload) for opportunity_id, payload, _ in best.values()]

def _compound_positive_candidates(store, run_id: str, block_number: int | None) -> dict:
    """Record all positive leads; compound only independently screened paper fills."""
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT product_id, payload FROM protocol_observations
               WHERE run_id=%s AND source='cycle-arbitrage'
                 AND status='indicative_positive'
               ORDER BY (payload->>'net_profit_estimate_usd')::numeric DESC""",
            (run_id,),
        )
        candidates = _select_best_route_candidates(cur.fetchall())
        added = 0
        screened = 0
        for opportunity_id, raw_payload in candidates:
            payload = _json_value(raw_payload)
            try:
                net = Decimal(str(payload.get("net_profit_estimate_usd", "0")))
                gross = Decimal(str(payload.get("gross_profit_usd", "0")))
                gas = Decimal(str(payload.get("gas_cost_usd", "0")))
                buffer = Decimal(str(payload.get("uncertainty_buffer_usd", "0")))
                notional = Decimal(str(payload.get("notional_usd", "0")))
            except (InvalidOperation, TypeError):
                continue
            token_security = payload.get("token_security") or []
            token_pass = bool(payload.get("token_screen_pass")) and bool(token_security) and all(
                isinstance(item, dict) and item.get("status") == "screen_pass"
                for item in token_security
            )
            status = "paper_filled" if token_pass and net > 0 and notional > 0 else "blocked_token_screen"
            cur.execute(
                "SELECT balance_usd FROM scalper_paper_account WHERE account_id=1 FOR UPDATE"
            )
            account_row = cur.fetchone()
            balance = Decimal(str(account_row[0]))
            if notional > balance:
                status = "blocked_insufficient_paper_balance"
            if status == "paper_filled":
                cur.execute(
                    """INSERT INTO scalper_paper_trades
                       (opportunity_id,run_id,block_number,token_address,notional_usd,
                        gross_profit_usd,gas_cost_usd,uncertainty_buffer_usd,net_profit_usd,
                        status,route,evidence)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)
                       ON CONFLICT (opportunity_id) DO NOTHING RETURNING trade_id""",
                    (opportunity_id, run_id, block_number, payload.get("start_token"), notional,
                     gross, gas, buffer, net, status,
                     json.dumps(payload.get("route") or []),
                     json.dumps({"token_security": token_security, "quote_method": payload.get("quote_method"),
                                 "block_number": block_number, "paper_only": True})),
                )
                inserted = cur.fetchone()
                if inserted:
                    balance += net
                    cur.execute(
                        """UPDATE scalper_paper_account
                           SET balance_usd=%s, realised_net_profit_usd=realised_net_profit_usd+%s,
                               trades_count=trades_count+1, updated_at=now()
                           WHERE account_id=1""",
                        (balance, net),
                    )
                    added += 1
                    screened += 1
            else:
                # Keep one durable rejection record so the same bad lead is not reconsidered.
                cur.execute(
                    """INSERT INTO scalper_paper_trades
                       (opportunity_id,run_id,block_number,token_address,notional_usd,
                        gross_profit_usd,gas_cost_usd,uncertainty_buffer_usd,net_profit_usd,
                        status,route,evidence)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)
                       ON CONFLICT (opportunity_id) DO NOTHING""",
                    (opportunity_id, run_id, block_number, payload.get("start_token"), notional,
                     gross, gas, buffer, net, status, json.dumps(payload.get("route") or []),
                     json.dumps({"token_security": token_security, "paper_only": True})),
                )
        # Fill post-trade equity after all rows have been processed.
        cur.execute("SELECT balance_usd FROM scalper_paper_account WHERE account_id=1")
        final_balance = Decimal(str(cur.fetchone()[0]))
        cur.execute(
            """UPDATE scalper_paper_trades t SET balance_after_usd=a.balance_usd
               FROM scalper_paper_account a
               WHERE t.run_id=%s AND t.balance_after_usd IS NULL AND a.account_id=1
                 AND t.status='paper_filled'""",
            (run_id,),
        )
        conn.commit()
    return {"positive_candidates": len(candidates), "paper_trades_added": added,
            "token_screen_passed": screened, "paper_balance_usd": str(final_balance)}

def _run_cycle(store, log, state, lock, trigger_mode: str, block_number: int | None,
               do_discovery: bool) -> dict:
    run_id = str(uuid.uuid4())
    started = time.monotonic()
    started_at = utcnow()
    discovery_result = {"ok": True, "skipped": True, "reason": "discovery cache still fresh"}
    discovery_ms = 0.0
    quote_ms = 0.0
    error = None
    try:
        config = dict(os.environ)
        config.update({"ACTIVE_CHAIN": "polygon", "RESEARCH_LAYER": "polygon_scalper_probe",
                       "KRATOS_ACTIVITY_MODE": "scalper_probe"})
        store.start_run(run_id, config, os.getenv("RENDER_GIT_COMMIT"))
        # Apply the small/active-pool universe BEFORE discovery. Previously these
        # thresholds were set after discovery, so discovery silently used the
        # much stricter $500/$250/10 defaults and never collected the intended pools.
        os.environ["POOL_MAX_CONTRACT_VERIFICATIONS"] = os.getenv("KRATOS_SCALPER_MAX_VERIFICATIONS", "200")
        os.environ["KRATOS_SCALPER_DISABLE_GECKO_TERMINAL"] = os.getenv("KRATOS_SCALPER_DISABLE_GECKO_TERMINAL", "false")
        os.environ["OPPORTUNITY_MIN_POOL_TVL_USD"] = os.getenv("KRATOS_SCALPER_MIN_POOL_TVL_USD", "250")
        os.environ["OPPORTUNITY_MIN_POOL_VOLUME_24H_USD"] = os.getenv("KRATOS_SCALPER_MIN_POOL_VOLUME_USD", "100")
        os.environ["OPPORTUNITY_MIN_POOL_TRANSACTIONS_24H"] = os.getenv("KRATOS_SCALPER_MIN_POOL_TX_24H", "3")
        if do_discovery:
            mark = time.monotonic()
            discovery_result = collect_market_discovery(store, run_id, "polygon")
            discovery_ms = (time.monotonic() - mark) * 1000
        balance = _account_balance(store)
        notionals = dynamic_notionals(balance)
        if not notionals:
            raise RuntimeError("paper balance depleted; no further notional sizes are possible")
        os.environ["OPPORTUNITY_NOTIONALS_USD"] = ",".join(format(x, "f") for x in notionals)
        os.environ["OPPORTUNITY_MAX_POOLS"] = os.getenv("KRATOS_SCALPER_MAX_POOLS", "200")
        os.environ["OPPORTUNITY_MAX_CYCLES"] = os.getenv("KRATOS_SCALPER_MAX_CYCLES", "5000")
        os.environ["OPPORTUNITY_MAX_HOPS"] = os.getenv("KRATOS_SCALPER_MAX_HOPS", "2")
        os.environ["OPPORTUNITY_MAX_RESULTS"] = os.getenv("KRATOS_SCALPER_MAX_RESULTS", "200")
        os.environ["POOL_MAX_CONTRACT_VERIFICATIONS"] = os.getenv("KRATOS_SCALPER_MAX_VERIFICATIONS", "200")
        mark = time.monotonic()
        quote_result = collect_opportunities(store, run_id, "polygon")
        quote_ms = (time.monotonic() - mark) * 1000
        summary = quote_result if isinstance(quote_result, dict) else {}
        block = int(summary.get("block_number") or block_number or 0) or None
        compound = _compound_positive_candidates(store, run_id, block)
        status = "completed" if quote_result.get("ok") else "completed_with_errors"
        store.finish_run(run_id, status, quote_result.get("error") if not quote_result.get("ok") else None)
        total_ms = (time.monotonic() - started) * 1000
        run_evidence = {
            "discovery": discovery_result, "quotes": quote_result, "compounding": compound,
            "trigger_mode": trigger_mode, "block_number": block,
            "live_execution": False, "wallet_key_accessed": False,
        }
        with store.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO scalper_probe_runs
                   (run_id,started_at,finished_at,block_number,trigger_mode,
                    discovery_duration_ms,quote_duration_ms,total_duration_ms,
                    pools_observed,pools_quoteable,cycles_tested,opportunities_seen,
                    paper_trades_added,error,evidence)
                   VALUES (%s,%s,now(),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                (run_id, started_at, block, trigger_mode, discovery_ms, quote_ms, total_ms,
                 int(discovery_result.get("pools_observed") or 0),
                 int(summary.get("quoteable_pools") or 0), int(summary.get("cycles_tested") or 0),
                 int(summary.get("opportunities") or 0), int(compound.get("paper_trades_added") or 0),
                 quote_result.get("error"), json.dumps(run_evidence, default=str)),
            )
            conn.commit()
        snapshot = {
            "status": status, "run_id": run_id, "last_run_at": started_at.isoformat(),
            "last_finished_at": utcnow().isoformat(), "last_block": block,
            "trigger_mode": trigger_mode, "discovery_duration_ms": round(discovery_ms, 1),
            "quote_duration_ms": round(quote_ms, 1), "total_duration_ms": round(total_ms, 1),
            "pools_observed": int(discovery_result.get("pools_observed") or 0),
            "quoteable_pools": int(summary.get("quoteable_pools") or 0),
            "cycles_tested": int(summary.get("cycles_tested") or 0),
            "opportunities": int(summary.get("opportunities") or 0),
            "paper_trades_added": int(compound.get("paper_trades_added") or 0),
            "paper_balance_usd": compound.get("paper_balance_usd"),
            "live_execution": False,
        }
        with lock:
            state["scalper"] = snapshot
            state["activity_mode"] = "scalper_probe"
            state["status"] = status
            state["finished_at"] = utcnow().isoformat()
        log("[scalper] " + json.dumps(snapshot, default=str))
        return snapshot
    except Exception as exc:
        error = type(exc).__name__ + ": " + str(exc)[:500]
        try:
            store.finish_run(run_id, "failed", error)
        except Exception:
            pass
        with lock:
            state["scalper"] = {"status": "failed", "last_error": error,
                                "trigger_mode": trigger_mode, "last_block": block_number,
                                "live_execution": False}
            state["status"] = "scalper_error"
            state["last_error"] = error
        log("[scalper] ERROR " + error)
        return {"ok": False, "error": error}

def get_scalper_status(store) -> dict:
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT initial_balance_usd,balance_usd,realised_net_profit_usd,trades_count,updated_at
               FROM scalper_paper_account WHERE account_id=1"""
        )
        account = cur.fetchone()
        cur.execute(
            """SELECT started_at,finished_at,block_number,trigger_mode,discovery_duration_ms,
                      quote_duration_ms,total_duration_ms,pools_observed,pools_quoteable,
                      cycles_tested,opportunities_seen,paper_trades_added,error
               FROM scalper_probe_runs ORDER BY started_at DESC LIMIT 1"""
        )
        latest = cur.fetchone()
        cur.execute(
            """SELECT COUNT(*) FILTER (WHERE status='paper_filled') AS paper_filled,
                      COUNT(*) FILTER (WHERE status<>'paper_filled') AS blocked
               FROM scalper_paper_trades"""
        )
        counts = cur.fetchone()
    return {
        "ok": True, "mode": "scalper_probe", "chain": "polygon", "chain_id": 137,
        "live_execution": False, "wallet_key_accessed": False,
        "paper_account": ({
            "currency": "USD", "initial_balance_usd": str(account[0]),
            "balance_usd": str(account[1]), "realised_net_profit_usd": str(account[2]),
            "trades_count": int(account[3]), "updated_at": account[4].isoformat()
        } if account else None),
        "paper_trade_counts": ({"filled": int(counts[0]), "blocked": int(counts[1])} if counts else None),
        "latest_run": ({
            "started_at": latest[0].isoformat(), "finished_at": latest[1].isoformat() if latest[1] else None,
            "block_number": latest[2], "trigger_mode": latest[3],
            "discovery_duration_ms": latest[4], "quote_duration_ms": latest[5],
            "total_duration_ms": latest[6], "pools_observed": latest[7],
            "quoteable_pools": latest[8], "cycles_tested": latest[9],
            "opportunities_seen": latest[10], "paper_trades_added": latest[11], "error": latest[12]
        } if latest else None)
    }

def get_recent_paper_trades(store, limit: int = 30) -> list[dict]:
    limit = max(1, min(100, int(limit)))
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT opportunity_id,observed_at,block_number,notional_usd,gross_profit_usd,
                      gas_cost_usd,net_profit_usd,balance_after_usd,status,route
               FROM scalper_paper_trades ORDER BY observed_at DESC LIMIT %s""",
            (limit,),
        )
        rows = cur.fetchall()
    return [{
        "opportunity_id": row[0], "observed_at": row[1].isoformat(), "block_number": row[2],
        "notional_usd": str(row[3]), "gross_profit_usd": str(row[4]),
        "gas_cost_usd": str(row[5]), "net_profit_usd": str(row[6]),
        "balance_after_usd": str(row[7]) if row[7] is not None else None,
        "status": row[8], "route": row[9]
    } for row in rows]

def run_scalper_probe(store, log, state, lock) -> None:
    """Start block watcher and run bounded quote cycles; never starts legacy schedulers."""
    ensure_schema(store)
    trigger = threading.Event()
    watcher = PolygonBlockWatcher(
        lambda number, block_hash, mode: (
            state.update({"scalper_last_block": number, "scalper_last_block_at": utcnow().isoformat(),
                          "scalper_trigger_mode": mode}),
            trigger.set()
        ),
        log=log,
    )
    watcher_thread = threading.Thread(target=watcher.run, daemon=True, name="scalper-polygon-newheads")
    watcher_thread.start()
    scan_interval = max(5, int(os.getenv("KRATOS_SCALPER_SCAN_INTERVAL_SECONDS", "8")))
    discovery_interval = max(60, int(os.getenv("KRATOS_SCALPER_DISCOVERY_INTERVAL_SECONDS", "180")))
    last_scan = 0.0
    last_discovery = 0.0
    with lock:
        state["activity_mode"] = "scalper_probe"
        state["scalper"] = {"status": "starting", "chain": "polygon", "chain_id": 137,
                            "scan_interval_seconds": scan_interval,
                            "discovery_interval_seconds": discovery_interval,
                            "live_execution": False, "wallet_key_accessed": False}
    log("[scalper] read-only Polygon scalping probe started; all legacy research lanes are disabled")
    while True:
        trigger.wait(timeout=1.0)
        triggered = trigger.is_set()
        if triggered:
            trigger.clear()
        now = time.monotonic()
        if last_scan and now - last_scan < scan_interval:
            continue
        last_scan = now
        block_number = state.get("scalper_last_block")
        trigger_mode = state.get("scalper_trigger_mode") or ("timer_fallback" if not triggered else "new_heads")
        do_discovery = not last_discovery or now - last_discovery >= discovery_interval
        result = _run_cycle(store, log, state, lock, trigger_mode, block_number, do_discovery)
        if do_discovery and result.get("ok") is not False:
            last_discovery = time.monotonic()
