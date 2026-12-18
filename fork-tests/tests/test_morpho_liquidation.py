import os
import unittest
from unittest.mock import patch

from morpho_liquidation import _truth, _market_params, CHAIN_ID, MORPHO_POLYGON

class MorphoLiquidationTests(unittest.TestCase):
    def test_polygon_constants(self):
        self.assertEqual(CHAIN_ID, 137)
        self.assertEqual(len(MORPHO_POLYGON), 42)

    def test_market_params_normalization(self):
        params = _market_params(("0x"+"1"*40, "0x"+"2"*40, "0x"+"3"*40, "0x"+"4"*40, 860000000000000000))
        self.assertEqual(params[-1], 860000000000000000)
        self.assertEqual(len(params), 5)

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
