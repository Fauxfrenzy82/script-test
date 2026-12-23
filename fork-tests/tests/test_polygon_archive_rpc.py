import os
import unittest
from unittest.mock import patch

from polygon_rpc import polygon_rpc_urls, PUBLIC_POLYGON_ARCHIVE_RPCS

class PolygonArchiveRpcTests(unittest.TestCase):
    def test_keyless_archive_endpoint_is_available_only_for_historical_scans(self):
        with patch.dict(os.environ, {"AAVE_ARCHIVE_RPC_URL": ""}, clear=False):
            archive_urls = polygon_rpc_urls(include_archive=True)
            normal_urls = polygon_rpc_urls(include_archive=False)
        self.assertEqual(PUBLIC_POLYGON_ARCHIVE_RPCS,
                         ("https://rpc.solidrpc.io/public/evm/137",))
        self.assertEqual(archive_urls[0], PUBLIC_POLYGON_ARCHIVE_RPCS[0])
        self.assertNotIn(PUBLIC_POLYGON_ARCHIVE_RPCS[0], normal_urls)

    def test_configured_archive_endpoint_keeps_priority(self):
        configured = "https://archive.example.invalid"
        with patch.dict(os.environ, {"AAVE_ARCHIVE_RPC_URL": configured}, clear=False):
            archive_urls = polygon_rpc_urls(include_archive=True)
        self.assertEqual(archive_urls[0], configured)
        self.assertIn(PUBLIC_POLYGON_ARCHIVE_RPCS[0], archive_urls)

if __name__ == "__main__":
    unittest.main()
