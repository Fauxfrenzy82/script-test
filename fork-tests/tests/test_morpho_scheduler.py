import unittest
from unittest.mock import patch

import runner


class MorphoAdvancedResearchScheduleTests(unittest.TestCase):
    def test_advanced_research_has_a_slow_independent_schedule(self):
        self.assertIn("advanced_research", runner.SCHEDULE)
        self.assertGreaterEqual(runner.SCHEDULE["advanced_research"], 1800)

    def test_polygon_opportunity_scanner_has_an_independent_two_minute_schedule(self):
        self.assertIn("opportunities", runner.SCHEDULE)
        self.assertEqual(runner.SCHEDULE["opportunities"], 120)
        self.assertIn("opportunities", runner.LAYER_LOCKS)

    def test_scheduler_wires_opportunity_layer(self):
        import inspect
        source = inspect.getsource(runner.scheduler)
        self.assertIn('"opportunities": _opportunity_layer', source)

    def test_aave_liquidation_discovery_has_independent_two_minute_schedule(self):
        self.assertIn("aave_liquidations", runner.SCHEDULE)
        self.assertEqual(runner.SCHEDULE["aave_liquidations"], 300)
        self.assertIn("aave_liquidations", runner.LAYER_LOCKS)

    def test_scheduler_wires_aave_discovery(self):
        import inspect
        self.assertIn('"aave_liquidations": _aave_liquidation_layer', inspect.getsource(runner.scheduler))

    def test_polygon_market_discovery_refresh_has_five_minute_schedule(self):
        self.assertIn("market_discovery", runner.SCHEDULE)
        self.assertEqual(runner.SCHEDULE["market_discovery"], 300)
        self.assertIn("market_discovery", runner.LAYER_LOCKS)

    def test_scheduler_wires_market_discovery_before_opportunity_scanning(self):
        import inspect
        source = inspect.getsource(runner.scheduler)
        self.assertIn('"market_discovery": _market_discovery_layer', source)
        self.assertIn('"opportunities": _opportunity_layer', source)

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
        self.assertIn('("aave","AAVE","KRATOS_AAVE_AUTO_DEPLOY")',source)
        self.assertIn('("morpho_arbitrage","MORPHO_ARB","KRATOS_MORPHO_ARB_AUTO_DEPLOY")',source)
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
