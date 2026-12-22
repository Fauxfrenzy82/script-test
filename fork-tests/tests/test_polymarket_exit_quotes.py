import unittest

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


class TestPolymarketExitQuotes(unittest.TestCase):
    def test_unresolved_market_below_repayment_is_rejected(self):
        result = _polymarket_exit_quote(
            _diag(), seized=331_670_000, debt_decimals=6,
            flash_amount=69_580_000, slippage_bps=50,
        )
        self.assertIsNotNone(result)
        venue, quoted, minimum, path, fees, quote_gas, tokens, assessment = result
        self.assertEqual(venue, "polymarket_clob")
        self.assertEqual(quoted, 46_765_470)
        self.assertLess(minimum, quoted)
        self.assertEqual(path, b"")
        self.assertEqual(fees, [])
        self.assertEqual(quote_gas, 0)
        self.assertEqual(assessment["status"], "market_exit_unprofitable")
        self.assertFalse(assessment["atomic_exit"])

    def test_resolved_losing_outcome_is_rejected(self):
        result = _polymarket_exit_quote(
            _diag(
                condition_resolved=True,
                payout_denominator="1",
                payout_numerator_for_outcome="0",
            ),
            seized=17_177_636, debt_decimals=6,
            flash_amount=19_520_000, slippage_bps=50,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "polymarket_ctf_redeem")
        self.assertEqual(result[1], 0)
        self.assertEqual(result[-1]["status"], "resolved_losing_outcome")

    def test_resolved_winner_is_identified_as_atomic_redemption_candidate(self):
        result = _polymarket_exit_quote(
            _diag(
                condition_resolved=True,
                payout_denominator="1",
                payout_numerator_for_outcome="1",
            ),
            seized=100_000_000, debt_decimals=6,
            flash_amount=50_000_000, slippage_bps=50,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result[0], "polymarket_ctf_redeem")
        self.assertEqual(result[1], 100_000_000)
        self.assertEqual(result[2], 100_000_000)
        self.assertEqual(result[-1]["status"], "ctf_redeem_route_found_unverified")
        self.assertTrue(result[-1]["atomic_exit"])

    def test_unresolved_positive_clob_quote_is_not_marked_atomic(self):
        result = _polymarket_exit_quote(
            _diag(
                clob_best_bid=0.8,
                clob_bid_levels_detail=[{"price": 0.8, "size": 200.0}],
            ),
            seized=100_000_000, debt_decimals=6,
            flash_amount=50_000_000, slippage_bps=50,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result[-1]["status"], "clob_exit_positive_non_atomic")
        self.assertFalse(result[-1]["atomic_exit"])

    def test_insufficient_orderbook_depth_is_rejected(self):
        result = _polymarket_exit_quote(
            _diag(
                clob_bid_levels_detail=[{"price": 0.8, "size": 20.0}],
                clob_full_supply_fill_fraction=0.1,
                clob_remaining_unfilled_shares=80.0,
            ),
            seized=100_000_000, debt_decimals=6,
            flash_amount=50_000_000, slippage_bps=50,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result[-1]["status"], "clob_depth_insufficient")
        self.assertFalse(result[-1]["depth_sufficient"])


if __name__ == "__main__":
    unittest.main()
