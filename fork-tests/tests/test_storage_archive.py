import os
import unittest
from unittest.mock import patch
from storage_archive import EvidenceArchive


class EvidenceArchiveTests(unittest.TestCase):
    def test_archive_is_disabled_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            archive = EvidenceArchive()
            self.assertFalse(archive.enabled)
            self.assertIsNone(archive.client)

    def test_object_key_is_namespaced(self):
        with patch.dict(os.environ, {"OBJECT_STORAGE_PREFIX": "kratos"}, clear=False):
            archive = EvidenceArchive()
            self.assertEqual(archive.key("history/run.jsonl.gz"), "kratos/history/run.jsonl.gz")

    def test_archive_backend_is_configurable(self):
        with patch.dict(os.environ, {"OBJECT_STORAGE_BACKEND": "cloudflare-r2"}, clear=False):
            archive = EvidenceArchive()
            self.assertEqual(archive.backend, "cloudflare-r2")


if __name__ == "__main__":
    unittest.main()
