"""Shared execution economics policy for Polygon strategies."""
from __future__ import annotations
import os

POLYGON_CHAIN_ID = 137
MAX_POLYGON_GAS_PRICE_WEI = 300_000_000_000  # hard ceiling: 300 Gwei

def max_gas_price_wei(env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> int:
    """Return the configured ceiling, never allowing any strategy above 300 Gwei."""
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return MAX_POLYGON_GAS_PRICE_WEI
    try:
        configured = int(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{env_name} must be an integer number of wei") from exc
    if configured <= 0:
        return 0
    return min(configured, MAX_POLYGON_GAS_PRICE_WEI)

def gas_price_within_cap(gas_price_wei: int, env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> bool:
    cap = max_gas_price_wei(env_name)
    return cap > 0 and 0 < int(gas_price_wei) <= cap
