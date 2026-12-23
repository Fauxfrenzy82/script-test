import unittest
from unittest.mock import patch

from morpho_liquidation import _scan_limits


class MorphoScanLimitTests(unittest.TestCase):
    def test_defaults_bound_market_and_event_work_per_pass(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(_scan_limits(), (100, 1000, 25))

    def test_operator_limits_are_clamped(self):
        with patch.dict("os.environ", {
            "MORPHO_SCAN_MARKET_LIMIT": "2000",
            "MORPHO_SCAN_BORROWERS_PER_MARKET": "0",
            "MORPHO_EVENT_MARKET_LIMIT": "200",
        }, clear=True):
            self.assertEqual(_scan_limits(), (1000, 1, 100))

    def test_invalid_limits_fall_back_to_safe_defaults(self):
        with patch.dict("os.environ", {
            "MORPHO_SCAN_MARKET_LIMIT": "invalid",
            "MORPHO_SCAN_BORROWERS_PER_MARKET": "invalid",
            "MORPHO_EVENT_MARKET_LIMIT": "invalid",
        }, clear=True):
            self.assertEqual(_scan_limits(), (100, 1000, 25))


if __name__ == "__main__":
    unittest.main()
