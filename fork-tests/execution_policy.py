"""Shared Polygon transaction policy: no fixed gas-price ceiling.

Profit-seeking liquidation paths must include the full live gas cost in their
net-profit calculation. Network validity, wallet balance, block gas limits,
and exact transaction simulation remain mandatory.
"""
from __future__ import annotations

POLYGON_CHAIN_ID = 137
# Compatibility sentinel for existing callers; deliberately not a price cap.
MAX_POLYGON_GAS_PRICE_WEI = (1 << 256) - 1


def max_gas_price_wei(env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> int:
    """Return an effectively unbounded compatibility sentinel.

    Kept for fee-quote helpers that historically accepted a cap. This function
    no longer reads or enforces MORPHO_MAX_GAS_PRICE_WEI.
    """
    return MAX_POLYGON_GAS_PRICE_WEI


def gas_price_within_cap(gas_price_wei: int, env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> bool:
    """Validate that a usable positive fee quote exists; no fixed ceiling applies."""
    return int(gas_price_wei) > 0
