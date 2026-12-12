import unittest
from decimal import Decimal

from permissionless_harvest import (_active_polygon_vault, _catalogue_diagnostics, _databarn_polygon_inventory, _harvest_on_deposit, _live_polygon_vault_candidates, evaluate_economics)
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

    def test_live_vault_fallback_keeps_only_active_polygon_strategies(self):
        active = {"id": "polygon-live", "chain": "polygon", "status": "active",
                  "strategy": "0x" + "11" * 20}
        retired = {"id": "polygon-old", "chain": "polygon", "status": "eol",
                   "strategy": "0x" + "22" * 20}
        other_chain = {"id": "base-live", "chain": "base", "status": "active",
                       "strategy": "0x" + "33" * 20}
        missing_strategy = {"id": "polygon-no-strategy", "chain": "polygon", "status": "active"}
        self.assertEqual(_live_polygon_vault_candidates(
            [active, retired, other_chain, missing_strategy]), [active])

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
    def test_databarn_inventory_separates_vaults_boosts_eol_and_hod(self):
        strategy = "0x" + "11" * 20
        vault_address = "0x" + "22" * 20
        live = [{
            "id": "polygon-vault", "chain": "polygon", "status": "active",
            "strategy": strategy, "earnContractAddress": vault_address,
        }]
        products = [
            {"productKey": "polygon-vault", "chain": "polygon",
             "productData": {"type": "beefy:vault", "vault": {
                 "id": "polygon-vault", "contract_address": vault_address,
                 "harvestOnDeposit": True, "eol": False}}},
            {"productKey": "polygon-boost", "chain": "polygon",
             "productData": {"type": "beefy:boost", "boost": {"id": "polygon-boost"}}},
            {"productKey": "polygon-old", "chain": "polygon",
             "productData": {"type": "beefy:vault", "dashboardEol": True,
                             "vault": {"id": "polygon-old", "eol": True}}},
            {"productKey": "polygon-gov", "chain": "polygon",
             "productData": {"type": "beefy:gov-vault", "dashboardEol": False,
                             "vault": {"id": "polygon-gov", "eol": False}}},
        ]
        candidates, report = _databarn_polygon_inventory(products, live)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["_databarn_harvest_on_deposit"], True)
        self.assertEqual(report["boost_products"], 1)
        self.assertEqual(report["standard_vault_products"], 2)
        self.assertEqual(report["governance_products"], 1)
        self.assertEqual(report["eol_counts"], {"not_eol": 3, "eol": 1})
        self.assertEqual(report["dashboard_eol_counts"], {"listed": 3, "dashboard_eol": 1})
        self.assertEqual(report["harvest_on_deposit_counts"], {"true": 1})

    def test_harvest_on_deposit_unknown_is_not_false(self):
        self.assertIsNone(_harvest_on_deposit({"productData": {"type": "beefy:vault"}}))
        self.assertFalse(_harvest_on_deposit({"productData": {"vault": {"harvestOnDeposit": False}}}))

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
