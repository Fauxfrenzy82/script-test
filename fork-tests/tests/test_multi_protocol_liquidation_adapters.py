import unittest
from web3 import Web3

from aave_liquidation import BORROW_TOPIC as AAVE_BORROW_TOPIC, POOL as AAVE_POOL
from rnt_liquidation import BORROW_TOPIC as RNT_BORROW_TOPIC, POOL as RNT_POOL, DATA_ABI as RNT_DATA_ABI
from compound_v3_liquidation import MARKETS as COMPOUND_MARKETS
from fluid_liquidation import VAULT_FACTORY, VAULT_RESOLVER, LIQUIDATION_RESOLVER
from wepiggy_liquidation import COMPTROLLER as WEPIGGY_COMPTROLLER, COMPTROLLER_ABI as WEPIGGY_ABI, BORROW_TOPIC as WEPIGGY_BORROW_TOPIC, CTOKEN_ABI as WEPIGGY_CTOKEN_ABI, MAX_MARKETS as WEPIGGY_MAX_MARKETS

class PolygonMultiProtocolAdapterTests(unittest.TestCase):
    def test_rnt_is_a_separate_aave_fork_deployment(self):
        self.assertNotEqual(AAVE_POOL.lower(), RNT_POOL.lower())
        self.assertTrue(RNT_BORROW_TOPIC.startswith("0x"))
        self.assertEqual(RNT_BORROW_TOPIC, AAVE_BORROW_TOPIC)

    def test_rnt_user_reserve_abi_decodes_all_uint_fields_and_collateral_flag(self):
        fn = next(item for item in RNT_DATA_ABI if item.get("name") == "getUserReserveData")
        self.assertEqual([x["type"] for x in fn["outputs"]], ["uint256"] * 7 + ["uint40", "bool"])

    def test_compound_v3_includes_both_polygon_base_markets(self):
        self.assertEqual(set(COMPOUND_MARKETS), {"usdc", "usdt"})
        for address in COMPOUND_MARKETS.values():
            self.assertEqual(Web3.to_checksum_address(address), address)

    def test_fluid_resolver_deployments_are_valid_polygon_addresses(self):
        for address in (VAULT_FACTORY, VAULT_RESOLVER, LIQUIDATION_RESOLVER):
            self.assertEqual(Web3.to_checksum_address(address), address)

if __name__ == "__main__":
    unittest.main()
