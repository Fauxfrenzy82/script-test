import unittest
from advanced_research import _p95, _safe_float, _gecko_pool_rows, _campaign_evidence, ZEROX_PAIRS, MORPHO_BLUE_BASE, MORPHO_BLUE_BUNDLES_BASE

class AdvancedResearchTests(unittest.TestCase):
    def test_percentile_uses_nearest_rank(self):
        self.assertEqual(_p95([1,2,3,4,5]),5)
        self.assertIsNone(_p95([]))

    def test_safe_float_rejects_non_finite(self):
        self.assertIsNone(_safe_float("nan"))
        self.assertIsNone(_safe_float("inf"))
        self.assertEqual(_safe_float("1.25"),1.25)

    def test_chain_pair_configuration(self):
        self.assertEqual(ZEROX_PAIRS["base"]["chain_id"],8453)
        self.assertEqual(ZEROX_PAIRS["polygon"]["chain_id"],137)
        self.assertEqual(len(ZEROX_PAIRS["base"]["pairs"]),2)

    def test_current_morpho_base_addresses_are_well_formed(self):
        for address in (MORPHO_BLUE_BASE,MORPHO_BLUE_BUNDLES_BASE):
            self.assertRegex(address,r"^0x[a-fA-F0-9]{40}$")

    def test_campaign_evidence_keeps_budget_and_apr_units_explicit(self):
        campaign={"id":"campaign-1","campaignType":60,"rewardToken":"0x"+"d"*40,
            "targetToken":"0x"+"e"*40,"amount":"1000000","startTimestamp":100,
            "endTimestamp":200,"computeChainId":8453,"distributionChainId":8453,
            "distributionMethodParameters":{"distributionMethod":"MAX_APR","distributionSettings":{"apr":"0.08"}}}
        row=_campaign_evidence(campaign,8453,"opportunity-1")
        self.assertEqual(row["campaign_id"],"campaign-1")
        self.assertEqual(row["duration_seconds"],100)
        self.assertEqual(row["configured_apr_percent"],8.0)
        self.assertEqual(row["budget_raw"],"1000000")

    def test_gecko_pool_normalization(self):
        payload=[{"attributes":{"address":"0x"+"a"*40,"name":"USDC / WETH","reserve_in_usd":"10000",
            "volume_usd":{"h24":"900"},"transactions":{"h24":{"buys":"8","sells":"7"}},
            "base_token_price_usd":"1","quote_token_price_usd":"3000"},
            "relationships":{"dex":{"data":{"id":"aerodrome"}},"base_token":{"data":{"id":"base_0x"+"b"*40}},
            "quote_token":{"data":{"id":"base_0x"+"c"*40}}}}]
        rows=_gecko_pool_rows(payload)
        self.assertEqual(len(rows),1)
        self.assertTrue(rows[0]["candidate"])
        self.assertEqual(rows[0]["transactions"],15)
        self.assertEqual(rows[0]["base_token"],"0x"+"b"*40)

if __name__=="__main__":
    unittest.main()
