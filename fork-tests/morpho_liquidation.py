"""Polygon Morpho Blue liquidation discovery and fail-closed execution gate.

Discovery uses Morpho's public Read API for borrower enumeration, then verifies
health against the Polygon Morpho contract at the current chain state. The API is
never treated as authority to liquidate. Live execution remains disabled unless
an independently verified executor, quote adapter, and all risk gates are present.
"""
from __future__ import annotations
from security_utils import redact_secrets

import json
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import requests
from web3 import Web3
from polygon_rpc import connect_polygon_web3
from morpho_event_indexer import sync_morpho_market_events, set_known_borrower_active
from morpho_oracle_intelligence import inspect_oracle, classify_trigger

MORPHO_API = os.getenv("MORPHO_READ_API_URL", "https://api.morpho.org").rstrip("/")
MORPHO_POLYGON = Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67")
CHAIN_ID = 137
FORENSIC_TARGET_MARKET_IDS = {
    "0x7a940c048ca396d1bbd5ca4dc6fbc6bee49f18460d76f37c52a6f4bde0feabc8",
    "0x7675bf76c38e14b5e333ccf2c91e8404e01661a7650737915c3b708f8b1a4e65",
    "0xbb8f9841d542f365fac6ac4d026c3257450aaebe63ce113798fb6d5a75686b8b",
    "0xd9d3170e57717c0983662cee4e41d0e7244c49ef7a3422892a3b9c1d19523fad",
}
# Markets elevated by the full liquidation-history investigation: large live
# debt positions, repeated liquidations, or substantial historical repayments.
# These are priorities inside the existing scanner, not a separate subsystem.
PRIORITY_LIQUIDATION_MARKET_IDS = {
    "0x1cfe584af3db05c7f39d60e458a87a8b2f6b5d8c6125631984ec489f1d13553b",
    "0x2476bb905e3d94acd7b402b3d70d411eeb6ace82afd3007da69a0d5904dfc998",
    "0x267f344f5af0d85e95f253a2f250985a9fb9fca34a3342299e20c83b6906fc80",
    "0x3b7045de5509f97c332a1c031a5c05066f5b78f93a06faf5a53d90318583dd8d",
    "0xbd14369b90006ddd78241663dfd0c9c1b3b174451d700f21951b895fb8b7714d",
    "0x143f51acfd1b92013cd3c934281f28dec24658e680595de223c6f6835f3de6f1",
    "0xa932e0d8a9bf52d45b8feac2584c7738c12cf63ba6dff0e8f199e289fb5ca9bb",
    "0x92743451be220e9413a49ed2869cf28618d59d0cb9dd6a65f4f0e02809ced4c6",
}
MULTICALL3 = Web3.to_checksum_address("0xca11bde05977b3631167028862be2a173976ca11")
MULTICALL_ABI = [{"type":"function","name":"aggregate3","stateMutability":"payable","inputs":[
 {"name":"calls","type":"tuple[]","components":[{"name":"target","type":"address"},
  {"name":"allowFailure","type":"bool"},{"name":"callData","type":"bytes"}]}],
 "outputs":[{"name":"returnData","type":"tuple[]","components":[
  {"name":"success","type":"bool"},{"name":"returnData","type":"bytes"}]}]}]
MORPHO_ABI = [
    {"type":"function","name":"market","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"}],
     "outputs":[{"name":"totalSupplyAssets","type":"uint128"},{"name":"totalSupplyShares","type":"uint128"},
       {"name":"totalBorrowAssets","type":"uint128"},{"name":"totalBorrowShares","type":"uint128"},
       {"name":"lastUpdate","type":"uint128"},{"name":"fee","type":"uint128"}]},
    {"type":"function","name":"idToMarketParams","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"}],
     "outputs":[{"name":"loanToken","type":"address"},{"name":"collateralToken","type":"address"},
       {"name":"oracle","type":"address"},{"name":"irm","type":"address"},{"name":"lltv","type":"uint256"}]},
    {"type":"function","name":"position","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"},{"name":"user","type":"address"}],
     "outputs":[{"name":"supplyShares","type":"uint256"},{"name":"borrowShares","type":"uint128"},{"name":"collateral","type":"uint128"}]},
]

ORACLE_ABI = [{"type":"function","name":"price","stateMutability":"view","inputs":[],"outputs":[{"name":"","type":"uint256"}]}]
ERC20_META_ABI = [
 {"type":"function","name":"symbol","stateMutability":"view","inputs":[],"outputs":[{"name":"","type":"string"}]},
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"name":"","type":"uint8"}]}]
IRM_ABI = [{"type":"function","name":"borrowRateView","stateMutability":"view","inputs":[
    {"name":"marketParams","type":"tuple","components":[
      {"name":"loanToken","type":"address"},{"name":"collateralToken","type":"address"},
      {"name":"oracle","type":"address"},{"name":"irm","type":"address"},{"name":"lltv","type":"uint256"}]},
    {"name":"market","type":"tuple","components":[
      {"name":"totalSupplyAssets","type":"uint128"},{"name":"totalSupplyShares","type":"uint128"},
      {"name":"totalBorrowAssets","type":"uint128"},{"name":"totalBorrowShares","type":"uint128"},
      {"name":"lastUpdate","type":"uint128"},{"name":"fee","type":"uint128"}]}],
    "outputs":[{"name":"","type":"uint256"}]}]

def _market_health_context(w3, morpho, market_id: bytes, params: tuple, block: int) -> dict:
    market = morpho.functions.market(market_id).call(block_identifier=block)
    timestamp = int(w3.eth.get_block(block)["timestamp"])
    elapsed = max(0, timestamp - int(market[4]))
    rate = 0
    if params[3].lower() != "0x0000000000000000000000000000000000000000" and elapsed:
        irm = w3.eth.contract(address=Web3.to_checksum_address(params[3]), abi=IRM_ABI)
        rate = int(irm.functions.borrowRateView(params, market).call(block_identifier=block))
    first = rate * elapsed
    compounded = first + first * first // (2 * 10**18) + first * first * first // (6 * 10**36)
    total_borrow_assets = int(market[2])
    accrued = total_borrow_assets + total_borrow_assets * compounded // 10**18
    oracle = w3.eth.contract(address=Web3.to_checksum_address(params[2]), abi=ORACLE_ABI)
    price = int(oracle.functions.price().call(block_identifier=block))
    if price <= 0:
        raise RuntimeError("Morpho market oracle returned a zero price")
    return {"market": market, "elapsed": elapsed, "rate": rate,
            "accrued_borrow_assets": accrued, "oracle_price": price, "block": block}

def _token_metadata(w3, address: str, block: int) -> dict:
    checksum = Web3.to_checksum_address(address)
    token = w3.eth.contract(address=checksum, abi=ERC20_META_ABI)
    symbol = None
    try:
        symbol = token.functions.symbol().call(block_identifier=block)
    except Exception:
        # Some older ERC-20s expose symbol() as bytes32 rather than string.
        try:
            legacy = w3.eth.contract(address=checksum, abi=[{
                "type":"function","name":"symbol","stateMutability":"view",
                "inputs":[],"outputs":[{"name":"","type":"bytes32"}]
            }])
            raw = legacy.functions.symbol().call(block_identifier=block)
            symbol = raw.rstrip(b"\x00").decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            symbol = None
    if isinstance(symbol, bytes):
        symbol = symbol.rstrip(b"\x00").decode("utf-8", errors="replace")
    symbol = str(symbol).strip() if symbol is not None else None
    try:
        decimals = int(token.functions.decimals().call(block_identifier=block))
    except Exception:
        decimals = None
    return {"address":checksum,"symbol":symbol or None,"decimals":decimals}

def _validate_token_metadata(meta: dict, require_decimals: bool = True) -> dict:
    """Validate loan-token units; allow collateral decimals to be unknown.

    Morpho and Uniswap operate on raw token amounts. Collateral decimals are
    useful for display, but are not required to calculate seized raw units or
    request a swap quote. Never invent a decimals value when the token does not
    expose the standard ERC-20 method.
    """
    try:
        decimals = int(meta.get("decimals"))
    except (TypeError, ValueError):
        if require_decimals:
            raise RuntimeError("loan token decimals missing")
        decimals = None
    if decimals is not None and not 0 <= decimals <= 36:
        raise RuntimeError("token decimals outside supported 0..36 range")
    symbol_present = bool(str(meta.get("symbol") or "").strip())
    status = ("verified" if symbol_present else "symbol_unknown") if decimals is not None else "decimals_unknown"
    return {
        "decimals": decimals,
        "symbol_present": symbol_present,
        "metadata_status": status,
    }


def _health_from_context(context: dict, params: tuple, position: tuple) -> tuple[bool, dict]:
    borrow_shares, collateral = int(position[1]), int(position[2])
    if borrow_shares == 0:
        return True, {"borrowed_assets": "0", "max_borrow_assets": "0", "reason": "no debt"}
    market = context["market"]
    total_borrow_shares = int(market[3])
    if total_borrow_shares <= 0:
        raise RuntimeError("Morpho market has borrow shares missing for a non-zero borrower")
    borrowed_assets = (borrow_shares * int(context["accrued_borrow_assets"]) +
                       total_borrow_shares - 1) // total_borrow_shares
    collateral_value = collateral * int(context["oracle_price"]) // 10**36
    max_borrow_assets = collateral_value * int(params[4]) // 10**18
    return max_borrow_assets >= borrowed_assets, {
        "borrowed_assets": str(borrowed_assets), "max_borrow_assets": str(max_borrow_assets),
        "oracle_price_1e36": str(context["oracle_price"]),
        "accrued_borrow_assets": str(context["accrued_borrow_assets"]),
        "market_last_update": int(market[4]), "elapsed_seconds": context["elapsed"],
        "borrow_rate_per_second_wad": str(context["rate"]), "lltv_wad": str(params[4]),
        "verified_block": context["block"]}

def _multicall_positions(w3, morpho, market_id: bytes, addresses: list[str], block: int) -> list[tuple | None]:
    multicall = w3.eth.contract(address=MULTICALL3, abi=MULTICALL_ABI)
    calls = []
    for address in addresses:
        calldata = morpho.functions.position(market_id, Web3.to_checksum_address(address))._encode_transaction_data()
        calls.append((MORPHO_POLYGON, True, bytes.fromhex(calldata[2:])))
    results = []
    for start in range(0, len(calls), 200):
        page = multicall.functions.aggregate3(calls[start:start+200]).call(block_identifier=block)
        for success, data in page:
            if not success:
                results.append(None)
            else:
                results.append(tuple(w3.codec.decode(["uint256", "uint128", "uint128"], data)))
    return results

DDL = """
CREATE TABLE IF NOT EXISTS morpho_liquidation_candidates (
 candidate_id bigserial PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
 chain_id integer NOT NULL, market_id text NOT NULL, borrower_address text NOT NULL,
 borrow_shares numeric(78,0) NOT NULL, collateral_assets numeric(78,0) NOT NULL,
 api_indexed_block bigint, verified_block bigint NOT NULL, is_healthy boolean NOT NULL,
 status text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(market_id, borrower_address)
);
CREATE INDEX IF NOT EXISTS morpho_candidates_status_idx
 ON morpho_liquidation_candidates(status, observed_at DESC);
CREATE TABLE IF NOT EXISTS morpho_oracle_intelligence (
 chain_id integer NOT NULL, market_id text NOT NULL, oracle_address text NOT NULL,
 family text NOT NULL, confidence text NOT NULL, inspection jsonb NOT NULL,
 observed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(chain_id,market_id)
);
CREATE TABLE IF NOT EXISTS morpho_health_observations (
 chain_id integer NOT NULL, market_id text NOT NULL, borrower_address text NOT NULL,
 oracle_price numeric(78,0) NOT NULL, borrowed_assets numeric(78,0) NOT NULL,
 trigger_cause text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 observed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(chain_id,market_id,borrower_address)
);
CREATE TABLE IF NOT EXISTS morpho_scan_cursors (
 cursor_key text PRIMARY KEY, cursor_value text, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS morpho_market_inventory (
 market_id text PRIMARY KEY,
 chain_id integer NOT NULL DEFAULT 137,
 loan_token text,
 collateral_token text,
 oracle_address text,
 irm_address text,
 lltv_wad numeric(78,0),
 lltv_tier text,
 listed boolean,
 api_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
 first_seen_at timestamptz NOT NULL DEFAULT now(),
 last_seen_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS morpho_market_inventory_tier_idx
 ON morpho_market_inventory(chain_id,lltv_tier,last_seen_at DESC);
CREATE TABLE IF NOT EXISTS morpho_market_allowlist (
 market_id text PRIMARY KEY, approved_at timestamptz NOT NULL DEFAULT now(),
 approved_by text NOT NULL DEFAULT 'operator', enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS morpho_liquidation_attempts (
 attempt_id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
 market_id text NOT NULL, borrower_address text NOT NULL, status text NOT NULL,
 tx_hash text UNIQUE, block_number bigint, gas_used numeric(78,0),
 gas_cost_wei numeric(78,0), gross_profit_token numeric(78,0),
 net_profit_usd numeric, evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS contract_address text;
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS repay_shares numeric(78,0);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS repay_assets numeric(78,0);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS flash_loan_amount numeric(78,0);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS assets_repaid numeric(78,0);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS collateral_seized numeric(78,0);
ALTER TABLE morpho_liquidation_attempts ADD COLUMN IF NOT EXISTS swap_output numeric(78,0);
"""

def _truth(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in ("1", "true", "yes", "on")

def _api_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = requests.get(MORPHO_API + path, params=params, timeout=(5, 20),
                            headers={"User-Agent":"KRATOS/1.0 Morpho liquidation research"})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Morpho API returned a non-object response")
    return data

def _markets(limit: int, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
    # Use the documented chain-wide cursor feed. Do not filter by LLTV or listed
    # status here: classify every returned market locally so lower-LLTV and
    # unlisted markets are included in the research universe.
    params = {"chain_id": CHAIN_ID, "limit": min(1000, max(1, limit))}
    if cursor:
        params["cursor"] = cursor
    payload = _api_get("/v0/blue/markets", params)
    page = payload.get("data") or []
    return [x for x in page if isinstance(x, dict)], payload.get("cursor")

def _borrowers(market_id: str, limit: int, cursor: str | None = None) -> tuple[list[dict[str, Any]], int | None, str | None]:
    params = {"limit": min(1000, max(1, limit))}
    if cursor:
        params["cursor"] = cursor
    selector = f"{CHAIN_ID}:{market_id}"
    payload = _api_get(f"/v0/blue/markets/{quote(selector, safe=':')}/borrow-positions", params)
    indexed = int(payload["last_indexed_block"]) if payload.get("last_indexed_block") is not None else None
    page = payload.get("data") or []
    return [x for x in page if isinstance(x, dict)], indexed, payload.get("cursor")

def _market_identifier(row: dict[str, Any]) -> str:
    return str(row.get("market_id") or row.get("uniqueKey") or row.get("id") or "").lower()


def _select_event_markets(
    markets: list[dict[str, Any]], event_index: int, limit: int,
    priority_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Always advance history for priority markets, rotating the remaining slots."""
    priority_ids = {str(value).lower() for value in (priority_ids or set())}
    priority_rows: list[dict[str, Any]] = []
    rotating_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in markets:
        raw = _market_identifier(row)
        import re
        match = re.search(r"0x[0-9a-fA-F]{64}", raw)
        key = match.group(0).lower() if match else raw
        if not key or key in seen:
            continue
        seen.add(key)
        (priority_rows if key in priority_ids else rotating_rows).append(row)

    take_limit = max(0, int(limit))
    selected = priority_rows[:take_limit]
    remaining = max(0, take_limit - len(selected))
    if not rotating_rows or remaining == 0:
        return selected, (int(event_index) % len(rotating_rows) if rotating_rows else 0)

    start = int(event_index) % len(rotating_rows)
    take = min(remaining, len(rotating_rows))
    selected.extend(rotating_rows[(start + offset) % len(rotating_rows)] for offset in range(take))
    return selected, (start + take) % len(rotating_rows)

def _market_params(raw: tuple) -> tuple:
    return (raw[0], raw[1], raw[2], raw[3], int(raw[4]))

def _ensure_schema(store) -> None:
    with store.connect() as conn:
        conn.execute(DDL)

def ensure_morpho_schema(store) -> None:
    _ensure_schema(store)

def _get_cursor(store, key: str) -> str | None:
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT cursor_value FROM morpho_scan_cursors WHERE cursor_key=%s", (key,))
        row=cur.fetchone()
        return row[0] if row else None

def _set_cursor(store, key: str, value: str | None) -> None:
    with store.connect() as conn:
        conn.execute("""INSERT INTO morpho_scan_cursors(cursor_key,cursor_value,updated_at)
          VALUES(%s,%s,now()) ON CONFLICT(cursor_key) DO UPDATE SET
          cursor_value=EXCLUDED.cursor_value,updated_at=now()""", (key,value))

def _market_inventory_count(store) -> int:
    try:
        with store.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM morpho_market_inventory WHERE chain_id=137")
            return int(cur.fetchone()[0])
    except Exception:
        return 0


def scan_morpho_liquidations(store, run_id: str) -> dict[str, Any]:
    """Discover indexed borrowers and verify each position's current health on Polygon."""
    if os.getenv("ACTIVE_CHAIN", "polygon").lower() != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho liquidation worker"}
    _ensure_schema(store)
    w3, rpc_source = connect_polygon_web3(timeout=15, require_code=(MORPHO_POLYGON, MULTICALL3))
    morpho = w3.eth.contract(address=MORPHO_POLYGON, abi=MORPHO_ABI)
    market_limit = max(1, min(1000, int(os.getenv("MORPHO_SCAN_MARKET_LIMIT", "300"))))
    borrower_limit = max(1, min(1000, int(os.getenv("MORPHO_SCAN_BORROWERS_PER_MARKET", "1000"))))
    tier_specs = [
        ("very_low",0,500_000_000_000_000_000),
        ("low",500_000_000_000_000_000,650_000_000_000_000_000),
        ("medium_low",650_000_000_000_000_000,700_000_000_000_000_000),
        ("medium",700_000_000_000_000_000,850_000_000_000_000_000),
        ("high",850_000_000_000_000_000,900_000_000_000_000_000),
        ("very_high",900_000_000_000_000_000,1_000_000_000_000_000_001),
    ]
    markets_cursor = _get_cursor(store, "markets:all")
    market_rows, next_market_cursor = _markets(market_limit, markets_cursor)
    markets_by_id = {}
    for row in market_rows:
        market_key = _market_identifier(row)
        if not market_key:
            continue
        try:
            lltv = int(row.get("lltv_wad") or 0)
        except (TypeError, ValueError):
            lltv = 0
        tier_name = next((name for name,lower,upper in tier_specs if lower <= lltv < upper), "unknown")
        row["_kratos_lltv_tier"] = tier_name
        markets_by_id[market_key] = row
    # Keep high-value markets at the front of every scan, even when the
    # chain-wide Morpho API cursor is on a different page.
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT market_id,loan_token,collateral_token,oracle_address,irm_address,
                   lltv_wad,lltv_tier,listed
            FROM morpho_market_inventory
            WHERE chain_id=137 AND lower(market_id)=ANY(%s)
        """, (list(PRIORITY_LIQUIDATION_MARKET_IDS),))
        for row in cur.fetchall():
            market_id = str(row[0]).lower()
            markets_by_id.setdefault(market_id, {
                "market_id": market_id, "loan_token": row[1],
                "collateral_token": row[2], "oracle_address": row[3],
                "irm_address": row[4], "lltv_wad": int(row[5] or 0),
                "_kratos_lltv_tier": row[6], "listed": row[7],
                "_kratos_priority_source": "stored_market_inventory",
            })
    import re
    def _canonical_market_key(row):
        raw_key = str(_market_identifier(row) or "").lower()
        match = re.search(r"0x[0-9a-f]{64}", raw_key)
        return match.group(0) if match else raw_key

    all_market_rows = list(markets_by_id.values())
    priority_markets = [
        row for row in all_market_rows
        if _canonical_market_key(row) in PRIORITY_LIQUIDATION_MARKET_IDS
    ]
    ordered_markets = []
    seen_market_keys = set()
    for row in priority_markets + all_market_rows:
        canonical_key = _canonical_market_key(row)
        if canonical_key in seen_market_keys:
            continue
        seen_market_keys.add(canonical_key)
        ordered_markets.append(row)
    markets = ordered_markets
    with store.connect() as conn:
        for row in markets:
            import re
            raw_id = _market_identifier(row)
            match = re.search(r"0x[0-9a-fA-F]{64}", raw_id)
            market_id = match.group(0).lower() if match else ""
            if not market_id:
                continue
            try:
                lltv_wad = int(row.get("lltv_wad") or 0)
            except (TypeError, ValueError):
                lltv_wad = None
            conn.execute("""INSERT INTO morpho_market_inventory
              (market_id,chain_id,loan_token,collateral_token,oracle_address,irm_address,
               lltv_wad,lltv_tier,listed,api_payload,last_seen_at)
              VALUES(%s,137,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,now())
              ON CONFLICT(market_id) DO UPDATE SET
               loan_token=EXCLUDED.loan_token,collateral_token=EXCLUDED.collateral_token,
               oracle_address=EXCLUDED.oracle_address,irm_address=EXCLUDED.irm_address,
               lltv_wad=EXCLUDED.lltv_wad,lltv_tier=EXCLUDED.lltv_tier,
               listed=EXCLUDED.listed,api_payload=EXCLUDED.api_payload,last_seen_at=now()""",
              (market_id,row.get("loan_token"),row.get("collateral_token"),
               row.get("oracle_address"),row.get("irm_address"),lltv_wad,
               row.get("_kratos_lltv_tier"),row.get("listed"),
               json.dumps(row,sort_keys=True,default=str)))
    block = w3.eth.block_number
    seen = verified = unhealthy = errors = market_skips = markets_processed = 0
    event_errors = 0
    event_indexers = []
    event_market_limit = max(1,min(100,int(os.getenv("MORPHO_EVENT_MARKET_LIMIT","30"))))
    event_market_index = int(_get_cursor(store,"event_market_index") or 0)
    selected_event_markets, next_event_market_index = _select_event_markets(
        markets, event_market_index, event_market_limit,
        PRIORITY_LIQUIDATION_MARKET_IDS,
    )
    if markets:
        _set_cursor(store,"event_market_index",str(next_event_market_index))
    event_market_ids = {_market_identifier(x) for x in selected_event_markets}
    for market in markets:
        raw_market_id = str(market.get("market_id") or market.get("id") or market.get("uniqueKey") or "")
        # API variants may expose a chain-qualified selector; persist only the bytes32 id.
        import re
        match = re.search(r"0x[0-9a-fA-F]{64}", raw_market_id)
        market_id = match.group(0).lower() if match else ""
        if not market_id:
            continue
        try:
            borrower_cursor = _get_cursor(store, "borrowers:" + market_id)
            borrowers, indexed_block, next_borrower_cursor = _borrowers(market_id, borrower_limit, borrower_cursor)
            event_sync = None
            if market_id.lower() in event_market_ids:
                try:
                    event_sync = sync_morpho_market_events(
                        store, market_id, limit=max(100,min(1000,int(os.getenv("MORPHO_EVENT_PAGE_SIZE","500"))))
                    )
                    event_indexers.append(event_sync)
                    event_tip = event_sync.get("indexed_tip_block")
                    if event_tip is not None:
                        indexed_block = max(indexed_block or 0,int(event_tip))
                except Exception as event_exc:
                    event_errors += 1
                    store.artifact(run_id,"morpho_event_index_error",f"{market_id}-events.json",
                                   json.dumps({"market_id":market_id,"error":type(event_exc).__name__,
                                               "message":redact_secrets(event_exc)[:300]}))
            market_bytes = bytes.fromhex(market_id[2:])
            params = _market_params(morpho.functions.idToMarketParams(market_bytes).call(block_identifier=block))
            health_context = _market_health_context(w3, morpho, market_bytes, params, block)
            oracle_intel = inspect_oracle(w3, params[2], block)
            # Never infer OPEN or low competition without a verified chain-specific registry.
            oracle_intel["chain_id"] = CHAIN_ID
            with store.connect() as conn:
                conn.execute("""INSERT INTO morpho_oracle_intelligence
                  (chain_id,market_id,oracle_address,family,confidence,inspection,observed_at)
                  VALUES (%s,%s,%s,%s,%s,%s::jsonb,now())
                  ON CONFLICT (chain_id,market_id) DO UPDATE SET
                  oracle_address=EXCLUDED.oracle_address,family=EXCLUDED.family,
                  confidence=EXCLUDED.confidence,inspection=EXCLUDED.inspection,observed_at=now()""",
                  (CHAIN_ID,market_id,params[2],oracle_intel["family"],oracle_intel["confidence"],
                   json.dumps(oracle_intel)))
            market_state = health_context["market"]
            if int(market_state[2]) <= 0 or int(market_state[3]) <= 0:
                market_skips += 1
                continue
            markets_processed += 1
            loan_meta = _token_metadata(w3, params[0], block)
            collateral_meta = _token_metadata(w3, params[1], block)
            # Loan decimals are mandatory for debt normalisation and USD pricing.
            # Collateral decimals are display metadata only: liquidation seizure and
            # Uniswap exact-input quotes both consume raw on-chain units.
            loan_meta.update(_validate_token_metadata(loan_meta, require_decimals=True))
            collateral_meta.update(_validate_token_metadata(collateral_meta, require_decimals=False))
            for meta in (loan_meta, collateral_meta):
                if not w3.eth.get_code(Web3.to_checksum_address(meta["address"]), block_identifier=block):
                    raise RuntimeError("token has no Polygon bytecode")
            merged = {}
            for row in borrowers:
                if isinstance(row,dict) and row.get("borrower_address"):
                    merged[str(row["borrower_address"]).lower()] = row
            # Recheck the exact four stored target borrowers on every pass, even
            # if Morpho's paginated borrower cursor has moved beyond their page.
            if market_id in FORENSIC_TARGET_MARKET_IDS:
                with store.connect() as conn, conn.cursor() as cur:
                    cur.execute("""
                        SELECT borrower_address FROM morpho_liquidation_candidates
                        WHERE chain_id=137 AND market_id=%s
                          AND candidate_id IN (280,277,415,439)
                    """, (market_id,))
                    for (borrower_address,) in cur.fetchall():
                        merged.setdefault(str(borrower_address).lower(), {
                            "borrower_address": borrower_address,
                            "borrow_shares": None, "collateral_assets": None,
                            "source": "kratos_forensic_target_recheck",
                        })
            if event_sync:
                for event_address in event_sync.get("borrowers_to_recheck",[]):
                    merged.setdefault(str(event_address).lower(),{
                        "borrower_address":event_address,"borrow_shares":None,"collateral_assets":None,
                        "source":"morpho_market_transactions"
                    })
            valid_borrowers = []
            addresses = []
            page_errors = 0
            for row in merged.values():
                try:
                    address = Web3.to_checksum_address(row["borrower_address"])
                    valid_borrowers.append(row)
                    addresses.append(address)
                except Exception as row_exc:
                    page_errors += 1
                    errors += 1
                    store.artifact(run_id, "morpho_borrower_error", f"{market_id}-invalid-borrower.json",
                                   json.dumps({"market_id":market_id,"error":type(row_exc).__name__}))
            positions = _multicall_positions(w3, morpho, market_bytes, addresses, block)
            for borrower, address, pos in zip(valid_borrowers, addresses, positions):
                try:
                    if pos is None:
                        page_errors += 1
                        errors += 1
                        continue
                    api_shares = int(borrower.get("borrow_shares") or 0)
                    api_collateral = int(borrower.get("collateral_assets") or 0)
                    shares = int(pos[1])
                    collateral = int(pos[2])
                    if shares <= 0:
                        with store.connect() as conn:
                            conn.execute("""UPDATE morpho_liquidation_candidates SET borrow_shares=0,
                              collateral_assets=%s,api_indexed_block=%s,verified_block=%s,is_healthy=true,
                              status='no_debt',observed_at=now()
                              WHERE market_id=%s AND borrower_address=%s""",
                              (str(collateral),indexed_block,block,market_id,address))
                        set_known_borrower_active(store,market_id,address,False)
                        continue
                    set_known_borrower_active(store,market_id,address,True)
                    seen += 1
                    healthy, health_evidence = _health_from_context(health_context, params, pos)
                    verified += 1
                    status = "healthy" if healthy else "unhealthy_candidate"
                    unhealthy += int(not healthy)
                    current_health = {"oracle_price":int(health_evidence["oracle_price_1e36"]),
                                      "borrowed_assets":int(health_evidence["borrowed_assets"])}
                    with store.connect() as conn, conn.cursor() as cur:
                        cur.execute("""SELECT oracle_price,borrowed_assets FROM morpho_health_observations
                          WHERE chain_id=%s AND market_id=%s AND borrower_address=%s""",
                          (CHAIN_ID,market_id,address))
                        prior = cur.fetchone()
                        previous_health = ({"oracle_price":int(prior[0]),"borrowed_assets":int(prior[1])}
                                           if prior else None)
                        trigger = classify_trigger(previous_health,current_health)
                        cur.execute("""INSERT INTO morpho_health_observations
                          (chain_id,market_id,borrower_address,oracle_price,borrowed_assets,trigger_cause,evidence,observed_at)
                          VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,now())
                          ON CONFLICT (chain_id,market_id,borrower_address) DO UPDATE SET
                          oracle_price=EXCLUDED.oracle_price,borrowed_assets=EXCLUDED.borrowed_assets,
                          trigger_cause=EXCLUDED.trigger_cause,evidence=EXCLUDED.evidence,observed_at=now()""",
                          (CHAIN_ID,market_id,address,str(current_health["oracle_price"]),
                           str(current_health["borrowed_assets"]),trigger["cause"],json.dumps(trigger)))
                    evidence = {"oracle_intelligence":oracle_intel,"liquidation_trigger":trigger,
                        "api_borrow_shares": str(api_shares), "api_collateral_assets": str(api_collateral),
                        "onchain_borrow_shares": str(shares), "onchain_collateral_assets": str(collateral),
                        "api_position_matches_onchain": api_shares == shares and api_collateral == collateral,
                        "api_indexed_block": indexed_block,
                        "api_index_lag_blocks": max(0, block - indexed_block) if indexed_block is not None else None,
                        "verified_block": block, "health": health_evidence,
                        "market_params": {"loan_token":params[0],"collateral_token":params[1],
                            "oracle":params[2],"irm":params[3],"lltv_wad":str(params[4])},
                        "loan_token":loan_meta,"collateral_token":collateral_meta,"market_lltv_tier":market.get("_kratos_lltv_tier"),
                        "source": "Morpho public Read API + Polygon Multicall3/on-chain market, IRM, oracle and ERC20 reads"}
                    with store.connect() as conn:
                        conn.execute("""INSERT INTO morpho_liquidation_candidates
                          (chain_id,market_id,borrower_address,borrow_shares,collateral_assets,
                           api_indexed_block,verified_block,is_healthy,status,evidence)
                          VALUES (137,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                          ON CONFLICT (market_id,borrower_address) DO UPDATE SET
                           borrow_shares=EXCLUDED.borrow_shares, collateral_assets=EXCLUDED.collateral_assets,
                           api_indexed_block=EXCLUDED.api_indexed_block,verified_block=EXCLUDED.verified_block,
                           is_healthy=EXCLUDED.is_healthy,status=EXCLUDED.status,
                           evidence=EXCLUDED.evidence,observed_at=now()""",
                          (market_id,address,str(shares),str(collateral),indexed_block,block,healthy,status,json.dumps(evidence)))
                except Exception as row_exc:
                    page_errors += 1
                    errors += 1
                    store.artifact(run_id, "morpho_borrower_error", f"{market_id}-{address}.json",
                                   json.dumps({"market_id":market_id,"borrower":address,
                                               "error":type(row_exc).__name__,"message":str(row_exc)[:300]}))
            # Advance an opaque cursor only after the entire page has been processed.
            if page_errors == 0:
                _set_cursor(store, "borrowers:" + market_id, next_borrower_cursor)
        except Exception as exc:
            message = redact_secrets(exc)
            lowered = message.lower()
            is_market_skip = (type(exc).__name__ == "BadFunctionCallOutput" or
                "price too old" in lowered or "stale price" in lowered or
                "oracle returned a zero price" in lowered or "execution reverted" in lowered)
            artifact_type = "morpho_market_skip" if is_market_skip else "morpho_scan_error"
            if is_market_skip:
                market_skips += 1
            else:
                errors += 1
            # Market-specific stale/invalid oracle states are skips, not worker failures.
            store.artifact(run_id, artifact_type, f"{market_id}.json",
                           json.dumps({"market_id":market_id,"error":type(exc).__name__,"message":message[:500]}))
    if markets_processed + market_skips > 0:
        # Advance one cursor over the complete chain-wide market universe.
        _set_cursor(store, "markets:all", next_market_cursor)
    return {"ok": markets_processed > 0 or not markets, "chain_id":137, "block_number":block,
        "rpc_source": "configured" if rpc_source == (os.getenv("POLYGON_RPC_URL") or "").strip() else "public_fallback",
        "markets_scanned":len(markets), "markets_processed":markets_processed,
        "market_tiers":{name:sum(1 for m in markets if m.get("_kratos_lltv_tier")==name) for name,_,_ in tier_specs},
        "market_tier_unknown":sum(1 for m in markets if m.get("_kratos_lltv_tier")=="unknown"),
        "market_page_limit":market_limit,"market_page_cursor_present":bool(next_market_cursor),
        "market_scan_cycle_complete":next_market_cursor is None,
        "market_scope":"all Polygon Morpho Blue markets returned by chain_id=137 cursor feed; listed and unlisted; full LLTV range",
        "market_inventory_total":_market_inventory_count(store),
        "borrower_page_size":borrower_limit,
        "borrowers_seen":seen, "positions_verified_onchain":verified, "unhealthy_candidates":unhealthy,
        "market_errors":errors, "market_skips":market_skips, "event_index_errors":event_errors,
        "event_markets_indexed":len(event_indexers),
        "event_transactions_seen":sum(int(x.get("recent_events",0))+int(x.get("backfill_events",0)) for x in event_indexers),
        "event_borrowers_rechecked":sum(len(x.get("borrowers_to_recheck",[])) for x in event_indexers),
        "event_indexer":event_indexers,
        "execution_enabled":_truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
        "broadcast":False, "note":"Discovery is read-only. The separate guarded executor rechecks health, sizes, quotes, simulates and enforces gas/profit gates before any broadcast."}

