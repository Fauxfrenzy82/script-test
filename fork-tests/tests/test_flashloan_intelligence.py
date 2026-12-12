import unittest
from unittest.mock import patch
import os

class FlashloanReadinessTests(unittest.TestCase):
    def test_polygon_morpho_address_is_not_guessed(self):
        from flashloan_intelligence import scan_flashloan_providers
        with patch.dict(os.environ, {"POLYGON_RPC_URL": ""}, clear=True):
            result = scan_flashloan_providers(None, "test", "polygon")
        self.assertEqual(result["status"], "rpc_not_configured")
        self.assertFalse(result["broadcast"])

    def test_non_polygon_scope_is_skipped(self):
        from flashloan_intelligence import scan_flashloan_providers
        result = scan_flashloan_providers(None, "test", "ethereum")
        self.assertEqual(result["status"], "network_not_enabled")
        self.assertEqual(result["providers"], [])

if __name__ == "__main__":
    unittest.main()
