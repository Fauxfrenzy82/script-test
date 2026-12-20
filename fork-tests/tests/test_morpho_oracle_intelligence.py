import unittest
from morpho_oracle_intelligence import classify_svr, classify_trigger, choose_repayment_candidates, liquidation_incentive_factor

class OracleIntelligenceTests(unittest.TestCase):
    def test_unknown_svr_is_not_mislabelled_open(self):
        result=classify_svr({"feeds":[]},137,set())
        self.assertEqual(result["classification"],"UNKNOWN")
        self.assertIn("do not infer OPEN",result["reason"])

    def test_exact_feed_match_confirms_svr(self):
        feed="0x"+"12"*20
        result=classify_svr({"feeds":[feed]},1,{feed})
        self.assertEqual(result["classification"],"SVR_CONFIRMED")

    def test_trigger_price_and_interest(self):
        old={"oracle_price":1000,"borrowed_assets":100}
        new={"oracle_price":900,"borrowed_assets":103}
        self.assertEqual(classify_trigger(old,new)["cause"],"PRICE_AND_INTEREST")

    def test_interest_only_trigger(self):
        self.assertEqual(classify_trigger({"oracle_price":1000,"borrowed_assets":100},
          {"oracle_price":1000,"borrowed_assets":101})["cause"],"INTEREST_ACCRUAL")

    def test_first_snapshot_needs_baseline(self):
        self.assertEqual(classify_trigger(None,{"oracle_price":1,"borrowed_assets":1})["cause"],"BASELINE_PENDING")

    def test_repay_sizes_are_bounded(self):
        self.assertEqual(choose_repayment_candidates(1000),[100,250,500,750,1000])
        self.assertEqual(choose_repayment_candidates(1000,400),[40,100,200,300,400])

    def test_lltv_incentive_is_positive(self):
        self.assertGreater(liquidation_incentive_factor(860000000000000000),10**18)

if __name__ == "__main__":
    unittest.main()
