import unittest
from unittest.mock import patch
from wallet_keys import resolve_polygon_execution_key

VALID = "0x" + "0" * 63 + "1"

class WalletKeyResolutionTests(unittest.TestCase):
    def test_canonical_key_has_priority(self):
        with patch.dict("os.environ", {"POLYGON_EXECUTION_PRIVATE_KEY": VALID}, clear=True):
            key, source = resolve_polygon_execution_key()
        self.assertEqual(key, VALID)
        self.assertEqual(source, "POLYGON_EXECUTION_PRIVATE_KEY")

    def test_legacy_deployer_alias_is_accepted(self):
        with patch.dict("os.environ", {"DEPLOYER_PRIVATE_KEY": VALID}, clear=True):
            key, source = resolve_polygon_execution_key()
        self.assertEqual(key, VALID)
        self.assertEqual(source, "DEPLOYER_PRIVATE_KEY")

    def test_invalid_canonical_does_not_mask_valid_alias(self):
        with patch.dict("os.environ", {
            "POLYGON_EXECUTION_PRIVATE_KEY": "not-a-key",
            "DEPLOYER_PRIVATE_KEY": VALID,
        }, clear=True):
            key, source = resolve_polygon_execution_key()
        self.assertEqual(key, VALID)
        self.assertEqual(source, "DEPLOYER_PRIVATE_KEY")

    def test_generic_private_key_is_last_resort_alias(self):
        with patch.dict("os.environ", {"PRIVATE_KEY": VALID}, clear=True):
            key, source = resolve_polygon_execution_key()
        self.assertEqual(key, VALID)
        self.assertEqual(source, "PRIVATE_KEY")

    def test_no_key_returns_none_without_exposing_anything(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(resolve_polygon_execution_key(), (None, None))

if __name__ == "__main__":
    unittest.main()
