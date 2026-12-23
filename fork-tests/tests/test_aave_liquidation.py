import unittest
from web3 import Web3
from polygon_rpc import PUBLIC_POLYGON_ARCHIVE_RPCS
from aave_liquidation import DATA_ABI, POOL_ABI, _borrowers_from_logs, BORROW_TOPIC, POLYGON_START_BLOCK, POOL, DATA_PROVIDER, ORACLE, POLYGON_RPC_FALLBACKS, _initial_scan_start

class AaveDiscoveryTests(unittest.TestCase):
    def test_polygon_protocol_addresses_are_valid(self):
        self.assertEqual(Web3.to_checksum_address(POOL), POOL)
        self.assertEqual(Web3.to_checksum_address(DATA_PROVIDER), DATA_PROVIDER)
        self.assertEqual(Web3.to_checksum_address(ORACLE), ORACLE)
        self.assertGreater(POLYGON_START_BLOCK, 20_000_000)

    def test_reserve_liquidity_abi_exposes_available_underlying(self):
        method = next(x for x in DATA_ABI if x.get("name") == "getReserveData")
        self.assertEqual([x["type"] for x in method["outputs"]],
                         ["uint256"] * 9 + ["uint40"])
        tokens = next(x for x in DATA_ABI if x.get("name") == "getReserveTokensAddresses")
        self.assertEqual([x["type"] for x in tokens["outputs"]], ["address"] * 3)

    def test_user_reserve_abi_matches_official_aave_tuple(self):
        method = next(x for x in DATA_ABI if x.get("name") == "getUserReserveData")
        self.assertEqual([x["type"] for x in method["outputs"]],
                         ["uint256"] * 7 + ["uint40", "bool"])

    def test_borrow_topic_is_rpc_compatible_hex(self):
        self.assertTrue(BORROW_TOPIC.startswith("0x"))
        self.assertEqual(len(BORROW_TOPIC),66)

    def test_keyless_public_archive_enables_full_history_mode(self):
        start, mode = _initial_scan_start(99_000_000, None, bool(PUBLIC_POLYGON_ARCHIVE_RPCS), 9_000)
        self.assertEqual(start, POLYGON_START_BLOCK)
        self.assertEqual(mode, "full_archive")

    def test_recent_window_mode_avoids_unavailable_archive_history(self):
        start,mode=_initial_scan_start(100000000,None,False,9000)
        self.assertEqual(start,99991001)
        self.assertEqual(mode,"recent_window_then_live")

    def test_archive_mode_starts_at_aave_pool_creation(self):
        start,mode=_initial_scan_start(100000000,None,True,9000)
        self.assertEqual(start,POLYGON_START_BLOCK)
        self.assertEqual(mode,"full_archive")

    def test_incremental_mode_resumes_exactly_after_cursor(self):
        start,mode=_initial_scan_start(100000000,99990000,False,9000)
        self.assertEqual(start,99990001)
        self.assertEqual(mode,"incremental")

    def test_public_rpc_fallbacks_use_current_verified_polygon_endpoints(self):
        self.assertIn("https://polygon-bor-rpc.publicnode.com", POLYGON_RPC_FALLBACKS)
        self.assertIn("https://polygon.drpc.org", POLYGON_RPC_FALLBACKS)
        self.assertIn("https://polygon-rpc.com", POLYGON_RPC_FALLBACKS)
        self.assertIn("https://polygon.llamarpc.com", POLYGON_RPC_FALLBACKS)

    def test_borrow_log_extracts_on_behalf_of_not_user(self):
        borrower="0x"+"12"*20
        log={"topics":[BORROW_TOPIC,"0x"+"00"*12+"34"*20,"0x"+"00"*12+borrower[2:],"0x"+"00"*32]}
        self.assertEqual(_borrowers_from_logs([log]),{Web3.to_checksum_address(borrower)})

    def test_malformed_borrow_logs_are_ignored(self):
        self.assertEqual(_borrowers_from_logs([{"topics":[]},{"topics":["0x01","0x02"]}]),set())

if __name__=="__main__":
    unittest.main()
