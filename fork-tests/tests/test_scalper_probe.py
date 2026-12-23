import unittest
from decimal import Decimal

from scalper_probe import dynamic_notionals, _select_best_route_candidates
from opportunity_engine import _cycles


class ScalperProbeTests(unittest.TestCase):
    def test_sizes_include_cent_scale_and_compound_with_balance(self):
        first = dynamic_notionals(Decimal("1.00"))
        self.assertEqual(first[0], Decimal("0.010000"))
        self.assertEqual(first[-1], Decimal("1.000000"))
        self.assertEqual(len(first), 4)
        second = dynamic_notionals(Decimal("1.25"))
        self.assertGreater(second[-1], first[-1])

    def test_only_best_size_per_route_is_compounded(self):
        route = [{"pool": "0xpool", "token_out": "0xtoken"}]
        rows = [
            ("small", {"start_token": "0xbase", "route": route, "net_profit_estimate_usd": "0.01"}),
            ("large", {"start_token": "0xbase", "route": route, "net_profit_estimate_usd": "0.04"}),
            ("other", {"start_token": "0xbase", "route": [{"pool": "0xother", "token_out": "0xtoken"}],
                       "net_profit_estimate_usd": "0.02"}),
        ]
        selected = _select_best_route_candidates(rows)
        self.assertEqual({row[0] for row in selected}, {"large", "other"})

    def test_fast_mode_excludes_three_hop_cycles(self):
        pools = [
            {"address":"p1","token0":"a","token1":"b"},
            {"address":"p2","token0":"b","token1":"a"},
            {"address":"p3","token0":"b","token1":"c"},
            {"address":"p4","token0":"c","token1":"a"},
        ]
        cycles = _cycles(pools, 100, max_hops=2)
        self.assertTrue(all(len(hops) <= 2 for _, hops in cycles))

    def test_zero_balance_has_no_trade_sizes(self):
        self.assertEqual(dynamic_notionals(Decimal("0")), [])

    def test_fractional_cent_balance_is_not_rounded_up(self):
        values = dynamic_notionals(Decimal("0.0005"))
        self.assertTrue(all(value <= Decimal("0.0005") for value in values))


if __name__ == "__main__":
    unittest.main()
