"""Shared, fail-closed collateral and Polygon gas accounting for KRATOS.

All amounts remain in raw token units until decimals are verified. Gas cost is
valued from a live Polygon fee quote and native-token USD price. A quote-level
estimate is never represented as a full liquidation transaction simulation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


WAD = 10**18
WEI_PER_POL = 10**18


def collateral_snapshot(
    *,
    token_address: str,
    balance_raw: int,
    decimals: int | None,
    price_usd: Decimal | str | int | None,
    enabled: bool = True,
    token_code_present: bool = True,
    block_number: int | None = None,
    source: str | None = None,
    oracle_address: str | None = None,
    oracle_price_raw: int | str | None = None,
    oracle_code_present: bool = True,
    require_usd_price: bool = True,
) -> dict[str, Any]:
    """Return a verifiable per-position collateral snapshot; fail closed."""
    balance = int(balance_raw)
    if balance < 0:
        raise ValueError("collateral balance cannot be negative")
    try:
        dec = int(decimals) if decimals is not None else None
    except (TypeError, ValueError):
        dec = None
    try:
        price = Decimal(str(price_usd)) if price_usd is not None else None
    except (InvalidOperation, ValueError):
        price = None
    valid = bool(token_address) and token_code_present and dec is not None and 0 <= dec <= 36
    positive_price = price is not None and price.is_finite() and price > 0
    value = (Decimal(balance) / (Decimal(10) ** dec) * price
             if valid and positive_price else None)
    try:
        oracle_raw = int(oracle_price_raw) if oracle_price_raw is not None else None
    except (TypeError, ValueError):
        oracle_raw = None
    if not token_code_present:
        status = "invalid_token_no_bytecode"
    elif not enabled:
        status = "collateral_disabled"
    elif balance == 0:
        status = "no_collateral"
    elif not valid:
        status = "unverified_collateral_metadata"
    elif oracle_address and (not oracle_code_present or not oracle_raw or oracle_raw <= 0):
        status = "unverified_collateral_oracle"
    elif require_usd_price and not positive_price:
        status = "unpriced_collateral"
    else:
        status = "verified_collateral"
    return {
        "token_address": str(token_address),
        "balance_raw": str(balance),
        "decimals": dec,
        "price_usd": str(price) if positive_price else None,
        "value_usd": str(value) if value is not None else None,
        "enabled": bool(enabled),
        "token_code_present": bool(token_code_present),
        "verified": status == "verified_collateral",
        "status": status,
        "block_number": block_number,
        "source": source,
        "oracle_address": oracle_address,
        "oracle_price_raw": str(oracle_raw) if oracle_raw is not None else None,
        "oracle_code_present": bool(oracle_code_present),
        "usd_value_verified": value is not None,
    }


def polygon_gas_market(w3, native_token_usd: Decimal | str | int, block: int | str = "pending") -> dict[str, Any]:
    """Read current Polygon PoS fee conditions; never substitute a fixed gas price."""
    native_usd = Decimal(str(native_token_usd))
    if not native_usd.is_finite() or native_usd <= 0:
        raise ValueError("native-token USD price must be positive and current")
    try:
        head = w3.eth.get_block(block)
        head_source = str(block)
    except Exception:
        head = w3.eth.get_block("latest")
        head_source = "latest_fallback"
    base_fee = int(head.get("baseFeePerGas") or 0)
    try:
        provider_quote = int(w3.eth.gas_price)
    except Exception as exc:
        raise RuntimeError("live Polygon gas quote unavailable") from exc
    try:
        priority = int(w3.eth.max_priority_fee)
    except Exception:
        priority = max(0, provider_quote - base_fee)
    effective = max(provider_quote, base_fee + priority) if base_fee else provider_quote
    max_fee = (2 * base_fee + priority) if base_fee else provider_quote
    return {
        "chain_id": int(w3.eth.chain_id),
        "block_number": int(head["number"]) if head.get("number") is not None else None,
        "base_fee_per_gas_wei": str(base_fee) if base_fee else None,
        "priority_fee_per_gas_wei": str(priority),
        "provider_gas_quote_wei": str(provider_quote),
        "effective_gas_price_wei": str(effective),
        "recommended_max_fee_per_gas_wei": str(max_fee),
        "block_source": head_source,
        "native_token_symbol": "POL",
        "native_token_usd": str(native_usd),
        "gas_price_source": "Polygon RPC eth_gasPrice + pending baseFeePerGas/max_priority_fee",
        "fee_model": "polygon_pos_eip1559" if base_fee else "polygon_pos_provider_quote",
    }


def estimate_transaction_gas(call_function, tx: dict[str, Any], buffer_bps: int = 12_000) -> dict[str, Any]:
    """Estimate the actual encoded transaction call; no hard-coded gas fallback."""
    if not 10_000 <= int(buffer_bps) <= 20_000:
        raise ValueError("gas buffer must be between 100% and 200%")
    estimate = int(call_function.estimate_gas(tx))
    if estimate <= 0:
        raise RuntimeError("transaction gas estimate is zero")
    limit = (estimate * int(buffer_bps) + 9_999) // 10_000
    return {
        "estimated_gas_units": estimate,
        "gas_limit_with_buffer": limit,
        "buffer_bps": int(buffer_bps),
        "estimate_source": "eth_estimateGas_on_exact_call",
        "transaction_level_simulation": True,
    }


def gas_cost_usd(gas_limit: int, gas_market: dict[str, Any]) -> dict[str, str]:
    units = int(gas_limit)
    if units <= 0:
        raise ValueError("gas limit must be positive")
    price = Decimal(str(gas_market["effective_gas_price_wei"]))
    native_usd = Decimal(str(gas_market["native_token_usd"]))
    cost_wei = units * int(price)
    cost_native = Decimal(cost_wei) / Decimal(WEI_PER_POL)
    return {
        "gas_limit": str(units),
        "gas_cost_wei": str(cost_wei),
        "gas_cost_native": str(cost_native),
        "gas_cost_usd": str(cost_native * native_usd),
    }


def net_after_costs(
    gross_profit_usd: Decimal | str | int,
    gas_usd: Decimal | str | int,
    flash_fee_usd: Decimal | str | int = 0,
    swap_fee_usd: Decimal | str | int = 0,
    mev_cost_usd: Decimal | str | int = 0,
    bridge_cost_usd: Decimal | str | int = 0,
) -> dict[str, str]:
    gross = Decimal(str(gross_profit_usd))
    costs = {
        "gas": Decimal(str(gas_usd)),
        "flash_fee": Decimal(str(flash_fee_usd)),
        "swap_fee": Decimal(str(swap_fee_usd)),
        "mev": Decimal(str(mev_cost_usd)),
        "bridge": Decimal(str(bridge_cost_usd)),
    }
    total = sum(costs.values(), Decimal(0))
    return {
        "gross_profit_usd": str(gross),
        "gas_cost_usd": str(costs["gas"]),
        "flash_fee_usd": str(costs["flash_fee"]),
        "swap_fee_usd": str(costs["swap_fee"]),
        "mev_cost_usd": str(costs["mev"]),
        "bridge_cost_usd": str(costs["bridge"]),
        "total_cost_usd": str(total),
        "net_profit_usd": str(gross - total),
        "positive_net": gross - total > 0,
    }
