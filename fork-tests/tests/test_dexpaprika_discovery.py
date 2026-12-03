import unittest
from unittest.mock import patch
from market_discovery import normalize_dexpaprika_pools, corroborate_with_dexscreener


class DexPaprikaDiscoveryTests(unittest.TestCase):
    def test_parses_pool_tokens_prices_and_activity(self):
        pool = "0x" + "11" * 20
        token_a = "0x" + "22" * 20
        token_b = "0x" + "33" * 20
        payload = {"results": [{
            "id": pool, "dex_id": "quickswap_v3",
            "token_0": token_a, "token_1": token_b,
            "token_0_symbol": "A", "token_1_symbol": "B",
            "price_0_usd": 2.00, "price_1_usd": 1.00,
            "liquidity_usd": 1200, "volume_usd_24h": 900,
            "transactions_24h": 35
        }]}
        rows = normalize_dexpaprika_pools(payload, "https://api.dexpaprika.com/test", 500, 250, 10)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "dexpaprika")
        self.assertEqual(row["status"], "candidate")
        self.assertEqual(row["payload"]["base_token_address"], token_a)
        self.assertEqual(row["payload"]["quote_token_address"], token_b)
        self.assertEqual(row["payload"]["transactions_24h"]["total"], 35)

    def test_derives_quote_usd_from_native_ratio(self):
        pool = "0x" + "11" * 20
        token_a = "0x" + "22" * 20
        token_b = "0x" + "33" * 20
        payload = {"results": [{
            "id": pool, "dex_id": "quickswap",
            "token_0": token_a, "token_1": token_b,
            "price_0_usd": 4, "price_1_usd": 2,
            "liquidity_usd": 100, "volume_usd_24h": 50, "transactions_24h": 4
        }]}
        rows = normalize_dexpaprika_pools(payload, "endpoint", 500, 250, 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payload"]["base_token_price_usd"], 4)
        self.assertEqual(rows[0]["payload"]["quote_token_price_usd"], 2)
        self.assertEqual(rows[0]["status"], "observed")

    def test_missing_dexpaprika_prices_are_completed_from_dexscreener(self):
        pool = "0x" + "11" * 20
        token_a = "0x" + "22" * 20
        token_b = "0x" + "33" * 20
        payload = {"results": [{"id": pool, "dex_id": "quickswap",
            "token_0": token_a, "token_1": token_b,
            "liquidity_usd": 1200, "volume_usd_24h": 900, "transactions_24h": 35}]}
        rows = normalize_dexpaprika_pools(payload, "endpoint", 500, 250, 10)
        pair = {"pairAddress": pool, "baseToken": {"address": token_a},
            "quoteToken": {"address": token_b}, "priceUsd": "2", "priceNative": "2",
            "liquidity": {"usd": 1200}, "volume": {"h24": 900},
            "txns": {"h24": {"buys": 20, "sells": 15}}, "dexId": "quickswap"}
        with patch("market_discovery._get", return_value={"pairs": [pair]}):
            result = corroborate_with_dexscreener(rows)
        self.assertEqual(result["corroborated"], 1)
        self.assertEqual(rows[0]["payload"]["base_token_price_usd"], 2)
        self.assertEqual(rows[0]["payload"]["quote_token_price_usd"], 1)
    def test_reversed_dexscreener_pair_orientation_is_normalized(self):
        pool = "0x" + "11" * 20
        token_a = "0x" + "22" * 20
        token_b = "0x" + "33" * 20
        payload = {"results": [{"id": pool, "dex_id": "quickswap",
            "token_0": token_a, "token_1": token_b, "liquidity_usd": 1200,
            "volume_usd_24h": 900, "transactions_24h": 35}]}
        rows = normalize_dexpaprika_pools(payload, "endpoint", 500, 250, 10)
        pair = {"pairAddress": pool, "baseToken": {"address": token_b},
            "quoteToken": {"address": token_a}, "priceUsd": "1", "priceNative": "0.5",
            "liquidity": {"usd": 1200}, "volume": {"h24": 900},
            "txns": {"h24": {"buys": 20, "sells": 15}}, "dexId": "quickswap"}
        with patch("market_discovery._get", return_value={"pairs": [pair]}):
            result = corroborate_with_dexscreener(rows)
        self.assertEqual(result["corroborated"], 1)
        self.assertEqual(rows[0]["payload"]["base_token_price_usd"], 2)
        self.assertEqual(rows[0]["payload"]["quote_token_price_usd"], 1)
    def test_rejects_unparseable_pool_records(self):
        with self.assertRaises(ValueError):
            normalize_dexpaprika_pools({"data": []}, "endpoint", 1, 1, 1)


if __name__ == "__main__":
    unittest.main()
