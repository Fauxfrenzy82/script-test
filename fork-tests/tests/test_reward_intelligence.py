import unittest
from unittest.mock import patch

from reward_intelligence import _address, _campaign_row, _epoch, _num, collect_beefy_rewards, collect_merkl_rewards, value_reward_tokens, _merkl_supported_chains, collect_reward_intelligence
from research_store import DDL


class FakeStore:
    def __init__(self):
        self.rows = []
        self.claim_checks = []
        self.valuations = []
        self.artifacts = []

    def reward_observations(self, run_id, rows):
        self.rows.extend(rows)
        return len(rows)

    def reward_claim_check(self, run_id, row):
        self.claim_checks.append(row)
        return len(self.claim_checks)

    def reward_valuation(self, run_id, row):
        self.valuations.append(row)
        return len(self.valuations)

    def artifact(self, *args):
        self.artifacts.append(args)


class RewardIntelligenceTests(unittest.TestCase):
    def test_merkl_chain_scope_is_fixed_to_polygon_without_chain_discovery(self):
        with patch("reward_intelligence._http_json") as http:
            chains = _merkl_supported_chains()
        self.assertEqual(chains, {"polygon": 137})
        http.assert_not_called()

    def test_reward_intelligence_does_not_invoke_beefy(self):
        store = FakeStore()
        merkl_result = {"ok": True, "valuation": {"ok": True, "priced": 0, "unpriced": 0},
                        "claimability": {}}
        with patch("reward_intelligence.collect_merkl_rewards", return_value=merkl_result), \
             patch("reward_intelligence.collect_beefy_rewards", side_effect=AssertionError("Beefy must be inactive")):
            result = collect_reward_intelligence(store, "run-id")
        self.assertTrue(result["ok"])
        self.assertEqual(result["scope"]["chain"], "polygon")
        self.assertEqual(result["scope"]["reward_source"], "merkl")
        self.assertFalse(result["scope"]["cross_chain"])
        self.assertFalse(result["scope"]["beefy"])

    def test_reward_schema_is_isolated_and_append_only(self):
        sql = " ".join(DDL)
        self.assertIn("CREATE SCHEMA IF NOT EXISTS rewards", sql)
        self.assertIn("rewards.reward_observations", sql)
        self.assertIn("rewards.claim_checks", sql)
        self.assertIn("rewards.valuations", sql)

    def test_wallet_derives_from_execution_key_when_address_variable_is_blank(self):
        from reward_intelligence import _polygon_wallet_address
        key = "0x" + ("0" * 63) + "1"
        with patch.dict("os.environ", {"POLYGON_EXECUTION_PRIVATE_KEY": key}, clear=True):
            wallet, error = _polygon_wallet_address()
        self.assertIsNone(error)
        self.assertEqual(wallet, "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf")

    def test_numeric_address_and_timestamp_normalization(self):
        self.assertEqual(_num("1.25"), 1.25)
        self.assertIsNone(_num("nan"))
        self.assertEqual(_address("0x" + "AB" * 20), "0x" + "ab" * 20)
        self.assertIsNone(_address("not-an-address"))
        self.assertIsNotNone(_epoch(1800000000))
        self.assertIsNone(_epoch(0))

    def test_campaign_records_reward_terms_and_airdrop_classification(self):
        campaign = {
            "id": "campaign-1", "name": "Retroactive Airdrop",
            "amount": "2500000", "startTimestamp": 1800000000,
            "endTimestamp": 1800100000,
            "rewardToken": {"address": "0x" + "11" * 20, "symbol": "USDC", "decimals": 6},
        }
        row = _campaign_row("polygon", "opportunity-1", campaign, 0)
        self.assertEqual(row["reward_kind"], "airdrop_watch")
        self.assertEqual(row["amount_units"], "2.5")
        self.assertEqual(row["reward_token_symbol"], "USDC")
        self.assertEqual(row["eligibility_status"], "unknown")

    def test_beefy_boost_and_bifi_sources_are_collected(self):
        def fake_http(url, timeout=25):
            if url.endswith("/vaults"):
                return [{"id": "polygon-bifi-maxi", "chain": "polygon", "status": "active",
                         "token": "BIFI", "vaultAddress": "0x" + "11" * 20}]
            if "/boosts/polygon" in url:
                return [{"id": "boost-1", "status": "active", "earnedToken": "BIFI",
                         "earnedTokenAddress": "0x" + "22" * 20, "earnedTokenDecimals": 18,
                         "earnContractAddress": "0x" + "33" * 20, "isMooStaked": True}]
            if "/boosts/" in url:
                return []
            if url.endswith("/fees"):
                return {"polygon-bifi-maxi": {"stakers": 0.45}}
            if url.endswith("/bifibuyback"):
                return {"polygon": {"buybackTokenAmount": "2", "buybackUsdAmount": "1.5"}}
            raise AssertionError(url)

        store = FakeStore()
        with patch("reward_intelligence._http_json", side_effect=fake_http):
            result = collect_beefy_rewards(store, "run-id")
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["boosts"], 1)
        self.assertGreaterEqual(result["bifi_records"], 2)
        self.assertTrue(any(row["reward_kind"] == "boost" for row in store.rows))
        self.assertTrue(any(row["reward_kind"] == "bifi_buyback" for row in store.rows))

    def test_claim_meter_prices_only_confirmed_wallet_claims(self):
        token = "0x" + "77" * 20
        rows = [
            {"reward_kind": "campaign", "source": "merkl", "chain_key": "polygon",
             "reward_token_address": "0x" + "55" * 20},
            {"reward_kind": "wallet_reward", "source": "merkl", "chain_key": "polygon",
             "eligibility_status": "record_returned_claimability_unconfirmed",
             "reward_token_address": "0x" + "66" * 20},
            {"reward_kind": "wallet_reward", "source": "merkl", "chain_key": "polygon",
             "eligibility_status": "claimable_confirmed_by_api", "reward_id": "wallet-1",
             "wallet_address": "0x" + "88" * 20, "reward_token_address": token,
             "reward_token_decimals": 6, "amount_raw": "2500000", "reward_token_symbol": "USDC"},
        ]
        store = FakeStore()
        with patch("reward_intelligence._http_json", return_value={
            "coins": {"polygon:" + token: {"price": 1.0, "timestamp": 1800000000, "symbol": "USDC"}}}):
            result = value_reward_tokens(store, "run-id", rows)
        self.assertEqual(result["priced"], 1)
        self.assertEqual(len(store.valuations), 1)
        self.assertEqual(store.valuations[0]["reward_id"], "wallet-1")
        self.assertEqual(store.valuations[0]["gross_usd"], 2.5)
        self.assertIsNone(store.valuations[0]["net_usd"])

    def test_merkl_wallet_rewards_use_cumulative_amount_delta_and_proofs(self):
        wallet = "0x" + "88" * 20
        token = "0x" + "77" * 20
        proof = "0x" + "ab" * 32
        def fake_http(url, timeout=25):
            if "opportunities?" in url:
                return {"data": []}
            if "/users/" in url and "chainId=137" in url:
                return [{"chain": {"id": 137, "name": "Polygon"}, "rewards": [{
                    "campaignId": "campaign-polygon-1",
                    "token": {"address": token, "symbol": "USDC", "decimals": 6},
                    "amount": "5000000", "claimed": "2000000", "pending": "900000",
                    "proofs": [proof],
                }]}]
            if "/users/" in url:
                return []
            if "coins.llama.fi" in url:
                return {"coins": {"polygon:" + token: {
                    "price": 1.0, "timestamp": 1800000000, "symbol": "USDC"}}}
            raise AssertionError(url)
        store = FakeStore()
        with patch.dict("os.environ", {"REWARD_WALLET_ADDRESS": wallet}, clear=True), patch(
            "reward_intelligence._http_json", side_effect=fake_http
        ):
            result = collect_merkl_rewards(store, "run-id")
        self.assertEqual(result["claimability"]["claimable_rewards_confirmed"], 1)
        self.assertEqual(result["claimability"]["wallet_checks_completed"], 1)
        claim = next(row for row in store.rows if row["reward_kind"] == "wallet_reward")
        self.assertEqual(claim["amount_raw"], "3000000")
        self.assertEqual(claim["amount_units"], "3")
        self.assertEqual(claim["eligibility_status"], "claimable_confirmed_by_api")
        self.assertEqual(len(store.claim_checks), 1)

    def test_merkl_campaigns_are_discovered_but_not_counted_as_wallet_claimables(self):
        token = "0x" + "44" * 20
        opportunity = {
            "id": "op-1", "chainId": 137, "apr": 0.1, "tvl": 1000,
            "campaigns": [{"id": "camp-1", "name": "Polygon reward campaign",
                           "amount": "2500000", "rewardToken": {
                               "address": token, "symbol": "USDC", "decimals": 6}}],
        }
        def fake_http(url, timeout=25):
            if "opportunities?" in url and "chainId=137" in url:
                return {"data": [opportunity]}
            if "opportunities?" in url:
                return {"data": []}
            if "coins.llama.fi" in url:
                return {"coins": {"polygon:" + token: {"price": 1.0, "timestamp": 1800000000, "symbol": "USDC"}}}
            raise AssertionError(url)

        store = FakeStore()
        with patch.dict("os.environ", {}, clear=True), patch("reward_intelligence._http_json", side_effect=fake_http):
            result = collect_merkl_rewards(store, "run-id")
        self.assertTrue(result["ok"])
        self.assertEqual(result["opportunities"], 1)
        self.assertEqual(result["campaigns"], 1)
        self.assertTrue(any(row["reward_kind"] == "campaign" for row in store.rows))
        self.assertEqual(result["claimability"]["status"], "wallet_address_required")
        self.assertIsNone(result["claimability"]["claimable_rewards_confirmed"])
        self.assertEqual(len(store.valuations), 0)


if __name__ == "__main__":
    unittest.main()
