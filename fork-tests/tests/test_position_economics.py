from decimal import Decimal

from position_economics import (
    collateral_snapshot,
    gas_cost_usd,
    net_after_costs,
)


def test_collateral_snapshot_requires_balance_metadata_and_price():
    good = collateral_snapshot(
        token_address="0xabc", balance_raw=2_000_000, decimals=6,
        price_usd="1.00", enabled=True, token_code_present=True,
        block_number=123, source="pinned_chainlink_oracle",
    )
    assert good["verified"] is True
    assert Decimal(good["value_usd"]) == Decimal("2")

    no_price = collateral_snapshot(
        token_address="0xabc", balance_raw=2_000_000, decimals=6,
        price_usd=None,
    )
    assert no_price["verified"] is False
    assert no_price["status"] == "unpriced_collateral"


def test_collateral_snapshot_rejects_disabled_or_missing_code():
    disabled = collateral_snapshot(
        token_address="0xabc", balance_raw=100, decimals=18,
        price_usd=1, enabled=False,
    )
    missing_code = collateral_snapshot(
        token_address="0xabc", balance_raw=100, decimals=18,
        price_usd=1, token_code_present=False,
    )
    assert disabled["status"] == "collateral_disabled"
    assert missing_code["status"] == "invalid_token_no_bytecode"


def test_gas_cost_uses_effective_live_price_and_native_usd():
    quote = {
        "effective_gas_price_wei": str(40 * 10**9),
        "native_token_usd": "0.50",
    }
    cost = gas_cost_usd(500_000, quote)
    assert Decimal(cost["gas_cost_native"]) == Decimal("0.02")
    assert Decimal(cost["gas_cost_usd"]) == Decimal("0.010")


def test_net_profit_deducts_all_cost_categories():
    result = net_after_costs("10", "1", "0.2", "0.1", "0.3", "0.4")
    assert Decimal(result["net_profit_usd"]) == Decimal("8.0")
    assert result["positive_net"] is True
