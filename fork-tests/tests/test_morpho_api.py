import unittest
from unittest.mock import patch

from morpho_liquidation import _markets, _borrowers, _market_identifier


class MorphoPublicApiTests(unittest.TestCase):
    def test_markets_page_filters_non_objects_and_preserves_cursor(self):
        payload={"data":[{"market_id":"0x"+"ab"*32},None,"invalid"],"cursor":"next-page"}
        with patch("morpho_liquidation._api_get",return_value=payload) as api:
            markets,cursor=_markets(100,"previous-page")
        self.assertEqual(len(markets),1)
        self.assertEqual(cursor,"next-page")
        self.assertEqual(api.call_args.args[0],"/v0/blue/markets")
        self.assertEqual(api.call_args.args[1],{"chain_id":137,"limit":100,"sort_by":"lltv_wad","sort_direction":"desc","cursor":"previous-page"})

    def test_borrower_page_preserves_indexed_block_and_cursor(self):
        market_id="0x"+"cd"*32
        payload={"data":[{"user":{"address":"0x"+"11"*20}}],"last_indexed_block":12345,"cursor":"next"}
        with patch("morpho_liquidation._api_get",return_value=payload) as api:
            borrowers,indexed,cursor=_borrowers(market_id,50,"before")
        self.assertEqual(len(borrowers),1)
        self.assertEqual(indexed,12345)
        self.assertEqual(cursor,"next")
        self.assertIn("137%3A"+market_id,api.call_args.args[0].replace(":","%3A"))

    def test_market_identifier_prefers_market_id_field(self):
        market_id="0x"+"ef"*32
        self.assertEqual(_market_identifier({"market_id":market_id,"id":"wrong"}),market_id)

    def test_market_discovery_accepts_lltv_tier_bounds(self):
        with patch("morpho_liquidation._api_get", return_value={"data": [], "cursor": None}) as api:
            _markets(40, None, 700_000_000_000_000_000, 850_000_000_000_000_000)
        self.assertEqual(api.call_args.args[1], {
            "chain_id": 137, "limit": 40, "sort_by": "lltv_wad",
            "sort_direction": "desc", "lltv_wad_gte": "700000000000000000",
            "lltv_wad_lte": "850000000000000000",
        })


if __name__=="__main__":
    unittest.main()
