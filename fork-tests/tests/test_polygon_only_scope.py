import unittest
from unittest.mock import patch

from collectors import collect_rpc


class FakeStore:
    def __init__(self):
        self.rows = []

    def rpc_observation(self, run_id, row):
        self.rows.append(row)


class PolygonRpcScopeTests(unittest.TestCase):
    def test_only_polygon_rpc_is_probed_even_when_other_networks_are_configured(self):
        store = FakeStore()
        env = {
            "POLYGON_RPC_URL": "https://polygon.example/rpc",
            "MAINNET_RPC_URL": "https://ethereum.example/rpc",
            "ARBITRUM_RPC_URL": "https://arbitrum.example/rpc",
            "BASE_RPC_URL": "https://base.example/rpc",
            "OPTIMISM_RPC_URL": "https://optimism.example/rpc",
        }
        seen = []

        def fake_probe(store, run_id, chain, url, expected_chain_id=None):
            seen.append((chain, url, expected_chain_id))
            return {"chain_key": chain, "success": True, "actual_chain_id": expected_chain_id}

        with patch.dict("os.environ", env, clear=True), patch("collectors.probe_rpc", side_effect=fake_probe):
            result = collect_rpc(store, "run-1")

        self.assertEqual(len(result), 1)
        self.assertEqual(seen, [("polygon", "https://polygon.example/rpc", 137)])
        self.assertEqual(result[0]["chain_key"], "polygon")


if __name__ == "__main__":
    unittest.main()
