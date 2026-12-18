import unittest
from web3 import Web3
from aave_liquidation import _borrowers_from_logs, BORROW_TOPIC, POLYGON_START_BLOCK, POOL, DATA_PROVIDER, ORACLE, POLYGON_RPC_FALLBACKS

class AaveDiscoveryTests(unittest.TestCase):
    def test_polygon_protocol_addresses_are_valid(self):
        self.assertEqual(Web3.to_checksum_address(POOL), POOL)
        self.assertEqual(Web3.to_checksum_address(DATA_PROVIDER), DATA_PROVIDER)
        self.assertEqual(Web3.to_checksum_address(ORACLE), ORACLE)
        self.assertGreater(POLYGON_START_BLOCK, 20_000_000)

    def test_archive_rpc_fallbacks_include_free_archive_capable_endpoint(self):
        self.assertIn("https://rpc-polygon.blockmachine.io", POLYGON_RPC_FALLBACKS)
        self.assertIn("https://rpcfree.com/polygon-rpc", POLYGON_RPC_FALLBACKS)

    def test_borrow_log_extracts_on_behalf_of_not_user(self):
        borrower="0x"+"12"*20
        log={"topics":[BORROW_TOPIC,"0x"+"00"*12+"34"*20,"0x"+"00"*12+borrower[2:],"0x"+"00"*32]}
        self.assertEqual(_borrowers_from_logs([log]),{Web3.to_checksum_address(borrower)})

    def test_malformed_borrow_logs_are_ignored(self):
        self.assertEqual(_borrowers_from_logs([{"topics":[]},{"topics":["0x01","0x02"]}]),set())

if __name__=="__main__":
    unittest.main()
