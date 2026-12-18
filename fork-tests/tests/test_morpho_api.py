import unittest

from advanced_research import _morpho_market_list_page


class MorphoMarketPageTests(unittest.TestCase):
    def test_nested_market_page_preserves_cursor(self):
        markets, cursor = _morpho_market_list_page({
            "data": {
                "markets": [{"market_id": "0xmarket"}],
                "cursor": "next-page"
            }
        })
        self.assertEqual([m["market_id"] for m in markets], ["0xmarket"])
        self.assertEqual(cursor, "next-page")

    def test_direct_data_array_uses_outer_cursor(self):
        markets, cursor = _morpho_market_list_page({
            "data": [{"market_id": "0xmarket"}],
            "cursor": "outer-cursor"
        })
        self.assertEqual(len(markets), 1)
        self.assertEqual(cursor, "outer-cursor")

    def test_filters_non_object_market_rows(self):
        markets, cursor = _morpho_market_list_page({
            "data": {"markets": [{"market_id": "0xmarket"}, None, "invalid"]}
        })
        self.assertEqual(len(markets), 1)
        self.assertIsNone(cursor)


if __name__ == "__main__":
    unittest.main()
