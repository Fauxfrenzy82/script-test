import json
import unittest
from unittest.mock import patch

from continuous_scanner import _notification_head, _rpc_http_block_number


class ContinuousScannerTests(unittest.TestCase):
    def test_parses_valid_new_heads_notification(self):
        message = json.dumps({
            "jsonrpc": "2.0",
            "method": "eth_subscription",
            "params": {"subscription": "0x01", "result": {
                "number": "0x5f5e100", "hash": "0x" + "ab" * 32
            }},
        })
        self.assertEqual(_notification_head(message), (100000000, "0x" + "ab" * 32))

    def test_ignores_subscription_ack_and_unrelated_messages(self):
        self.assertIsNone(_notification_head('{"jsonrpc":"2.0","id":1,"result":"0x01"}'))
        self.assertIsNone(_notification_head('{"method":"eth_subscription","params":{"result":{}}}'))
        self.assertIsNone(_notification_head("not-json"))

    def test_http_block_fallback_uses_eth_block_number(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return b'{"jsonrpc":"2.0","id":1,"result":"0x5f5e100"}'
        with patch("continuous_scanner.urllib.request.urlopen", return_value=Response()) as opened:
            number, _ = _rpc_http_block_number("https://polygon-rpc.example")
        self.assertEqual(number, 100000000)
        request = opened.call_args.args[0]
        self.assertEqual(json.loads(request.data)["method"], "eth_blockNumber")


if __name__ == "__main__":
    unittest.main()
