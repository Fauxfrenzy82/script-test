import unittest
from unittest.mock import patch

import runner


class MorphoAdvancedResearchScheduleTests(unittest.TestCase):
    def test_advanced_research_has_a_slow_independent_schedule(self):
        self.assertIn("advanced_research", runner.SCHEDULE)
        self.assertGreaterEqual(runner.SCHEDULE["advanced_research"], 1800)

    def test_cross_dex_opportunity_scanner_is_absent_from_runtime(self):
        self.assertNotIn("opportunities", runner.SCHEDULE)
        self.assertNotIn("opportunities", runner.LAYER_LOCKS)
        self.assertFalse(hasattr(runner,"_opportunity_layer"))

    def test_scheduler_has_no_cross_dex_opportunity_operation(self):
        import inspect
        source = inspect.getsource(runner.scheduler)
        self.assertNotIn("opportunities", source)

    def test_morpho_scanning_runs_only_on_continuous_block_lane(self):
        self.assertNotIn("morpho_liquidations",runner.SCHEDULE)
        self.assertEqual(runner.CONTINUOUS_INTERVALS["morpho_liquidations"],120)
        self.assertIn("morpho_liquidations",runner.LAYER_LOCKS)
        import inspect
        self.assertIn('"morpho_liquidations": _morpho_liquidation_layer',
                      inspect.getsource(runner._continuous_block_received))
        self.assertNotIn('"morpho_liquidations": _morpho_liquidation_layer',
                         inspect.getsource(runner.scheduler))

    def test_morpho_planning_is_decoupled_from_discovery(self):
        import inspect
        self.assertEqual(runner.CONTINUOUS_INTERVALS["morpho_planner"],30)
        self.assertEqual(runner.CONTINUOUS_INTERVALS["morpho_execution"],15)
        self.assertIn("morpho_planner",runner.LAYER_LOCKS)
        scan_source=inspect.getsource(runner._morpho_liquidation_layer)
        planner_source=inspect.getsource(runner._morpho_planner_layer)
        continuous_source=inspect.getsource(runner._continuous_block_received)
        self.assertNotIn("plan_morpho_liquidations",scan_source)
        self.assertIn("plan_morpho_liquidations",planner_source)
        self.assertIn('"morpho_planner": _morpho_planner_layer',continuous_source)
        self.assertNotIn('"morpho_planner": _morpho_planner_layer',inspect.getsource(runner.scheduler))
        self.assertIn('"morpho_planner"',inspect.getsource(runner._scheduled_run))

    def test_beefy_harvest_discovery_is_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch.object(runner, "scan_polygon_beefy_harvests") as scan:
                result = runner._permissionless_harvest_layer("test-run", "polygon")
        scan.assert_not_called()
        self.assertTrue(result["skipped"])
        self.assertEqual(result["status"], "disabled_by_scope")
        self.assertFalse(result["broadcast"])

    def test_routine_scheduler_artifacts_are_sampled_but_failures_are_kept(self):
        runner.ARTIFACT_LAST_WRITTEN.clear()
        with patch.dict("os.environ", {"KRATOS_SUMMARY_ARTIFACT_INTERVAL_SECONDS": "300"}):
            with patch.object(runner.time, "monotonic", side_effect=[400, 450, 701]):
                self.assertTrue(runner._should_write_scheduled_artifact("planner"))
                self.assertFalse(runner._should_write_scheduled_artifact("planner"))
                self.assertTrue(runner._should_write_scheduled_artifact("planner"))
            with patch.object(runner.time, "monotonic", return_value=710):
                self.assertTrue(runner._should_write_scheduled_artifact("planner", force=True))

    def test_aave_liquidation_discovery_has_independent_two_minute_schedule(self):
        self.assertIn("aave_liquidations", runner.SCHEDULE)
        self.assertEqual(runner.SCHEDULE["aave_liquidations"], 300)
        self.assertIn("aave_liquidations", runner.LAYER_LOCKS)

    def test_scheduler_wires_aave_discovery(self):
        import inspect
        self.assertIn('"aave_liquidations": _aave_liquidation_layer', inspect.getsource(runner.scheduler))

    def test_cross_dex_market_discovery_is_absent_from_runtime(self):
        self.assertNotIn("market_discovery", runner.SCHEDULE)
        self.assertNotIn("market_discovery", runner.LAYER_LOCKS)
        self.assertFalse(hasattr(runner,"_market_discovery_layer"))

    def test_scheduler_has_no_cross_dex_market_discovery_operation(self):
        import inspect
        source = inspect.getsource(runner.scheduler)
        self.assertNotIn("market_discovery", source)

    def test_strategy_activation_is_disabled_by_default_and_scheduled(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=True):
            result=runner._strategy_activation_layer("test-run", "polygon")
        self.assertEqual(result["status"], "disabled_by_default")
        self.assertFalse(result["broadcast"])
        self.assertEqual(runner.SCHEDULE["strategy_activation"], 600)
        self.assertIn("strategy_activation", runner.LAYER_LOCKS)

    def test_strategy_activation_uses_contract_deployment_target_keys(self):
        import inspect
        source=inspect.getsource(runner._strategy_activation_layer)
        self.assertIn('("aave","aave","KRATOS_AAVE_AUTO_DEPLOY")',source)
        self.assertNotIn('morpho_arbitrage',source)
        self.assertIn('deployment_readiness(deploy_kind)',source)

    def test_scheduler_wires_guarded_strategy_activation(self):
        import inspect
        source=inspect.getsource(runner.scheduler)
        self.assertIn('"strategy_activation": _strategy_activation_layer',source)

    def test_startup_runs_advanced_research_after_primary_cycle(self):
        calls = []
        def cycle():
            calls.append("cycle")
            return {"status": "completed"}
        def scheduled(layer, operation):
            calls.append(layer)
            return {"ok": True}

        with patch.object(runner, "research_cycle", side_effect=cycle):
            with patch.object(runner, "_scheduled_run", side_effect=scheduled):
                result = runner.startup_research()

        self.assertEqual(calls, ["cycle", "advanced_research"])
        self.assertTrue(result["advanced_research"]["ok"])

    def test_startup_does_not_overlap_an_already_running_cycle(self):
        with patch.object(runner, "research_cycle", return_value={"started": False}):
            with patch.object(runner, "_scheduled_run") as scheduled:
                result = runner.startup_research()
        self.assertFalse(result["started"])
        scheduled.assert_not_called()


if __name__ == "__main__":
    unittest.main()
