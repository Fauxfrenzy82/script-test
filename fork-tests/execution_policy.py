"""Shared Polygon transaction policy with a hard 300 Gwei execution ceiling.

Research and simulation continue above the ceiling, but no live execution or
administrative transaction may be submitted above the configured cap. The
environment variable may lower the ceiling, never raise it.
"""
from __future__ import annotations

import os

POLYGON_CHAIN_ID = 137
MAX_POLYGON_GAS_PRICE_WEI = 300_000_000_000


def max_gas_price_wei(env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> int:
    """Return the configured cap, bounded by the hard 300 Gwei maximum."""
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return MAX_POLYGON_GAS_PRICE_WEI
    try:
        configured = int(raw)
    except (TypeError, ValueError):
        return MAX_POLYGON_GAS_PRICE_WEI
    if configured <= 0:
        return 0
    return min(configured, MAX_POLYGON_GAS_PRICE_WEI)


def gas_price_within_cap(
    gas_price_wei: int, env_name: str = "MORPHO_MAX_GAS_PRICE_WEI"
) -> bool:
    """Return true only for a positive live fee quote at or below the cap."""
    try:
        gas_price = int(gas_price_wei)
    except (TypeError, ValueError):
        return False
    cap = max_gas_price_wei(env_name)
    return gas_price > 0 and cap > 0 and gas_price <= cap
