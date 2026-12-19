import os
import unittest
from unittest.mock import patch

from research_store import ResearchStore


class NeonStorageGuardTests(unittest.TestCase):
    def test_database_only_writes_stop_at_configured_threshold(self):
        store=ResearchStore.__new__(ResearchStore)
        store.database_size_bytes=lambda: 950_000_000
        with patch.dict(os.environ,{"KRATOS_NEON_WRITE_LIMIT_BYTES":"900000000"},clear=False):
            with self.assertRaisesRegex(RuntimeError,"storage safety gate"):
                store.require_neon_storage_headroom("raw artifact")

    def test_database_only_writes_continue_below_threshold(self):
        store=ResearchStore.__new__(ResearchStore)
        store.database_size_bytes=lambda: 850_000_000
        with patch.dict(os.environ,{"KRATOS_NEON_WRITE_LIMIT_BYTES":"900000000"},clear=False):
            store.require_neon_storage_headroom("raw artifact")


if __name__=="__main__":
    unittest.main()
