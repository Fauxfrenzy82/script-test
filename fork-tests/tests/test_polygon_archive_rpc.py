import os
import unittest
from unittest.mock import patch

from polygon_rpc import polygon_rpc_urls, PUBLIC_POLYGON_ARCHIVE_RPCS

class PolygonArchiveRpcTests(unittest.TestCase):
    def test_no_unverified_keyless_archive_is_advertised(self):
        self.assertEqual(PUBLIC_POLYGON_ARCHIVE_RPCS, ())
        with patch.dict(os.environ, {"AAVE_ARCHIVE_RPC_URL": ""}, clear=False):
            archive_urls = polygon_rpc_urls(include_archive=True)
            normal_urls = polygon_rpc_urls(include_archive=False)
        self.assertEqual(archive_urls, normal_urls)

    def test_configured_archive_endpoint_keeps_priority(self):
        configured = "https://archive.example.invalid"
        with patch.dict(os.environ, {"AAVE_ARCHIVE_RPC_URL": configured}, clear=False):
            archive_urls = polygon_rpc_urls(include_archive=True)
            normal_urls = polygon_rpc_urls(include_archive=False)
        self.assertEqual(archive_urls[0], configured)
        self.assertNotIn(configured, normal_urls)

if __name__ == "__main__":
    unittest.main()
