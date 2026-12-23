import unittest
from unittest.mock import patch

from execution_policy import (
    MAX_POLYGON_GAS_PRICE_WEI,
    max_gas_price_wei,
    gas_price_within_cap,
)


class PolygonExecutionPolicyTests(unittest.TestCase):
    def test_default_ceiling_is_300_gwei(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(MAX_POLYGON_GAS_PRICE_WEI, 300_000_000_000)
            self.assertEqual(max_gas_price_wei(), 300_000_000_000)

    def test_environment_can_tighten_but_never_raise_the_ceiling(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "200000000000"}, clear=True):
            self.assertEqual(max_gas_price_wei(), 200_000_000_000)
            self.assertTrue(gas_price_within_cap(200_000_000_000))
            self.assertFalse(gas_price_within_cap(200_000_000_001))
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "900000000000"}, clear=True):
            self.assertEqual(max_gas_price_wei(), 300_000_000_000)
            self.assertFalse(gas_price_within_cap(900_000_000_000))

    def test_exact_300_gwei_is_allowed_but_one_wei_over_is_blocked(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(gas_price_within_cap(300_000_000_000))
            self.assertFalse(gas_price_within_cap(300_000_000_001))

    def test_zero_or_negative_fee_quote_is_invalid(self):
        self.assertFalse(gas_price_within_cap(0))
        self.assertFalse(gas_price_within_cap(-1))

    def test_zero_configured_cap_disables_execution(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "0"}, clear=True):
            self.assertEqual(max_gas_price_wei(), 0)
            self.assertFalse(gas_price_within_cap(1))

    def test_invalid_environment_value_falls_back_to_hard_ceiling(self):
        with patch.dict("os.environ", {"MORPHO_MAX_GAS_PRICE_WEI": "not-a-number"}, clear=True):
            self.assertEqual(max_gas_price_wei(), MAX_POLYGON_GAS_PRICE_WEI)


if __name__ == "__main__":
    unittest.main()
