import unittest
from decimal import Decimal

from scalper_probe import dynamic_notionals


class ScalperProbeTests(unittest.TestCase):
    def test_sizes_include_cent_scale_and_compound_with_balance(self):
        first = dynamic_notionals(Decimal("1.00"))
        self.assertEqual(first[0], Decimal("0.010000"))
        self.assertEqual(first[-1], Decimal("1.000000"))
        second = dynamic_notionals(Decimal("1.25"))
        self.assertGreater(second[-1], first[-1])

    def test_zero_balance_has_no_trade_sizes(self):
        self.assertEqual(dynamic_notionals(Decimal("0")), [])

    def test_fractional_cent_balance_is_not_rounded_up(self):
        values = dynamic_notionals(Decimal("0.0005"))
        self.assertTrue(all(value <= Decimal("0.0005") for value in values))


if __name__ == "__main__":
    unittest.main()
