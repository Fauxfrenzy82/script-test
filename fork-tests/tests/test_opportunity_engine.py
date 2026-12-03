import unittest
from decimal import Decimal
from opportunity_engine import _quote_v2, _cycles, _security_grade


class OpportunityEngineTests(unittest.TestCase):
    def pool(self, address, token0, token1, r0, r1, fee=30):
        return {"address": address, "token0": token0, "token1": token1,
                "reserves0": r0, "reserves1": r1, "fee_bps": fee,
                "quote_type": "constant_product_v2"}

    def test_v2_quote_applies_fee_and_constant_product(self):
        p = self.pool("pool-a", "token-a", "token-b", 1_000_000, 2_000_000)
        out = _quote_v2(p, "token-a", 10_000)
        self.assertGreater(out, 0)
        self.assertLess(out, 20_000)
        self.assertEqual(_quote_v2(p, "token-c", 10_000), 0)

    def test_two_pool_cycle_requires_distinct_pool_contracts(self):
        a = self.pool("pool-a", "token-a", "token-b", 1_000_000, 2_000_000)
        b = self.pool("pool-b", "token-a", "token-b", 1_000_000, 2_100_000)
        cycles = _cycles([a, b], 100)
        self.assertTrue(any(len(hops) == 2 for _, hops in cycles))
        self.assertTrue(all(hops[0][0]["address"] != hops[1][0]["address"]
                            for _, hops in cycles if len(hops) == 2))

    def test_three_pool_triangle_is_discovered(self):
        pools = [
            self.pool("ab", "a", "b", 1_000_000, 1_000_000),
            self.pool("bc", "b", "c", 1_000_000, 1_000_000),
            self.pool("ca", "c", "a", 1_000_000, 1_000_000),
        ]
        cycles = _cycles(pools, 100)
        self.assertTrue(any(len(hops) == 3 for _, hops in cycles))

    def test_security_unknown_is_not_passed(self):
        result = _security_grade(["0x" + "11" * 20], {})
        self.assertEqual(result["0x" + "11" * 20]["status"], "unknown")

    def test_security_honeypot_or_high_tax_fails(self):
        address = "0x" + "11" * 20
        checks = _security_grade([address], {address: {
            "is_honeypot": "0", "is_blacklisted": "0", "cannot_sell_all": "0",
            "buy_tax": "0.02", "sell_tax": "0.00", "is_open_source": "1"}})
        self.assertEqual(checks[address]["status"], "screen_fail")


if __name__ == "__main__":
    unittest.main()
