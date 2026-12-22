import unittest
from unittest.mock import patch

from execution_policy import (
    MAX_POLYGON_GAS_PRICE_WEI,
    max_gas_price_wei,
    gas_price_within_cap,
)


class PolygonExecutionPolicyTests(unittest.TestCase):
    def test_no_fixed_ceiling_is_the_default(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(max_gas_price_wei(), MAX_POLYGON_GAS_PRICE_WEI)

    def test_legacy_ceiling_environment_variable_is_ignored(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "300000000000"}, clear=True):
            self.assertEqual(max_gas_price_wei(), MAX_POLYGON_GAS_PRICE_WEI)
            self.assertTrue(gas_price_within_cap(900_000_000_000))

    def test_zero_or_negative_fee_quote_is_invalid(self):
        self.assertFalse(gas_price_within_cap(0))
        self.assertFalse(gas_price_within_cap(-1))

    def test_positive_fee_quote_has_no_fixed_ceiling(self):
        self.assertTrue(gas_price_within_cap(300_000_000_000))
        self.assertTrue(gas_price_within_cap(300_000_000_001))
        self.assertTrue(gas_price_within_cap(5_000_000_000_000))

    def test_legacy_invalid_environment_value_is_ignored(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "not-a-number"}, clear=True):
            self.assertEqual(max_gas_price_wei(), MAX_POLYGON_GAS_PRICE_WEI)


if __name__ == "__main__":
    unittest.main()
