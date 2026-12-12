import unittest

from reward_execution import _claimable_rows, _resolve_wallet, MERKL_DISTRIBUTOR, POLYGON_CHAIN_ID


WALLET = "0x" + "11" * 20
TOKEN = "0x" + "22" * 20
PROOF = "0x" + "ab" * 32


class RewardExecutionTests(unittest.TestCase):
    def test_merkl_claim_uses_cumulative_amount_not_delta(self):
        rows = _claimable_rows(WALLET, [{
            "token": {"address": TOKEN, "symbol": "USDC", "decimals": 6},
            "amount": "100000000", "claimed": "60000000", "proofs": [PROOF],
        }])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["amount"], 100000000)
        self.assertEqual(rows[0]["newly_claimable_raw"], 40000000)
        self.assertEqual(rows[0]["user"], WALLET)

    def test_unclaimed_without_proof_is_not_executable(self):
        rows = _claimable_rows(WALLET, [{
            "token": {"address": TOKEN, "symbol": "USDC", "decimals": 6},
            "amount": "100", "claimed": "0", "proofs": [],
        }])
        self.assertEqual(rows, [])

    def test_invalid_token_and_proof_are_rejected(self):
        rows = _claimable_rows(WALLET, [
            {"token": {"address": "not-an-address", "decimals": 18},
             "amount": "10", "claimed": "0", "proofs": [PROOF]},
            {"token": {"address": TOKEN, "decimals": 18},
             "amount": "10", "claimed": "0", "proofs": ["0x1234"]},
        ])
        self.assertEqual(rows, [])

    def test_fully_claimed_and_invalid_amounts_are_rejected(self):
        rows = _claimable_rows(WALLET, [
            {"token": {"address": TOKEN, "decimals": 18},
             "amount": "10", "claimed": "10", "proofs": [PROOF]},
            {"token": {"address": TOKEN, "decimals": 18},
             "amount": "bad", "claimed": "0", "proofs": [PROOF]},
        ])
        self.assertEqual(rows, [])

    def test_public_wallet_is_derived_from_private_key_without_configured_address(self):
        key = "0x" + ("0" * 63) + "1"
        wallet, account = _resolve_wallet(key, "")
        self.assertEqual(wallet, "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf")
        self.assertEqual(account.address.lower(), wallet)

    def test_configured_wallet_must_match_private_key(self):
        key = "0x" + ("0" * 63) + "1"
        with self.assertRaises(ValueError):
            _resolve_wallet(key, "0x" + ("11" * 20))

    def test_configured_wallet_can_be_used_for_read_only_mode(self):
        wallet, account = _resolve_wallet("", WALLET)
        self.assertEqual(wallet, WALLET)
        self.assertIsNone(account)

    def test_default_mode_never_broadcasts_even_if_render_flag_is_true(self):
        from unittest.mock import patch
        from reward_execution import run_polygon_merkl_claim
        key = "0x" + ("0" * 63) + "1"
        with patch.dict("os.environ", {
            "POLYGON_EXECUTION_PRIVATE_KEY": key,
            "KRATOS_EXECUTION_ENABLED": "true",
        }, clear=True), patch("reward_execution._wallet_rewards", return_value=[]):
            result = run_polygon_merkl_claim()
        self.assertTrue(result["ok"])
        self.assertFalse(result["broadcast"])
        self.assertEqual(result["status"], "no_verified_polygon_claims")

    def test_polygon_constants(self):
        self.assertEqual(POLYGON_CHAIN_ID, 137)
        self.assertEqual(MERKL_DISTRIBUTOR.lower(), "0x3ef3d8ba38ebe18db133cec108f4d14ce00dd9ae")


if __name__ == "__main__":
    unittest.main()
