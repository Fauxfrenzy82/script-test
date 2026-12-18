import os
import unittest
from unittest.mock import patch
from private_tx import private_submission_status

class PrivateTransactionGuardTests(unittest.TestCase):
    def test_missing_private_endpoint_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(private_submission_status()["ok"])
            self.assertFalse(private_submission_status()["configured"])

    def test_submission_only_endpoint_uses_explicit_polygon_chain_declaration(self):
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example","POLYGON_PRIVATE_TX_CHAIN_ID":"137"}, clear=True):
            result=private_submission_status()
            self.assertTrue(result["ok"])
            self.assertEqual(result["chain_id"],137)
            self.assertIn("submission-only",result["verification"])

    def test_wrong_declared_chain_fails_closed(self):
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example","POLYGON_PRIVATE_TX_CHAIN_ID":"1"}, clear=True):
            self.assertFalse(private_submission_status()["ok"])

if __name__=="__main__":
    unittest.main()
