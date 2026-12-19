import unittest
from web3 import Web3
from strategy_admin import _select_curated_reserve_assets, _deployment_key

class StrategyAdminTests(unittest.TestCase):
    def test_curated_reserve_filter_excludes_unapproved_symbols(self):
        reserves=[
            ("USDC","0x"+"11"*20),
            ("WETH","0x"+"22"*20),
            ("SHITCOIN","0x"+"33"*20),
            ("USDC.e","0x"+"44"*20),
        ]
        selected=_select_curated_reserve_assets(reserves)
        self.assertEqual(set(selected),{
            Web3.to_checksum_address("0x"+"11"*20),
            Web3.to_checksum_address("0x"+"22"*20),
            Web3.to_checksum_address("0x"+"44"*20),
        })

    def test_strategy_names_map_to_deployment_controller_keys(self):
        self.assertEqual(_deployment_key("aave"),"AAVE")
        self.assertEqual(_deployment_key("morpho"),"MORPHO")
        self.assertNotEqual(_deployment_key("morpho_arbitrage"),"MORPHO_ARB")

    def test_cross_dex_arbitrage_is_not_a_supported_deployment_target(self):
        import contract_deployment
        self.assertNotIn("morpho_arbitrage",contract_deployment.TARGETS)

    def test_empty_reserve_list_produces_no_allowlist(self):
        self.assertEqual(_select_curated_reserve_assets([]),[])

if __name__=="__main__":
    unittest.main()
