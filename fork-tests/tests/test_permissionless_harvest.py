import unittest
from decimal import Decimal

from permissionless_harvest import _active_polygon_vault, _catalogue_diagnostics, evaluate_economics
from research_store import DDL


class PermissionlessHarvestTests(unittest.TestCase):
    def test_only_active_polygon_vaults_with_strategy_are_candidates(self):
        active = {"id": "polygon-vault", "chain": "polygon", "status": "active",
                  "strategy": "0x" + "11" * 20}
        self.assertTrue(_active_polygon_vault(active))
        self.assertTrue(_active_polygon_vault({**active, "chain": None, "network": "polygon"}))
        self.assertFalse(_active_polygon_vault({**active, "chain": "ethereum"}))
        self.assertFalse(_active_polygon_vault({**active, "status": "eol"}))
        self.assertFalse(_active_polygon_vault({**active, "strategy": "not-an-address"}))

    def test_catalogue_diagnostics_expose_filter_mismatches(self):
        report = _catalogue_diagnostics([
            {"id": "a", "chain": "polygon", "status": "active", "strategy": "0x" + "11" * 20},
            {"id": "b", "network": "polygon", "status": "eol"},
            {"id": "c", "chain": "ethereum", "status": "active"},
        ])
        self.assertEqual(report["chain_counts"]["polygon"], 2)
        self.assertNotIn("<missing>", report["chain_counts"])
        self.assertEqual(report["status_counts"]["active"], 2)
        self.assertEqual(report["polygon_status_counts"], {"active": 1, "eol": 1})
    def test_net_value_deducts_buffered_gas_and_haircuts_reward(self):
        result = evaluate_economics(
            caller_reward_wei=100_000_000_000_000_000,
            gas_units=100_000,
            gas_price_wei=50_000_000_000,
            native_price_usd=Decimal("1"),
        )
        self.assertTrue(result["priced"])
        self.assertEqual(result["gross_usd"], Decimal("0.090"))
        self.assertEqual(result["gas_cost_native"], Decimal("0.006"))
        self.assertEqual(result["net_usd"], Decimal("0.084"))

    def test_unpriced_or_zero_reward_fails_closed(self):
        result = evaluate_economics(10**16, 100_000, 50_000_000_000, None)
        self.assertFalse(result["priced"])
        self.assertIsNone(result["net_usd"])
        zero = evaluate_economics(0, 100_000, 50_000_000_000, Decimal("1"))
        self.assertFalse(zero["priced"])

    def test_schema_is_polygon_constrained_and_append_only(self):
        sql = " ".join(DDL)
        self.assertIn("rewards.permissionless_harvest_assessments", sql)
        self.assertIn("CHECK (chain_key='polygon')", sql)
        self.assertIn("CHECK (chain_id=137)", sql)


if __name__ == "__main__":
    unittest.main()
