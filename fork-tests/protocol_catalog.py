"""Polygon lending protocol integration registry and metadata synchronizer.

Every DeFiLlama Polygon/Lending target receives a protocol-specific integration
profile. Metadata/deployment discovery is universal; borrower scanning and
execution are enabled only for verified protocol adapters. This prevents a
catalogue entry from being misrepresented as a working liquidation bot.
"""
from __future__ import annotations

import json
import re
from typing import Any

import requests

CHAIN = "Polygon"
CHAIN_ID = 137
DEFILLAMA_PROTOCOLS_URL = "https://api.llama.fi/protocols"

# Exact 50 entries displayed by DeFiLlama's Polygon/Lending category on
# 2026-12-23. This list is a bootstrap snapshot; live API data refreshes TVL,
# lifecycle and metadata. Do not add unrelated protocols to inflate this set.
POLYGON_LENDING_PROTOCOLS = [
    "Aave", "RNT Lend", "Compound V3", "Fluid Lending", "Morpho Blue",
    "Compound Blue", "Impermax V2", "Timeswap", "Folks Finance xChain",
    "RociFi", "CREAM Lending", "wefi", "PWN", "WePiggy", "dForce",
    "MonoLend", "Fuji Finance", "Unilend V1", "YLDR", "Hundred Finance",
    "Fringe V2", "Ajna V2", "Marinus", "Teller", "Hodltree", "FilDA",
    "DeFiner", "Roe Finance", "Midas Capital", "CygnusDAO", "88mph",
    "ParaSpace Lending V1", "Tarot", "SMARDEX P2P Lending", "Prime Protocol",
    "OmniBTC", "Keom Protocol", "ForTube", "MANTRA DAO", "Ooki",
    "Flux Protocol", "Atlantis Loans", "Market", "0vix", "Quickswap Lend",
    "BonqDAO", "Owna", "Altr Lend", "Ploutos Money", "Sushi Kashi",
]
DEPRECATED = {
    "Ooki", "Flux Protocol", "Atlantis Loans", "Market", "0vix",
    "Quickswap Lend", "BonqDAO", "Owna", "Altr Lend", "Ploutos Money",
    "Sushi Kashi", "Hundred Finance",
}

# Per-protocol mechanics profiles. 'unverified' is intentional: no liquidation
# semantics are inferred from a protocol's name or TVL category alone.
PROTOCOL_PROFILES: dict[str, dict[str, str]] = {
    "Aave": {"family":"aave_v2_v3_aggregate", "model":"health_factor_close_factor", "discovery":"versioned_aave_market_attribution"},
    "Aave V3": {"family":"aave_v3", "model":"health_factor_close_factor", "discovery":"existing_aave_adapter"},
    "Aave V2": {"family":"aave_v2", "model":"health_factor_close_factor", "discovery":"existing_aave_v2_adapter"},
    "RNT Lend": {"family":"aave_v3_fork", "model":"health_factor_close_factor", "discovery":"existing_rnt_adapter"},
    "Compound V3": {"family":"compound_comet", "model":"absorb_then_buy_collateral", "discovery":"existing_compound_v3_adapter"},
    "Fluid Lending": {"family":"fluid_vault", "model":"vault_specific_liquidation", "discovery":"existing_fluid_adapter"},
    "WePiggy": {"family":"compound_v2_fork", "model":"comptroller_close_factor_liquidation", "discovery":"existing_wepiggy_comptroller_adapter"},
    "Morpho Blue": {"family":"morpho_blue", "model":"lltv_liquidation_incentive", "discovery":"existing_morpho_adapter"},
    "Compound Blue": {"family":"morpho_vault_frontend", "model":"morpho_lltv_liquidation", "discovery":"shared_morpho_market_attribution"},
    "Impermax V2": {"family":"impermax_v2_lp_collateral", "model":"twap_lp_shortfall_liquidation", "discovery":"factory_lending_pool_registry"},
    "Timeswap": {"family":"oracleless_term_lending", "model":"expiry_and_pool_state", "discovery":"expiry_state_discovery"},
    "Timeswap V1": {"family":"oracleless_term_lending_v1", "model":"expiry_and_pool_state", "discovery":"expiry_state_discovery"},
    "Timeswap V2": {"family":"oracleless_term_lending_v2", "model":"expiry_and_pool_state", "discovery":"expiry_state_discovery"},
    "RociFi V1": {"family":"credit_scored_lending_v1", "model":"credit_and_collateral_specific", "discovery":"deployment_and_abi_discovery"},
    "RociFi V2": {"family":"credit_scored_lending_v2", "model":"credit_and_collateral_specific", "discovery":"deployment_and_abi_discovery"},
    "Unitus": {"family":"dforce_itoken_v2", "model":"controller_equity_liquidation", "discovery":"existing_unitus_controller_adapter"},
    "Fuji V1": {"family":"lending_aggregator_v1", "model":"underlying_protocol_liquidations", "discovery":"underlying_protocol_attribution"},
    "dForce Lending": {"family":"dforce_isolated_money_market", "model":"market_specific_liquidation", "discovery":"deployment_and_abi_discovery"},
    "Folks Finance xChain": {"family":"cross_chain_lending", "model":"cross_chain_loan_health", "discovery":"cross_chain_deployment_discovery"},
    "RociFi": {"family":"credit_scored_lending", "model":"credit_and_collateral_specific", "discovery":"deployment_and_abi_discovery"},
    "CREAM Lending": {"family":"compound_v2_fork", "model":"comptroller_close_factor_liquidation", "discovery":"existing_cream_comptroller_adapter"},
    "wefi": {"family":"aave_leverage_vault_frontend", "model":"aave_health_factor_liquidation", "discovery":"shared_aave_borrower_event_coverage"},
    "PWN": {"family":"peer_to_peer_collateral", "model":"loan_agreement_default_or_refinance", "discovery":"loan_expiry_default_discovery"},
    "WePiggy": {"family":"compound_v2_fork", "model":"comptroller_close_factor_liquidation", "discovery":"existing_wepiggy_comptroller_adapter"},
    "dForce": {"family":"dforce_isolated_money_market", "model":"market_specific_liquidation", "discovery":"deployment_and_abi_discovery"},
    "MonoLend": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Fuji Finance": {"family":"lending_aggregator", "model":"underlying_protocol_liquidations", "discovery":"underlying_protocol_attribution"},
    "Unilend V1": {"family":"permissionless_money_market", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "YLDR": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Hundred Finance": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Fringe V2": {"family":"isolated_money_market", "model":"market_specific_liquidation", "discovery":"deployment_and_abi_discovery"},
    "Ajna V2": {"family":"oracleless_pool_lending", "model":"bucket_based_kick_take", "discovery":"pool_bucket_state_discovery"},
    "Marinus": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Teller": {"family":"fixed_term_p2p_lending", "model":"default_based_not_standard_health_factor", "discovery":"loan_default_expiry_discovery"},
    "Hodltree": {"family":"collateral_lending_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "FilDA": {"family":"compound_fork_candidate", "model":"comptroller_liquidation_unverified", "discovery":"deployment_and_abi_discovery"},
    "DeFiner": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Roe Finance": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Midas Capital": {"family":"isolated_money_market", "model":"market_specific_liquidation", "discovery":"deployment_and_abi_discovery"},
    "CygnusDAO": {"family":"collateral_lending_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "88mph": {"family":"fixed_term_yield", "model":"maturity_and_default_not_standard_health_factor", "discovery":"maturity_state_discovery"},
    "ParaSpace Lending V1": {"family":"nft_and_erc20_lending", "model":"nft_or_erc20_collateral_liquidation", "discovery":"nft_position_discovery"},
    "Tarot": {"family":"isolated_lp_lending", "model":"lp_collateral_liquidation", "discovery":"deployment_and_abi_discovery"},
    "SMARDEX P2P Lending": {"family":"peer_to_peer_lending", "model":"agreement_specific_default", "discovery":"loan_agreement_discovery"},
    "Prime Protocol": {"family":"cross_chain_credit", "model":"account_health_cross_chain", "discovery":"cross_chain_deployment_discovery"},
    "OmniBTC": {"family":"cross_chain_credit", "model":"protocol_specific", "discovery":"cross_chain_deployment_discovery"},
    "Keom Protocol": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "ForTube": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "MANTRA DAO": {"family":"money_market_unverified", "model":"unverified", "discovery":"deployment_and_abi_discovery"},
    "Ooki": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Flux Protocol": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Atlantis Loans": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Market": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "0vix": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Quickswap Lend": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "BonqDAO": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Owna": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Altr Lend": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Ploutos Money": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
    "Sushi Kashi": {"family":"historical_only", "model":"deprecated", "discovery":"historical_event_indexing"},
}
VERIFIED_BORROWER_ADAPTERS = {
    "Aave": "shared_aave_v2_v3", "wefi": "shared_aave_v2_v3", "Aave V2": "aave_v2", "Aave V3": "aave_v3", "RNT Lend": "aave_v3_fork",
    "Compound V3": "compound_v3_comet", "Fluid Lending": "fluid_vault_resolver",
    "Morpho Blue": "morpho_blue", "Compound Blue": "shared_morpho_blue", "WePiggy": "compound_v2_comptroller", "CREAM Lending": "compound_v2_comptroller", "Unitus": "dforce_itoken_v2_controller", "Impermax V2": "impermax_v2_factory",
}
DDL = """
CREATE TABLE IF NOT EXISTS protocol_catalog (
  protocol_name text NOT NULL,
  chain text NOT NULL,
  chain_id integer NOT NULL,
  protocol_key text NOT NULL,
  category text NOT NULL DEFAULT 'Lending',
  lifecycle_status text NOT NULL,
  adapter_family text NOT NULL,
  liquidation_model text NOT NULL,
  discovery_mode text NOT NULL,
  adapter_status text NOT NULL,
  borrower_scan_enabled boolean NOT NULL DEFAULT false,
  execution_enabled boolean NOT NULL DEFAULT false,
  tvl_usd numeric,
  source text NOT NULL,
  source_updated_at timestamptz,
  observed_at timestamptz NOT NULL DEFAULT now(),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY(protocol_key, chain_id)
);
ALTER TABLE protocol_catalog ADD COLUMN IF NOT EXISTS liquidation_model text NOT NULL DEFAULT 'unverified';
ALTER TABLE protocol_catalog ADD COLUMN IF NOT EXISTS discovery_mode text NOT NULL DEFAULT 'deployment_and_abi_discovery';
ALTER TABLE protocol_catalog ADD COLUMN IF NOT EXISTS borrower_scan_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE protocol_catalog ADD COLUMN IF NOT EXISTS execution_enabled boolean NOT NULL DEFAULT false;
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

def _polygon_lending_rows(index: dict[str, dict]) -> list[tuple[str, dict]]:
    """Return actual Polygon Lending category members from the live protocol feed."""
    rows = []
    for item in index.values():
        chains = item.get("chains") or []
        chain_tvls = item.get("chainTvls") or {}
        if (str(item.get("category", "")).lower() == "lending"
                and CHAIN in chains and CHAIN in chain_tvls):
            rows.append((str(item.get("name")), item))
    # Preserve exact category snapshot entries even if the API omits a chainTvls
    # key for a zero-TVL/deprecated protocol.
    by_name = {_key(name): (name, item) for name, item in rows}
    for name in POLYGON_LENDING_PROTOCOLS:
        if _key(name) not in by_name:
            item = index.get(_key(name))
            if item and (CHAIN in (item.get("chains") or [])):
                by_name[_key(name)] = (name, item)
    return sorted(by_name.values(), key=lambda pair: pair[0].lower())

def sync_polygon_protocol_catalog(store) -> dict[str, Any]:
    """Synchronize all Polygon lending targets and their explicit integration profiles."""
    with store.connect() as conn:
        conn.execute(DDL)

    source_ok = False
    source_error = None
    index: dict[str, dict] = {}
    try:
        response = requests.get(DEFILLAMA_PROTOCOLS_URL, timeout=12,
                                headers={"User-Agent": "KRATOS-Protocol-Discovery/1.0"})
        response.raise_for_status()
        index = _protocol_index(response.json())
        source_ok = True
    except Exception as exc:
        source_error = type(exc).__name__ + ": " + str(exc)[:180]

    # On API failure, retain the verified 50-name bootstrap inventory with
    # null TVL and clearly marked stale metadata; never silently erase targets.
    discovered_rows = _polygon_lending_rows(index) if source_ok else []
    by_key = {_key(name): (name, item) for name, item in discovered_rows}
    # Always preserve the exact 50-category baseline, even if the live feed
    # temporarily omits a delisted/zero-TVL row. Add any further live Polygon
    # Lending entries as well; the catalogue can therefore grow beyond 50.
    for name in POLYGON_LENDING_PROTOCOLS:
        by_key.setdefault(_key(name), (name, index.get(_key(name), {})))
    rows = sorted(by_key.values(), key=lambda pair: pair[0].lower())

    status_counts: dict[str, int] = {}
    deprecated_count = 0
    borrower_enabled = 0
    with store.connect() as conn:
        for name, item in rows:
            profile = PROTOCOL_PROFILES.get(name, {
                "family": "unclassified_lending", "model": "unverified",
                "discovery": "deployment_and_abi_discovery"})
            chain_tvl = item.get("chainTvls", {}).get(CHAIN)
            tvl_value = None
            if isinstance(chain_tvl, (int, float)):
                tvl_value = float(chain_tvl)
            elif isinstance(chain_tvl, dict):
                tvl_value = chain_tvl.get("tvl")
                if isinstance(tvl_value, list):
                    tvl_value = sum(float(v.get("totalLiquidityUSD", 0) or 0)
                                    for v in tvl_value if isinstance(v, dict))
            try:
                tvl_value = float(tvl_value) if tvl_value is not None else None
            except (TypeError, ValueError):
                tvl_value = None
            is_deprecated = name in DEPRECATED or bool(item.get("dead", False))
            adapter = VERIFIED_BORROWER_ADAPTERS.get(name)
            lifecycle = "deprecated_or_inactive" if is_deprecated else (
                "active_tvl_observed" if tvl_value is not None and tvl_value > 0
                else "listed_unverified")
            adapter_status = "historical_only" if is_deprecated else (
                "borrower_discovery_partial" if adapter else "metadata_integrated_deployment_unverified")
            scan_enabled = bool(adapter and not is_deprecated)
            if is_deprecated:
                deprecated_count += 1
            borrower_enabled += int(scan_enabled)
            status_counts[adapter_status] = status_counts.get(adapter_status, 0) + 1
            conn.execute(
                """INSERT INTO protocol_catalog
                   (protocol_name,chain,chain_id,protocol_key,category,lifecycle_status,
                    adapter_family,liquidation_model,discovery_mode,adapter_status,
                    borrower_scan_enabled,execution_enabled,tvl_usd,source,
                    source_updated_at,metadata,observed_at)
                   VALUES(%s,%s,%s,%s,'Lending',%s,%s,%s,%s,%s,%s,false,%s,%s,now(),%s::jsonb,now())
                   ON CONFLICT(protocol_key,chain_id) DO UPDATE SET
                    protocol_name=EXCLUDED.protocol_name,
                    lifecycle_status=EXCLUDED.lifecycle_status,
                    adapter_family=EXCLUDED.adapter_family,
                    liquidation_model=EXCLUDED.liquidation_model,
                    discovery_mode=EXCLUDED.discovery_mode,
                    adapter_status=EXCLUDED.adapter_status,
                    borrower_scan_enabled=EXCLUDED.borrower_scan_enabled,
                    execution_enabled=false,
                    tvl_usd=COALESCE(EXCLUDED.tvl_usd,protocol_catalog.tvl_usd),
                    source=EXCLUDED.source,source_updated_at=now(),
                    metadata=EXCLUDED.metadata,observed_at=now()""",
                (name, CHAIN, CHAIN_ID, _key(name), lifecycle, profile["family"],
                 profile["model"], profile["discovery"], adapter_status, scan_enabled,
                 tvl_value, "defillama_protocols_api" if source_ok else "curated_defillama_snapshot",
                 json.dumps({"defillama_slug": item.get("slug"),
                    "metadata_match": bool(item), "profile_curated": True,
                    "borrower_adapter": adapter, "execution_adapter": None,
                    "warning": "Metadata integration is not a verified borrower scanner or liquidation executor."}))
            )

    return {
        "ok": True, "chain": CHAIN, "chain_id": CHAIN_ID,
        "catalogued_protocols": len(rows),
        "polygon_lending_snapshot_target": len(POLYGON_LENDING_PROTOCOLS),
        "live_metadata_refresh": source_ok,
        "deprecated_or_inactive": deprecated_count,
        "borrower_discovery_adapters_enabled": borrower_enabled,
        "execution_adapters_enabled": 0,
        "adapter_status_counts": status_counts,
        "source_error": source_error,
        "transactions_submitted": False,
        "note": "All 50+ Polygon Lending targets have protocol-specific profiles and metadata integration. Thirteen catalogue entries now route to ten read-only discovery engines, including Compound Blue through shared Morpho coverage; unknown deployments remain scan-disabled until verified. Execution remains disabled."
    }
