import unittest
from web3 import Web3
from polygon_rpc import PUBLIC_POLYGON_ARCHIVE_RPCS

from aave_v2_liquidation import (DATA_ABI, POOL_ABI,
    CHAIN_ID, POOL, DATA_PROVIDER, ORACLE, POLYGON_START_BLOCK, BORROW_TOPIC,
    _initial_scan_start,
)

class AaveV2PolygonAdapterTests(unittest.TestCase):
    def test_polygon_v2_deployments_are_configured(self):
        self.assertEqual(CHAIN_ID, 137)
        self.assertEqual(POOL.lower(), "0x8dff5e27ea6b7ac08ebfdf9eb090f32ee9a30fcf")
        self.assertEqual(DATA_PROVIDER.lower(), "0x7551b5d2763519d4e37e8b81929d336de671d46d")
        self.assertEqual(ORACLE.lower(), "0x0229f777b0fab107f9591a41d5f02e4e98db6f2d")
        self.assertGreater(POLYGON_START_BLOCK, 0)

    def test_reserve_liquidity_abi_exposes_available_underlying(self):
        method = next(x for x in DATA_ABI if x.get("name") == "getReserveData")
        self.assertEqual([x["type"] for x in method["outputs"]],
                         ["uint256"] * 9 + ["uint40"])
        tokens = next(x for x in DATA_ABI if x.get("name") == "getReserveTokensAddresses")
        self.assertEqual([x["type"] for x in tokens["outputs"]], ["address"] * 3)

    def test_user_reserve_abi_matches_official_aave_v2_tuple(self):
        method = next(x for x in DATA_ABI if x.get("name") == "getUserReserveData")
        self.assertEqual([x["type"] for x in method["outputs"]],
                         ["uint256"] * 7 + ["uint40", "bool"])

    def test_v2_flashloan_premium_uses_uint256(self):
        method = next(x for x in POOL_ABI if x.get("name") == "FLASHLOAN_PREMIUM_TOTAL")
        self.assertEqual(method["outputs"][0]["type"], "uint256")

    def test_v2_borrow_event_signature_uses_uint256_rate_mode(self):
        expected = Web3.to_hex(Web3.keccak(
            text="Borrow(address,address,address,uint256,uint256,uint256,uint16)"
        ))
        self.assertEqual(BORROW_TOPIC, expected)

    def test_keyless_public_archive_enables_full_history_mode(self):
        start, mode = _initial_scan_start(99_000_000, None, bool(PUBLIC_POLYGON_ARCHIVE_RPCS), 9_000)
        self.assertEqual(start, POLYGON_START_BLOCK)
        self.assertEqual(mode, "full_archive")

    def test_initial_scan_is_bounded_without_archive_rpc(self):
        start, mode = _initial_scan_start(99_000_000, None, False, 9_000)
        self.assertEqual(start, 98_991_001)
        self.assertEqual(mode, "recent_window_then_live")

    def test_cursor_resumes_incrementally(self):
        self.assertEqual(_initial_scan_start(100, 99, False, 9_000), (100, "incremental"))

if __name__ == "__main__":
    unittest.main()
