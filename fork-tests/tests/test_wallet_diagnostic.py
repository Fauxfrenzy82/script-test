import unittest
from unittest.mock import patch

from wallet_diagnostic import _claimable_summary, _wallet_from_key


class WalletDiagnosticTests(unittest.TestCase):
    def test_derives_public_address_without_configured_reward_address(self):
        key = "0x" + ("0" * 63) + "1"
        self.assertEqual(_wallet_from_key(key).lower(),
                         "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf")

    def test_missing_key_fails_closed(self):
        with self.assertRaises(ValueError):
            _wallet_from_key("")

    def test_merkl_delta_is_not_cumulative_amount(self):
        rows = _claimable_summary([{
            "token": {"address": "0x" + "22" * 20, "symbol": "USDC", "decimals": 6},
            "amount": "100000000", "claimed": "60000000", "proofs": ["0x" + "ab" * 32],
        }])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["claimable_raw"], "40000000")
        self.assertEqual(rows[0]["claimability"], "amount_delta_and_proof_present")

    def test_missing_proof_is_not_claimable(self):
        rows = _claimable_summary([{
            "token": {"address": "0x" + "22" * 20, "symbol": "USDC", "decimals": 6},
            "amount": "100", "claimed": "0", "proofs": [],
        }])
        self.assertEqual(rows[0]["claimability"], "amount_delta_but_proof_missing")


if __name__ == "__main__":
    unittest.main()
