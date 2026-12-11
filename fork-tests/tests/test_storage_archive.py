import os
import unittest
from botocore.exceptions import ClientError
from unittest.mock import patch, MagicMock
from storage_archive import EvidenceArchive, StorageBudgetExceeded, _USAGE_CACHE


class EvidenceArchiveTests(unittest.TestCase):
    def setUp(self):
        _USAGE_CACHE.clear()

    def test_archive_is_disabled_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            archive = EvidenceArchive()
            self.assertFalse(archive.enabled)
            self.assertIsNone(archive.client)

    def test_object_key_is_namespaced(self):
        with patch.dict(os.environ, {"OBJECT_STORAGE_PREFIX": "kratos", "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true"}, clear=False):
            archive = EvidenceArchive()
            self.assertEqual(archive.key("history/run.jsonl.gz"), "kratos/history/run.jsonl.gz")

    def test_archive_backend_is_configurable(self):
        with patch.dict(os.environ, {"OBJECT_STORAGE_BACKEND": "cloudflare-r2", "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true"}, clear=False):
            archive = EvidenceArchive()
            self.assertEqual(archive.backend, "cloudflare-r2")

    def test_r2_environment_aliases_are_supported_without_switching_neon(self):
        env = {
            "OBJECT_STORAGE_BACKEND": "neon-object-storage",
            "R2_ACCOUNT_ID": "account123",
            "R2_ACCESS_KEY_ID": "r2-access",
            "R2_SECRET_ACCESS_KEY": "r2-secret",
            "R2_BUCKET": "kratos",
            "R2_REGION": "auto",
        }
        with patch.dict(os.environ, env, clear=True):
            archive = EvidenceArchive()
            self.assertFalse(archive.enabled)
            self.assertEqual(archive.backend, "neon-postgres")

    def test_r2_backend_uses_staged_r2_variables(self):
        env = {
            "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true",
            "OBJECT_STORAGE_BACKEND": "r2",
            "R2_ACCOUNT_ID": "account123",
            "R2_ACCESS_KEY_ID": "r2-access",
            "R2_SECRET_ACCESS_KEY": "r2-secret",
            "R2_BUCKET": "kratos",
        }
        with patch.dict(os.environ, env, clear=True), patch("storage_archive.boto3.client") as client:
            archive = EvidenceArchive()
            self.assertTrue(archive.enabled)
            self.assertEqual(archive.backend, "cloudflare-r2")
            self.assertEqual(archive.bucket, "kratos")
            self.assertEqual(archive.endpoint, "https://account123.r2.cloudflarestorage.com")
            self.assertEqual(client.call_args.kwargs["region_name"], "auto")

    def test_hard_limit_blocks_write_before_put(self):
        env = {
            "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true",
            "OBJECT_STORAGE_BACKEND": "neon-object-storage",
            "OBJECT_STORAGE_ENDPOINT": "https://objects.example",
            "OBJECT_STORAGE_ACCESS_KEY_ID": "access",
            "OBJECT_STORAGE_SECRET_ACCESS_KEY": "secret",
            "OBJECT_STORAGE_BUCKET": "kratos",
            "OBJECT_STORAGE_MAX_BYTES": "10",
        }
        with patch.dict(os.environ, env, clear=True), patch("storage_archive.boto3.client") as factory:
            client = MagicMock()
            client.list_objects_v2.return_value = {
                "Contents": [{"Key": "existing", "Size": 8}], "IsTruncated": False
            }
            client.head_object.side_effect = ClientError({"Error":{"Code":"404"},"ResponseMetadata":{"HTTPStatusCode":404}}, "HeadObject")
            factory.return_value = client
            archive = EvidenceArchive()
            with self.assertRaises(StorageBudgetExceeded):
                archive.put_bytes("new.bin", b"123", "application/octet-stream")
            client.put_object.assert_not_called()

    def test_jsonl_archive_obeys_hard_limit_before_upload(self):
        env = {
            "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true",
            "OBJECT_STORAGE_BACKEND": "neon-object-storage",
            "OBJECT_STORAGE_ENDPOINT": "https://objects.example",
            "OBJECT_STORAGE_ACCESS_KEY_ID": "access",
            "OBJECT_STORAGE_SECRET_ACCESS_KEY": "secret",
            "OBJECT_STORAGE_BUCKET": "kratos",
            "OBJECT_STORAGE_MAX_BYTES": "10",
        }
        with patch.dict(os.environ, env, clear=True), patch("storage_archive.boto3.client") as factory:
            client = MagicMock()
            client.list_objects_v2.return_value = {
                "Contents": [{"Key": "existing", "Size": 8}], "IsTruncated": False
            }
            client.head_object.side_effect = ClientError(
                {"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadObject"
            )
            factory.return_value = client
            archive = EvidenceArchive()
            with self.assertRaises(StorageBudgetExceeded):
                archive.put_jsonl_rows("history/test.jsonl.gz", [{"id": 1}])
            client.upload_fileobj.assert_not_called()

    def test_overwrite_accounts_for_previous_object_size(self):
        env = {
            "KRATOS_ENABLE_EXTERNAL_ARCHIVE": "true",
            "OBJECT_STORAGE_BACKEND": "neon-object-storage",
            "OBJECT_STORAGE_ENDPOINT": "https://objects.example",
            "OBJECT_STORAGE_ACCESS_KEY_ID": "access",
            "OBJECT_STORAGE_SECRET_ACCESS_KEY": "secret",
            "OBJECT_STORAGE_BUCKET": "kratos",
            "OBJECT_STORAGE_MAX_BYTES": "10",
        }
        with patch.dict(os.environ, env, clear=True), patch("storage_archive.boto3.client") as factory:
            client = MagicMock()
            client.list_objects_v2.return_value = {
                "Contents": [{"Key": "kratos/existing.bin", "Size": 8}], "IsTruncated": False
            }
            client.head_object.return_value = {"ContentLength": 8, "Metadata": {}}
            client.put_object.return_value = {}
            client.head_object.side_effect = [
                {"ContentLength": 8, "Metadata": {}},
                {"ContentLength": 10, "Metadata": {"sha256": __import__("hashlib").sha256(b"1234567890").hexdigest()}},
            ]
            factory.return_value = client
            archive = EvidenceArchive()
            result = archive.put_bytes("existing.bin", b"1234567890", "application/octet-stream")
            self.assertEqual(result["stored_bytes"], 10)
            self.assertEqual(archive.usage_status()["used_bytes"], 10)


if __name__ == "__main__":
    unittest.main()
