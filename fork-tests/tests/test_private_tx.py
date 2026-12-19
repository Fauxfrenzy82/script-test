import os
import unittest
from unittest.mock import patch

from private_tx import private_submission_status, send_polygon_raw_transaction


class FakeEth:
    chain_id=137
    def send_raw_transaction(self, raw):
        return "0xabc"

class FakeWeb3:
    eth=FakeEth()


class PrivateTransactionGuardTests(unittest.TestCase):
    def test_missing_private_endpoint_fails_closed_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            result=private_submission_status()
            self.assertFalse(result["ok"])
            self.assertEqual(result["mode"],"disabled")
            self.assertFalse(result["public_fallback_enabled"])

    def test_public_fallback_requires_explicit_opt_in(self):
        with patch.dict(os.environ, {"KRATOS_ALLOW_PUBLIC_TX_FALLBACK":"true"}, clear=True):
            result=private_submission_status()
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"],"public_fallback")
            self.assertIn("public mempool",result["warning"])

    def test_private_endpoint_requires_explicit_polygon_chain_declaration(self):
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example",
                                     "POLYGON_PRIVATE_TX_CHAIN_ID":"137"}, clear=True):
            result=private_submission_status()
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"],"private")
            self.assertEqual(result["chain_id"],137)

    def test_wrong_private_chain_fails_closed_without_fallback(self):
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example",
                                     "POLYGON_PRIVATE_TX_CHAIN_ID":"1"}, clear=True):
            result=private_submission_status()
            self.assertFalse(result["ok"])
            self.assertEqual(result["mode"],"disabled")

    def test_wrong_private_chain_uses_only_explicitly_enabled_public_fallback(self):
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example",
                                     "POLYGON_PRIVATE_TX_CHAIN_ID":"1",
                                     "KRATOS_ALLOW_PUBLIC_TX_FALLBACK":"true"}, clear=True):
            result=private_submission_status()
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"],"public_fallback")


    def test_ambiguous_private_relay_timeout_returns_hash_for_reconciliation(self):
        expected=b"\\x12"*32
        class PrivateEth:
            chain_id=137
            def send_raw_transaction(self,raw):
                raise TimeoutError("request timed out")
            def get_transaction(self,tx_hash):
                raise LookupError("not propagated yet")
        class PrivateClient:
            eth=PrivateEth()
        class FakePrivateWeb3:
            @staticmethod
            def keccak(raw): return expected
            @staticmethod
            def HTTPProvider(url,request_kwargs=None): return object()
            def __new__(cls,provider): return PrivateClient()
        with patch.dict(os.environ, {"POLYGON_PRIVATE_TX_RPC_URL":"https://private.example",
                                     "POLYGON_PRIVATE_TX_CHAIN_ID":"137",
                                     "KRATOS_ALLOW_PUBLIC_TX_FALLBACK":"false"}, clear=True):
            with patch("private_tx.Web3",FakePrivateWeb3):
                self.assertEqual(send_polygon_raw_transaction(b"signed"),expected)

    def test_public_fallback_requires_web3_and_polygon_chain(self):
        with patch.dict(os.environ, {"KRATOS_ALLOW_PUBLIC_TX_FALLBACK":"true"}, clear=True):
            with self.assertRaises(RuntimeError):
                send_polygon_raw_transaction(b"signed")
            self.assertEqual(send_polygon_raw_transaction(b"signed",FakeWeb3()),"0xabc")


if __name__=="__main__":
    unittest.main()
