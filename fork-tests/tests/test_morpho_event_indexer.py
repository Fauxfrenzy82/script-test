import unittest

from morpho_event_indexer import _borrower_from_event


class MorphoEventIndexerTests(unittest.TestCase):
    def test_extracts_position_owner_address(self):
        address="0x"+"12"*20
        self.assertEqual(_borrower_from_event({"position_owner_address":address}),address)

    def test_extracts_liquidation_borrower_address(self):
        address="0x"+"34"*20
        self.assertEqual(_borrower_from_event({"borrower_address":address}),address)

    def test_ignores_malformed_or_missing_addresses(self):
        self.assertIsNone(_borrower_from_event({"position_owner_address":"0x1234"}))
        self.assertIsNone(_borrower_from_event({"caller_address":"0x"+"56"*20}))


if __name__ == "__main__":
    unittest.main()
