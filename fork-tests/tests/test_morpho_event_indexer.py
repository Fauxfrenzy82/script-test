import unittest
from unittest.mock import Mock, patch

import morpho_event_indexer
from morpho_event_indexer import _borrower_from_event


class MorphoEventIndexerTests(unittest.TestCase):
    MARKET = "0x" + "12" * 32

    def test_extracts_position_owner_address(self):
        address="0x"+"12"*20
        self.assertEqual(_borrower_from_event({"position_owner_address":address}),address)

    def test_extracts_liquidation_borrower_address(self):
        address="0x"+"34"*20
        self.assertEqual(_borrower_from_event({"borrower_address":address}),address)

    def test_ignores_malformed_or_missing_addresses(self):
        self.assertIsNone(_borrower_from_event({"position_owner_address":"0x1234"}))
        self.assertIsNone(_borrower_from_event({"caller_address":"0x"+"56"*20}))


    @patch("morpho_event_indexer.requests.get")
    def test_api_request_uses_default_all_event_types(self, get):
        response = Mock()
        response.json.return_value = {"data": [], "cursor": "next"}
        get.return_value = response

        payload = morpho_event_indexer._api_get(self.MARKET, 1000)

        self.assertEqual(payload["cursor"], "next")
        _, kwargs = get.call_args
        self.assertEqual(kwargs["params"], [("limit", 1000)])
        response.raise_for_status.assert_called_once()

    @patch("morpho_event_indexer.requests.get")
    def test_backfill_cursor_is_appended_as_a_query_pair(self, get):
        response = Mock()
        response.json.return_value = {"data": [], "cursor": None}
        get.return_value = response

        morpho_event_indexer._api_get(self.MARKET, 500, "opaque-cursor")

        _, kwargs = get.call_args
        self.assertEqual(kwargs["params"], [
            ("limit", 500),
            ("cursor", "opaque-cursor"),
        ])

    @patch("morpho_event_indexer.requests.get")
    def test_page_limit_is_clamped_to_api_maximum(self, get):
        response = Mock()
        response.json.return_value = {"data": []}
        get.return_value = response

        morpho_event_indexer._api_get(self.MARKET, 5000)

        _, kwargs = get.call_args
        self.assertEqual(kwargs["params"], [("limit", 1000)])


if __name__ == "__main__":
    unittest.main()
