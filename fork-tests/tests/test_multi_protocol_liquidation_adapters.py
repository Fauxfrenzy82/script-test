import unittest
from decimal import Decimal
from web3 import Web3

from aave_liquidation import BORROW_TOPIC as AAVE_BORROW_TOPIC, POOL as AAVE_POOL
from rnt_liquidation import BORROW_TOPIC as RNT_BORROW_TOPIC, POOL as RNT_POOL, DATA_ABI as RNT_DATA_ABI
from compound_v3_liquidation import MARKETS as COMPOUND_MARKETS
from fluid_liquidation import VAULT_FACTORY, VAULT_RESOLVER, LIQUIDATION_RESOLVER
from wepiggy_liquidation import COMPTROLLER as WEPIGGY_COMPTROLLER, COMPTROLLER_ABI as WEPIGGY_ABI, BORROW_TOPIC as WEPIGGY_BORROW_TOPIC, CTOKEN_ABI as WEPIGGY_CTOKEN_ABI, MAX_MARKETS as WEPIGGY_MAX_MARKETS
from cream_liquidation import COMPTROLLER as CREAM_COMPTROLLER, BORROW_TOPIC as CREAM_BORROW_TOPIC
from unitus_liquidation import MARKET_ADDRESSES as UNITUS_MARKETS, BORROW_TOPIC as UNITUS_BORROW_TOPIC, ITOKEN_ABI as UNITUS_ITOKEN_ABI, CONTROLLER_ABI as UNITUS_CONTROLLER_ABI, _decode_borrower as decode_unitus_borrower, _oracle_price_usd as unitus_oracle_price_usd, _amount_value_usd as unitus_amount_value_usd
from impermax_liquidation import ROUTER as IMPERMAX_ROUTER, FACTORY_EXPECTED as IMPERMAX_FACTORY, BORROW_TOPIC as IMPERMAX_BORROW_TOPIC, BORROWABLE_ABI as IMPERMAX_BORROWABLE_ABI, COLLATERAL_ABI as IMPERMAX_COLLATERAL_ABI, _lp_price_from_twap as impermax_lp_price_from_twap
from protocol_catalog import VERIFIED_BORROWER_ADAPTERS, PROTOCOL_PROFILES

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

    def test_wepiggy_uses_published_polygon_comptroller_and_compound_v2_borrow_event(self):
        self.assertEqual(WEPIGGY_COMPTROLLER, Web3.to_checksum_address(WEPIGGY_COMPTROLLER))
        self.assertEqual(WEPIGGY_BORROW_TOPIC, Web3.to_hex(Web3.keccak(text="Borrow(address,uint256,uint256,uint256)")))
        self.assertLessEqual(WEPIGGY_MAX_MARKETS, 100)

    def test_wepiggy_adapter_checks_market_membership_before_counting_collateral(self):
        self.assertTrue(any(x.get("name") == "checkMembership" for x in WEPIGGY_ABI))
        self.assertTrue(any(x.get("name") == "exchangeRateStored" for x in WEPIGGY_CTOKEN_ABI))

    def test_cream_uses_official_polygon_comptroller_and_compound_v2_event(self):
        self.assertEqual(CREAM_COMPTROLLER, Web3.to_checksum_address(CREAM_COMPTROLLER))
        self.assertEqual(CREAM_BORROW_TOPIC, WEPIGGY_BORROW_TOPIC)

    def test_unitus_market_registry_is_pinned_to_verified_polygon_borrow_markets(self):
        self.assertEqual(len(UNITUS_MARKETS), 11)
        self.assertEqual(len(set(UNITUS_MARKETS)), 11)
        self.assertTrue(all(Web3.to_checksum_address(x) == x for x in UNITUS_MARKETS))
        self.assertEqual(UNITUS_BORROW_TOPIC, "0x2dd79f4fccfd18c360ce7f9132f3621bf05eee18f995224badb32d17f172df73")
        self.assertTrue(any(x.get("name") == "controller" for x in UNITUS_ITOKEN_ABI))
        self.assertTrue(any(x.get("name") == "getAlliTokens" for x in UNITUS_CONTROLLER_ABI))
        self.assertTrue(any(x.get("name") == "calcAccountEquity" for x in UNITUS_CONTROLLER_ABI))

    def test_unitus_nonindexed_borrow_event_decodes_borrower_from_data(self):
        borrower = Web3.to_checksum_address("0x1234567890123456789012345678901234567890")
        data = "0x" + ("0" * 24) + borrower[2:].lower() + ("0" * 64 * 4)
        self.assertEqual(decode_unitus_borrower({"data": data}), borrower)
        self.assertTrue(all(not item["indexed"] for item in next(x for x in UNITUS_ITOKEN_ABI if x.get("name") == "Borrow")["inputs"]))

    def test_unitus_oracle_prices_are_normalized_for_underlying_decimals(self):
        self.assertEqual(unitus_oracle_price_usd(10**30, 6), Decimal("1"))
        self.assertEqual(unitus_oracle_price_usd(10**18, 18), Decimal("1"))
        self.assertEqual(unitus_amount_value_usd(10**6, 10**30), Decimal("1"))

    def test_impermax_v2_router_factory_and_borrowable_event_abi(self):
        self.assertEqual(IMPERMAX_ROUTER, Web3.to_checksum_address(IMPERMAX_ROUTER))
        self.assertEqual(IMPERMAX_FACTORY, Web3.to_checksum_address(IMPERMAX_FACTORY))
        event = next(x for x in IMPERMAX_BORROWABLE_ABI if x.get("name") == "Borrow")
        self.assertEqual([i["indexed"] for i in event["inputs"][:3]], [True, True, True])
        self.assertTrue(any(x.get("name") == "accountLiquidity" for x in IMPERMAX_COLLATERAL_ABI))
        self.assertTrue(any(x.get("name") == "getPrices" for x in IMPERMAX_COLLATERAL_ABI))

    def test_impermax_lp_price_uses_underlying_and_lp_decimals(self):
        self.assertEqual(impermax_lp_price_from_twap(Decimal("1"), 6, 18, 5 * 10**29), Decimal("2"))

    def test_compound_blue_uses_shared_morpho_market_coverage(self):
        self.assertEqual(VERIFIED_BORROWER_ADAPTERS["Compound Blue"], "shared_morpho_blue")
        self.assertEqual(PROTOCOL_PROFILES["Compound Blue"]["family"], "morpho_vault_frontend")

if __name__ == "__main__":
    unittest.main()
