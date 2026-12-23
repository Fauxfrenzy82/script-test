from decimal import Decimal

from position_economics import (
    collateral_snapshot,
    gas_cost_usd,
    net_after_costs,
    polygon_gas_market,
    estimate_transaction_gas,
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



def test_onchain_oracle_can_verify_raw_collateral_without_usd_conversion():
    result = collateral_snapshot(
        token_address="0xabc", balance_raw=10**18, decimals=18,
        price_usd=None, oracle_address="0xoracle", oracle_price_raw=10**36,
        oracle_code_present=True, require_usd_price=False,
    )
    assert result["verified"] is True
    assert result["usd_value_verified"] is False


def test_polygon_gas_market_uses_live_pending_fee_data():
    class Eth:
        chain_id = 137
        gas_price = 50 * 10**9
        max_priority_fee = 30 * 10**9

        @staticmethod
        def get_block(_block):
            return {"number": 999, "baseFeePerGas": 20 * 10**9}

    class W3:
        eth = Eth()

    market = polygon_gas_market(W3(), "0.50")
    assert market["effective_gas_price_wei"] == str(50 * 10**9)
    assert market["base_fee_per_gas_wei"] == str(20 * 10**9)
    assert market["fee_model"] == "polygon_pos_eip1559"


def test_exact_call_gas_estimate_adds_bounded_buffer():
    class Call:
        @staticmethod
        def estimate_gas(_tx):
            return 100_001

    estimate = estimate_transaction_gas(Call(), {"from": "0xabc"}, 12_000)
    assert estimate["estimated_gas_units"] == 100_001
    assert estimate["gas_limit_with_buffer"] == 120_002
    assert estimate["transaction_level_simulation"] is True
