import unittest
from unittest.mock import patch

from execution_policy import (
    MAX_POLYGON_GAS_PRICE_WEI,
    max_gas_price_wei,
    gas_price_within_cap,
)


class PolygonExecutionPolicyTests(unittest.TestCase):
    def test_default_hard_ceiling_is_300_gwei(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(max_gas_price_wei(), 300_000_000_000)

    def test_operator_can_choose_a_lower_ceiling(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "100000000000"}, clear=True):
            self.assertEqual(max_gas_price_wei(), 100_000_000_000)

    def test_operator_cannot_raise_ceiling_above_300_gwei(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "500000000000"}, clear=True):
            self.assertEqual(max_gas_price_wei(), MAX_POLYGON_GAS_PRICE_WEI)

    def test_zero_ceiling_fails_closed(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "0"}, clear=True):
            self.assertEqual(max_gas_price_wei(), 0)
            self.assertFalse(gas_price_within_cap(1))

    def test_gas_price_boundary(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(gas_price_within_cap(300_000_000_000))
            self.assertFalse(gas_price_within_cap(300_000_000_001))
            self.assertFalse(gas_price_within_cap(0))

    def test_invalid_ceiling_is_rejected(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "not-a-number"}, clear=True):
            with self.assertRaises(ValueError):
                max_gas_price_wei()


if __name__ == "__main__":
    unittest.main()
