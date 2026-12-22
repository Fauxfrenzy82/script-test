"""Persistent Morpho Blue market-event indexer using the public Read API."""
from __future__ import annotations
import hashlib
import json
import os
from typing import Any
from urllib.parse import quote
import requests

MORPHO_API=os.getenv("MORPHO_READ_API_URL","https://api.morpho.org").rstrip("/")
CHAIN_ID=137
DONE="__MORPHO_BACKFILL_DONE__"
DDL="""
CREATE TABLE IF NOT EXISTS morpho_market_events (
 event_fingerprint text PRIMARY KEY, market_id text NOT NULL, tx_hash text,
 event_type text NOT NULL, event_created_at text, indexed_block bigint,
 borrower_address text, event_data jsonb NOT NULL DEFAULT '{}'::jsonb,
 observed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS morpho_market_events_market_idx
 ON morpho_market_events(market_id,observed_at DESC);
CREATE TABLE IF NOT EXISTS morpho_known_borrowers (
 market_id text NOT NULL, borrower_address text NOT NULL,
 last_event_type text, last_event_at text, last_tx_hash text,
 last_indexed_block bigint, active boolean NOT NULL DEFAULT true,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(market_id,borrower_address)
);
CREATE INDEX IF NOT EXISTS morpho_known_borrowers_recent_idx
 ON morpho_known_borrowers(market_id,updated_at DESC);
"""

def _api_get(market_id: str, limit: int, cursor: str | None = None) -> dict[str, Any]:
    """Read all indexed market event types; let the API apply its complete default."""
    selector=quote(f"{CHAIN_ID}:{market_id}",safe=":")
    params=[("limit",min(1000,max(1,int(limit))))]
    if cursor:
        # Query parameters are represented as ordered pairs; never mutate the
        # list with a string key. The cursor is opaque and passed through verbatim.
        params.append(("cursor",cursor))
    response=requests.get(MORPHO_API+f"/v0/blue/markets/{selector}/transactions",
        params=params,timeout=(5,20),
        headers={"User-Agent":"KRATOS/1.0 Morpho public event indexer"})
    response.raise_for_status()
    payload=response.json()
    if not isinstance(payload,dict):
        raise ValueError("Morpho transactions endpoint returned a non-object response")
    return payload

def _borrower_from_event(data: dict[str,Any]) -> str | None:
    for key in ("position_owner_address","borrower_address","borrower",
                "on_behalf_of","onBehalfOf","on_behalf_of_address"):
        value=data.get(key)
        if isinstance(value,str) and value.startswith("0x") and len(value)==42:
            return value.lower()
    return None

def _store_events(store, market_id: str, rows: list[dict[str,Any]], indexed_block: int | None) -> list[str]:
    borrowers=set()
    with store.connect() as conn:
        for row in rows:
            if not isinstance(row,dict):
                continue
            event_type=str(row.get("event_type") or "unknown").lower()
            data=row.get("data") if isinstance(row.get("data"),dict) else {}
            borrower=_borrower_from_event(data)
            if borrower:
                borrowers.add(borrower)
            fingerprint=hashlib.sha256(json.dumps(row,sort_keys=True,separators=(",",":"),default=str).encode()).hexdigest()
            tx_hash=row.get("tx_hash")
            created_at=str(row.get("created_at")) if row.get("created_at") is not None else None
            conn.execute("""INSERT INTO morpho_market_events
              (event_fingerprint,market_id,tx_hash,event_type,event_created_at,indexed_block,
               borrower_address,event_data)
              VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
              ON CONFLICT(event_fingerprint) DO NOTHING""",
              (fingerprint,market_id,str(tx_hash) if tx_hash else None,event_type,created_at,
               indexed_block,borrower,json.dumps(data,sort_keys=True,default=str)))
            if borrower:
                conn.execute("""INSERT INTO morpho_known_borrowers
                  (market_id,borrower_address,last_event_type,last_event_at,last_tx_hash,last_indexed_block,active)
                  VALUES(%s,%s,%s,%s,%s,%s,true)
                  ON CONFLICT(market_id,borrower_address) DO UPDATE SET
                   last_event_type=EXCLUDED.last_event_type,last_event_at=EXCLUDED.last_event_at,
                   last_tx_hash=EXCLUDED.last_tx_hash,last_indexed_block=EXCLUDED.last_indexed_block,
                   active=true,updated_at=now()""",
                  (market_id,borrower,event_type,created_at,str(tx_hash) if tx_hash else None,indexed_block))
    return sorted(borrowers)

def sync_morpho_market_events(store, market_id: str, limit: int = 500) -> dict[str,Any]:
    """Refresh the newest event page and advance one persistent historical page."""
    with store.connect() as conn:
        conn.execute(DDL)
    recent=_api_get(market_id,limit,None)
    recent_rows=recent.get("data") or []
    recent_tip=int(recent["last_indexed_block"]) if recent.get("last_indexed_block") is not None else None
    recent_cursor=recent.get("cursor")
    cursor_key="transactions_backfill:"+market_id
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT cursor_value FROM morpho_scan_cursors WHERE cursor_key=%s",(cursor_key,))
        row=cur.fetchone()
    backfill_cursor=row[0] if row else None
    backfill_rows=[]
    backfill_tip=None
    next_backfill=backfill_cursor
    if backfill_cursor != DONE:
        if backfill_cursor is None:
            next_backfill=recent_cursor or DONE
        elif backfill_cursor:
            backfill=_api_get(market_id,limit,backfill_cursor)
            backfill_rows=backfill.get("data") or []
            backfill_tip=int(backfill["last_indexed_block"]) if backfill.get("last_indexed_block") is not None else None
            next_backfill=backfill.get("cursor") or DONE
    recent_borrowers=_store_events(store,market_id,recent_rows,recent_tip)
    backfill_borrowers=_store_events(store,market_id,backfill_rows,backfill_tip) if backfill_rows else []
    if backfill_cursor != DONE:
        with store.connect() as conn:
            conn.execute("""INSERT INTO morpho_scan_cursors(cursor_key,cursor_value,updated_at)
              VALUES(%s,%s,now()) ON CONFLICT(cursor_key) DO UPDATE SET
              cursor_value=EXCLUDED.cursor_value,updated_at=now()""",(cursor_key,next_backfill))
    all_borrowers=sorted(set(recent_borrowers)|set(backfill_borrowers))
    with store.connect() as conn, conn.cursor() as cur:
        recheck_limit = max(1, min(250, int(os.getenv("MORPHO_EVENT_BORROWER_RECHECK_LIMIT", "100"))))
        cur.execute("""SELECT borrower_address FROM morpho_known_borrowers
          WHERE market_id=%s AND active=true ORDER BY updated_at DESC LIMIT %s""",(market_id,recheck_limit))
        known=[row[0] for row in cur.fetchall()]
    return {"market_id":market_id,"indexed_tip_block":recent_tip,
            "recent_events":len(recent_rows),"backfill_events":len(backfill_rows),
            "backfill_done":next_backfill==DONE,"borrowers_from_events":len(all_borrowers),
            "borrowers_to_recheck":sorted(set(all_borrowers)|set(known))}

def set_known_borrower_active(store, market_id: str, borrower: str, active: bool) -> None:
    with store.connect() as conn:
        conn.execute("""UPDATE morpho_known_borrowers SET active=%s,updated_at=now()
          WHERE market_id=%s AND lower(borrower_address)=lower(%s)""",(bool(active),market_id,borrower))
