import unittest
from unittest.mock import patch
from advanced_research import (_p95, _safe_float, _gecko_pool_rows, _campaign_evidence,
    _morpho_market_metrics, _morpho_market_flags, collect_advanced_research)

class AdvancedResearchTests(unittest.TestCase):
    def test_active_advanced_research_is_polygon_only(self):
        class Store:
            def artifact(self,*args,**kwargs): pass
        with patch("advanced_research.collect_morpho_polygon_readiness",return_value={"ok":True}) as polygon:
            with patch("advanced_research.collect_morpho_base_readiness") as base:
                result=collect_advanced_research(Store(),"run")
        polygon.assert_called_once()
        base.assert_not_called()
        self.assertEqual(result["scope"]["chain"],"polygon")
        self.assertFalse(result["scope"]["cross_chain"])
        self.assertTrue(result["base_markets"]["skipped"])
        self.assertTrue(result["cross_chain_0x"]["skipped"])
    def test_percentile_uses_nearest_rank(self):
        self.assertEqual(_p95([1,2,3,4,5]),5)
        self.assertIsNone(_p95([]))

    def test_safe_float_rejects_non_finite(self):
        self.assertIsNone(_safe_float("nan"))
        self.assertIsNone(_safe_float("inf"))
        self.assertEqual(_safe_float("1.25"),1.25)


    def test_morpho_market_flags_reject_implausible_or_illiquid_markets(self):
        metrics={"total_supply_usd_estimate":1_000_000_000_000,
            "market_liquidity_usd_estimate":0.01,"utilization_fraction":0.999,
            "supply_apy_24h_fraction":None}
        flags=_morpho_market_flags(metrics,indexer_block_lag=10,loan_verified=True,collateral_verified=True)
        self.assertIn("supply_value_outlier",flags)
        self.assertIn("low_immediate_liquidity",flags)
        self.assertIn("near_full_utilization",flags)
        self.assertIn("no_24h_apy_history",flags)

    def test_morpho_market_metrics_scale_raw_units_and_keep_apy_fraction(self):
        metrics=_morpho_market_metrics(
            {"total_supply_assets":"2000000000","total_borrow_assets":"1500000000"},
            {"market_liquidity":"500000000"},
            {"supply_apy_averages":{"24h":0.05},"borrow_apy_averages":{"24h":0.08}},
            {"decimals":6,"symbol":"USDC"},{"price":1.0})
        self.assertEqual(metrics["total_supply_usd_estimate"],2000.0)
        self.assertEqual(metrics["market_liquidity_usd_estimate"],500.0)
        self.assertEqual(metrics["utilization_fraction"],0.75)
        self.assertEqual(metrics["supply_apy_24h_fraction"],0.05)

    def test_priceable_reward_campaign_gets_budget_usd_estimate(self):
        campaign={"id":"usdc-campaign","amount":"4989","computeChainId":8453,"distributionChainId":8453,
            "rewardToken":{"address":"0x"+"a"*40,"symbol":"USDC","type":"TOKEN","chainId":8453,"decimals":6,"price":1.0},
            "dailyRewardsBreakdown":[{"avg":0.004989}],
            "params":{"duration":3533,"distributionMethodParameters":{"distributionMethod":"DUTCH_AUCTION","distributionSettings":{}}}}
        row=_campaign_evidence(campaign,8453,"opportunity-1")
        self.assertAlmostEqual(row["budget_usd_estimate"],0.004989)
        self.assertFalse(row["reward_delivery_cross_chain"])
        self.assertTrue(row["reward_token_market_price_available"])
        self.assertAlmostEqual(row["daily_rewards_breakdown"][0]["average_reward_usd_estimate"],0.004989)

    def test_campaign_evidence_keeps_budget_and_apr_units_explicit(self):
        campaign={"id":"campaign-1","campaignId":"0x"+"a"*64,"type":"ERC20LOGPROCESSOR",
            "amount":"3100000000000000000000000000","startTimestamp":100,"endTimestamp":200,
            "computeChainId":8453,"distributionChainId":100,
            "distributionChain":{"name":"Gnosis"},
            "rewardToken":{"address":"0x"+"d"*40,"symbol":"POINT","type":"POINT","chainId":100,"decimals":18},
            "dailyRewardsBreakdown":[{"avg":10,"amount":"10000000000000000000"}],
            "params":{"duration":100,"targetToken":"0x"+"e"*40,"symbolTargetToken":"vUSDC","decimalsTargetToken":6,
                "distributionMethodParameters":{"distributionMethod":"MAX_APR","distributionSettings":{"apr":"0.08"}},
                "whitelist":["0x"+"1"*40],"blacklist":[],"hooks":[]}}
        row=_campaign_evidence(campaign,8453,"opportunity-1")
        self.assertEqual(row["campaign_id"],"campaign-1")
        self.assertEqual(row["duration_seconds"],100)
        self.assertEqual(row["configured_apr_percent"],8.0)
        self.assertEqual(row["budget_raw"],"3100000000000000000000000000")
        self.assertEqual(row["budget_token_units"],3100000000.0)
        self.assertEqual(row["reward_token_address"],"0x"+"d"*40)
        self.assertEqual(row["reward_token_chain_id"],100)
        self.assertEqual(row["whitelist_count"],1)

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
