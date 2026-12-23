"""Curated Polygon lending-protocol catalog and read-only metadata synchronizer.

This is a discovery inventory, not a claim that every catalogued protocol has a
working borrower scanner or liquidation executor. Unknown deployments remain
unmapped until chain addresses, ABI and liquidation semantics are independently
verified. The catalog intentionally retains deprecated protocols for forensic
coverage but never schedules them for live scanning.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import requests

CHAIN = "Polygon"
CHAIN_ID = 137
DEFILLAMA_PROTOCOLS_URL = "https://api.llama.fi/protocols"

# Snapshot of the 50 protocols listed in DeFiLlama's Polygon/Lending category
# on 2026-12-23. Some entries have negligible TVL or are deprecated; retaining
# them prevents false claims of active liquidity and supports historical audits.
POLYGON_LENDING_PROTOCOLS = [
    "Aave", "RNT Lend", "Compound V3", "Fluid Lending", "Morpho Blue",
    "Compound Blue", "Impermax V2", "Timeswap", "Folks Finance xChain",
    "RociFi", "CREAM Lending", "wefi", "PWN", "WePiggy", "dForce",
    "MonoLend", "Fuji Finance", "YLDR", "Unilend V1", "Hundred Finance",
    "Fringe V2", "Ajna V2", "Marinus", "Teller", "Hodltree", "FilDA",
    "DeFiner", "Roe Finance", "Midas Capital", "CygnusDAO", "88mph",
    "ParaSpace Lending V1", "Tarot", "SMARDEX P2P Lending", "Prime Protocol",
    "OmniBTC", "Keom Protocol", "ForTube", "MANTRA DAO", "Ooki",
    "Flux Protocol", "Atlantis Loans", "Market", "0vix", "Quickswap Lend",
    "BonqDAO", "Owna", "Altr Lend", "Ploutos Money", "Sushi Kashi",
]

DEPRECATED = {
    "Ooki", "Flux Protocol", "Atlantis Loans", "Market", "0vix",
    "Quickswap Lend", "BonqDAO", "Owna", "Altr Lend",
    "Ploutos Money", "Sushi Kashi",
}
IMPLEMENTED = {
    "Aave": ("aave_v3", "discovery_partial"),
    "RNT Lend": ("aave_v3_fork", "discovery_partial"),
    "Compound V3": ("compound_v3_comet", "discovery_partial"),
    "Fluid Lending": ("fluid_vault_resolver", "discovery_partial"),
    "Morpho Blue": ("morpho_blue", "discovery_partial"),
}
DDL = """
CREATE TABLE IF NOT EXISTS protocol_catalog (
  protocol_name text NOT NULL,
  chain text NOT NULL,
  chain_id integer NOT NULL,
  protocol_key text NOT NULL,
  category text NOT NULL DEFAULT 'Lending',
  lifecycle_status text NOT NULL,
  adapter_family text,
  adapter_status text NOT NULL,
  tvl_usd numeric,
  source text NOT NULL,
  source_updated_at timestamptz,
  observed_at timestamptz NOT NULL DEFAULT now(),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY(protocol_key, chain_id)
);
CREATE INDEX IF NOT EXISTS protocol_catalog_chain_status_idx
  ON protocol_catalog(chain_id,lifecycle_status,adapter_status);
"""

def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())

def _protocol_index(payload: Any) -> dict[str, dict]:
    if not isinstance(payload, list):
        return {}
    return {_key(str(item.get("name", ""))): item for item in payload
            if isinstance(item, dict) and item.get("name")}

def sync_polygon_protocol_catalog(store) -> dict[str, Any]:
    """Upsert the 50-protocol Polygon inventory with best-effort live TVL metadata."""
    with store.connect() as conn:
        conn.execute(DDL)

    live: dict[str, dict] = {}
    source_ok = False
    source_error = None
    try:
        response = requests.get(DEFILLAMA_PROTOCOLS_URL, timeout=12,
                                headers={"User-Agent": "KRATOS-Protocol-Discovery/1.0"})
        response.raise_for_status()
        live = _protocol_index(response.json())
        source_ok = True
    except Exception as exc:
        source_error = type(exc).__name__ + ": " + str(exc)[:180]

    matched = 0
    deprecated_count = 0
    adapter_counts: dict[str, int] = {}
    with store.connect() as conn:
        for name in POLYGON_LENDING_PROTOCOLS:
            item = live.get(_key(name), {})
            # API chainTvls may be absent for delisted/deprecated protocols.
            chain_tvls = item.get("chainTvls") or {}
            tvl = chain_tvls.get(CHAIN)
            if isinstance(tvl, dict):
                tvl = tvl.get("tvl")
                if isinstance(tvl, list):
                    tvl = sum(float(x.get("totalLiquidityUSD", 0) or 0)
                              for x in tvl if isinstance(x, dict))
            try:
                tvl_value = float(tvl) if tvl is not None else None
            except (TypeError, ValueError):
                tvl_value = None
            is_deprecated = name in DEPRECATED or bool(item.get("dead", False))
            family, adapter_status = IMPLEMENTED.get(name, (None, "catalogued_unmapped"))
            if is_deprecated:
                lifecycle = "deprecated_or_inactive"
                adapter_status = "historical_only"
                deprecated_count += 1
            else:
                lifecycle = "listed_unverified"
            if item:
                matched += 1
            adapter_counts[adapter_status] = adapter_counts.get(adapter_status, 0) + 1
            conn.execute(
                """INSERT INTO protocol_catalog
                   (protocol_name,chain,chain_id,protocol_key,category,lifecycle_status,
                    adapter_family,adapter_status,tvl_usd,source,source_updated_at,metadata,observed_at)
                   VALUES(%s,%s,%s,%s,'Lending',%s,%s,%s,%s,%s,now(),%s::jsonb,now())
                   ON CONFLICT(protocol_key,chain_id) DO UPDATE SET
                    protocol_name=EXCLUDED.protocol_name,
                    lifecycle_status=EXCLUDED.lifecycle_status,
                    adapter_family=EXCLUDED.adapter_family,
                    adapter_status=EXCLUDED.adapter_status,
                    tvl_usd=COALESCE(EXCLUDED.tvl_usd,protocol_catalog.tvl_usd),
                    source=EXCLUDED.source,source_updated_at=EXCLUDED.source_updated_at,
                    metadata=EXCLUDED.metadata,observed_at=now()""",
                (name, CHAIN, CHAIN_ID, _key(name), lifecycle, family, adapter_status,
                 tvl_value, "defillama_protocols_api" if source_ok else "curated_defillama_snapshot",
                 __import__("json").dumps({"defillama_slug": item.get("slug"),
                    "listed_chain": CHAIN, "metadata_match": bool(item),
                    "dead_flag": bool(item.get("dead", False)),
                    "warning": "Catalog presence is not proof of a live lending deployment or liquidation support."}))
            )

    return {
        "ok": True, "chain": CHAIN, "chain_id": CHAIN_ID,
        "catalogued_protocols": len(POLYGON_LENDING_PROTOCOLS),
        "live_metadata_matches": matched if source_ok else None,
        "deprecated_or_inactive": deprecated_count,
        "adapter_status_counts": adapter_counts,
        "source": "DeFiLlama Polygon Lending category snapshot",
        "live_metadata_refresh": source_ok,
        "source_error": source_error,
        "borrower_scans_started": 0,
        "transactions_submitted": False,
        "note": "This catalog registers protocol targets. Only five have existing partial discovery adapters; remaining entries require deployment verification and protocol-specific adapters before borrower scanning."
    }
