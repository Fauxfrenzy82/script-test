import os
import unittest
from unittest.mock import patch

from morpho_liquidation import _market_identifier
from morpho_liquidation import _truth, _market_params, CHAIN_ID, MORPHO_POLYGON
from morpho_execution import liquidation_incentive_factor_wad, shares_to_assets_up, seized_assets_for_repay, flash_loan_amount

class MorphoLiquidationTests(unittest.TestCase):
    def test_market_identifier_prefers_morpho_market_id_field(self):
        market_id="0x"+"ab"*32
        self.assertEqual(_market_identifier({"market_id":market_id,"id":"wrong"}),market_id)
    def test_polygon_constants(self):
        self.assertEqual(CHAIN_ID, 137)
        self.assertEqual(len(MORPHO_POLYGON), 42)

    def test_market_params_normalization(self):
        params = _market_params(("0x"+"1"*40, "0x"+"2"*40, "0x"+"3"*40, "0x"+"4"*40, 860000000000000000))
        self.assertEqual(params[-1], 860000000000000000)
        self.assertEqual(len(params), 5)

    def test_morpho_liquidation_incentive_factor(self):
        lif = liquidation_incentive_factor_wad(860000000000000000)
        self.assertGreater(lif, 1040000000000000000)
        self.assertLess(lif, 1050000000000000000)
        self.assertEqual(liquidation_incentive_factor_wad(10**18), 10**18 * 10**18 // (3*10**17 + 7*10**17))

    def test_share_to_assets_rounds_up(self):
        self.assertEqual(shares_to_assets_up(1, 10, 3), 4)
        self.assertEqual(shares_to_assets_up(3, 10, 3), 10)

    def test_seized_assets_uses_oracle_scale(self):
        result = seized_assets_for_repay(100, 1040000000000000000, 10**36)
        self.assertEqual(result, 104)

    def test_morpho_native_flash_loan_uses_exact_repayment_without_buffer(self):
        self.assertEqual(flash_loan_amount(1000000), 1000000)
        with self.assertRaises(ValueError):
            flash_loan_amount(0)

    def test_execution_flag_defaults_off(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(_truth("KRATOS_MORPHO_EXECUTION_ENABLED"))

    def test_execution_flag_requires_explicit_truthy_value(self):
        for value in ("1", "true", "yes", "on"):
            with patch.dict(os.environ, {"KRATOS_MORPHO_EXECUTION_ENABLED": value}, clear=True):
                self.assertTrue(_truth("KRATOS_MORPHO_EXECUTION_ENABLED"))
        for value in ("0", "false", "no", ""):
            with patch.dict(os.environ, {"KRATOS_MORPHO_EXECUTION_ENABLED": value}, clear=True):
                self.assertFalse(_truth("KRATOS_MORPHO_EXECUTION_ENABLED"))

if __name__ == "__main__":
    unittest.main()
