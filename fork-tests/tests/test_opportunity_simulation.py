import inspect
import unittest
from unittest.mock import patch

from opportunity_simulation import _gas_snapshot, _rpc_on_chain, _tx_context
from research_store import DDL, ResearchStore


class OpportunitySimulationTests(unittest.TestCase):
    def test_schema_adds_chain_gas_and_opportunity_simulation_tables(self):
        sql = " ".join(DDL)
        self.assertIn("rewards.chain_gas_observations", sql)
        self.assertIn("rewards.opportunity_simulations", sql)
        self.assertIn("opportunity_simulations_run_reward_uq", sql)

    def test_migration_drops_legacy_unique_constraint_for_retry_attempts(self):
        migration_source = inspect.getsource(ResearchStore.migrate)
        self.assertIn("opportunity_simulations_source_chain_key_reward_kind_reward_key", migration_source)
        self.assertIn("opportunity_simulations_run_reward_uq", migration_source)

    def test_gas_snapshot_uses_live_chain_rpc_values_and_checks_chain_id(self):
        def fake_rpc(url, method, params=None, timeout=12):
            values = {
                "eth_chainId": "0x2105",
                "eth_getBlockByNumber": {"number": "0x123", "hash": "0xabc", "baseFeePerGas": "0x3b9aca00"},
                "eth_gasPrice": "0x77359400",
                "eth_maxPriorityFeePerGas": "0x3b9aca00",
            }
            return values[method]

        cfg = {"id": 8453, "env": "BASE_RPC_URL", "native": "ETH", "rpc": "https://mainnet.base.org"}
        with patch("opportunity_simulation.rpc_url", return_value="https://rpc.example"), patch("opportunity_simulation._rpc", side_effect=fake_rpc):
            result = _gas_snapshot("base", cfg)
        self.assertEqual(result["chain_id"], 8453)
        self.assertEqual(result["gas_price_wei"], str(int("0x77359400", 16)))
        self.assertEqual(result["base_fee_wei"], str(int("0x3b9aca00", 16)))
        self.assertEqual(result["block_number"], 0x123)

    def test_gas_snapshot_fails_over_after_http_block(self):
        def fake_rpc(url, method, params=None, timeout=12):
            if url == "https://blocked.example":
                raise RuntimeError("HTTP 403 Forbidden")
            values = {
                "eth_chainId": "0x2105",
                "eth_getBlockByNumber": {"number": "0x124", "hash": "0xdef", "baseFeePerGas": "0x3b9aca00"},
                "eth_gasPrice": "0x77359400",
                "eth_maxPriorityFeePerGas": "0x3b9aca00",
            }
            return values[method]

        cfg = {"id": 8453, "env": "BASE_RPC_URL", "native": "ETH", "rpc": "https://mainnet.base.org"}
        with patch("opportunity_simulation.rpc_url", return_value="https://blocked.example"), patch("opportunity_simulation._rpc", side_effect=fake_rpc):
            result = _gas_snapshot("base", cfg)
        self.assertEqual(result["endpoint_host"], "mainnet.base.org")
        self.assertEqual(result["status"], "measured")
        self.assertTrue(result["failover_errors"])

    def test_opportunity_reads_reuse_validated_rpc_and_fail_over(self):
        def fake_rpc(url, method, params=None, timeout=12):
            if url == "https://blocked.example":
                raise RuntimeError("HTTP 429 Too Many Requests")
            if method == "eth_chainId":
                return "0x2105"
            if method == "eth_getCode":
                return "0x60006000"
            raise AssertionError(method)

        cfg = {"id": 8453, "env": "BASE_RPC_URL", "native": "ETH", "rpc": "https://mainnet.base.org"}
        with patch("opportunity_simulation.rpc_url", return_value="https://blocked.example"), patch("opportunity_simulation._rpc", side_effect=fake_rpc):
            result = _rpc_on_chain("base", "eth_getCode", ["0x" + "11" * 20, "latest"], "https://blocked.example")
        self.assertEqual(result, "0x60006000")

    def test_gas_snapshot_rejects_wrong_chain(self):
        def fake_rpc(url, method, params=None, timeout=12):
            return "0x1"
        cfg = {"id": 8453, "env": "BASE_RPC_URL", "native": "ETH", "rpc": "https://mainnet.base.org"}
        with patch("opportunity_simulation.rpc_url", return_value="https://rpc.example"), patch("opportunity_simulation._rpc", side_effect=fake_rpc):
            with self.assertRaisesRegex(RuntimeError, "chain ID mismatch"):
                _gas_snapshot("base", cfg)

    def test_transaction_context_requires_source_supplied_from_to_and_calldata(self):
        tx = {"from": "0x" + "11" * 20, "to": "0x" + "22" * 20, "data": "0x12345678", "value": "0"}
        self.assertEqual(_tx_context({"raw": {"transaction": tx}}), {**tx, "value": "0x0"})
        self.assertIsNone(_tx_context({"raw": {"to": tx["to"], "data": tx["data"]}}))
        self.assertIsNone(_tx_context({"raw": {"to": tx["to"], "from": tx["from"], "data": "0x"}}))


if __name__ == "__main__":
    unittest.main()
