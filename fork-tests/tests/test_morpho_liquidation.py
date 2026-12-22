import os
import unittest
from unittest.mock import patch

from morpho_liquidation import _market_identifier, _validate_token_metadata, _select_event_markets, PRIORITY_LIQUIDATION_MARKET_IDS
from morpho_liquidation import _truth, _market_params, CHAIN_ID, MORPHO_POLYGON
from morpho_execution import liquidation_incentive_factor_wad, shares_to_assets_up, seized_assets_for_repay, flash_loan_amount

class MorphoLiquidationTests(unittest.TestCase):
    def test_market_identifier_prefers_morpho_market_id_field(self):
        market_id="0x"+"ab"*32
        self.assertEqual(_market_identifier({"market_id":market_id,"id":"wrong"}),market_id)

    def test_priority_markets_are_always_indexed_before_rotating_markets(self):
        priority_a = "0x" + "aa"*32
        priority_b = "0x" + "bb"*32
        rotating = ["0x" + value*32 for value in ("1","2","3","4","5","6")]
        markets = [{"market_id":value} for value in [*rotating[:2],priority_a,*rotating[2:4],priority_b,*rotating[4:]]]
        priority = {priority_a, priority_b}
        first, next_index = _select_event_markets(markets, 0, 4, priority)
        self.assertEqual([row["market_id"] for row in first[:2]], [priority_a, priority_b])
        self.assertEqual([row["market_id"] for row in first[2:]], rotating[:2])
        second, next_index = _select_event_markets(markets, next_index, 4, priority)
        self.assertEqual([row["market_id"] for row in second[:2]], [priority_a, priority_b])
        self.assertEqual([row["market_id"] for row in second[2:]], rotating[2:4])
        self.assertIn('0x1cfe584af3db05c7f39d60e458a87a8b2f6b5d8c6125631984ec489f1d13553b', PRIORITY_LIQUIDATION_MARKET_IDS))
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

    def test_token_metadata_allows_missing_symbol_with_valid_decimals(self):
        result = _validate_token_metadata({"address":"0x"+"11"*20,"symbol":None,"decimals":18})
        self.assertTrue(result["symbol_present"] is False)
        self.assertEqual(result["metadata_status"],"symbol_unknown")
        self.assertEqual(result["decimals"],18)

    def test_token_metadata_allows_zero_decimal_erc20(self):
        result = _validate_token_metadata({"address":"0x"+"11"*20,"symbol":"UNIT0","decimals":0})
        self.assertTrue(result["symbol_present"])
        self.assertEqual(result["decimals"],0)

    def test_collateral_metadata_can_keep_unknown_decimals_without_guessing(self):
        result = _validate_token_metadata(
            {"address":"0x"+"11"*20,"symbol":None,"decimals":None},
            require_decimals=False,
        )
        self.assertIsNone(result["decimals"])
        self.assertFalse(result["symbol_present"])
        self.assertEqual(result["metadata_status"],"decimals_unknown")

    def test_token_metadata_requires_readable_supported_decimals(self):
        for value in (None,"missing",-1,37):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                _validate_token_metadata({"address":"0x"+"11"*20,"symbol":"TOKEN","decimals":value})

if __name__ == "__main__":
    unittest.main()
