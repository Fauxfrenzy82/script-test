from decimal import Decimal

from morpho_opportunity_planner import _polymarket_exit_quote


def _diag(**overrides):
    data = {
        "classification": "polymarket_conditional_tokens",
        "condition_resolved": False,
        "clob_best_bid": 0.141,
        "clob_best_ask": 0.142,
        "clob_bid_levels_detail": [{"price": 0.141, "size": 500.0}],
        "clob_full_supply_fill_fraction": 1.0,
        "clob_remaining_unfilled_shares": 0.0,
        "token_id": "123",
    }
    data.update(overrides)
    return data


def test_unresolved_market_below_repayment_is_rejected():
    result = _polymarket_exit_quote(
        _diag(), seized=331_670_000, debt_decimals=6,
        flash_amount=69_580_000, slippage_bps=50,
    )
    assert result is not None
    venue, quoted, minimum, path, fees, quote_gas, tokens, assessment = result
    assert venue == "polymarket_clob"
    assert quoted == 46_765_470
    assert minimum < quoted
    assert path == b""
    assert fees == []
    assert quote_gas == 0
    assert assessment["status"] == "market_exit_unprofitable"
    assert assessment["atomic_exit"] is False


def test_resolved_losing_outcome_is_rejected():
    result = _polymarket_exit_quote(
        _diag(
            condition_resolved=True,
            payout_denominator="1",
            payout_numerator_for_outcome="0",
        ),
        seized=17_177_636, debt_decimals=6,
        flash_amount=19_520_000, slippage_bps=50,
    )
    assert result is not None
    assert result[0] == "polymarket_ctf_redeem"
    assert result[1] == 0
    assert result[-1]["status"] == "resolved_losing_outcome"


def test_resolved_winner_is_identified_as_atomic_redemption_candidate():
    result = _polymarket_exit_quote(
        _diag(
            condition_resolved=True,
            payout_denominator="1",
            payout_numerator_for_outcome="1",
        ),
        seized=100_000_000, debt_decimals=6,
        flash_amount=50_000_000, slippage_bps=50,
    )
    assert result is not None
    assert result[0] == "polymarket_ctf_redeem"
    assert result[1] == 100_000_000
    assert result[2] == 100_000_000
    assert result[-1]["status"] == "ctf_redeem_route_found_unverified"
    assert result[-1]["atomic_exit"] is True


def test_unresolved_positive_clob_quote_is_not_marked_atomic():
    result = _polymarket_exit_quote(
        _diag(
            clob_best_bid=0.8,
            clob_bid_levels_detail=[{"price": 0.8, "size": 200.0}],
        ),
        seized=100_000_000, debt_decimals=6,
        flash_amount=50_000_000, slippage_bps=50,
    )
    assert result is not None
    assert result[-1]["status"] == "clob_exit_positive_non_atomic"
    assert result[-1]["atomic_exit"] is False


def test_insufficient_orderbook_depth_is_rejected():
    result = _polymarket_exit_quote(
        _diag(
            clob_bid_levels_detail=[{"price": 0.8, "size": 20.0}],
            clob_full_supply_fill_fraction=0.1,
            clob_remaining_unfilled_shares=80.0,
        ),
        seized=100_000_000, debt_decimals=6,
        flash_amount=50_000_000, slippage_bps=50,
    )
    assert result is not None
    assert result[-1]["status"] == "clob_depth_insufficient"
    assert result[-1]["depth_sufficient"] is False
