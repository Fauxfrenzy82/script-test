import unittest
from market_discovery import normalize_dexpaprika_pools


class DexPaprikaDiscoveryTests(unittest.TestCase):
    def test_parses_pool_tokens_prices_and_activity(self):
        pool = "0x" + "11" * 20
        token_a = "0x" + "22" * 20
        token_b = "0x" + "33" * 20
        payload = {"results": [{
            "id": pool, "dex_id": "quickswap_v3",
            "tokens": [
                {"id": token_a, "symbol": "A", "price_usd": "2.00", "decimals": 18},
                {"id": token_b, "symbol": "B", "price_usd": "1.00", "decimals": 6}
            ],
            "liquidity_usd": 1200, "volume_usd_24h": 900,
            "txns_24h": {"buys": 20, "sells": 15}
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
            "tokens": [{"id": token_a, "symbol": "A"}, {"id": token_b, "symbol": "B"}],
            "price_usd": 4, "price_native": 2,
            "liquidity_usd": 100, "volume_usd_24h": 50, "txns_24h": 4
        }]}
        rows = normalize_dexpaprika_pools(payload, "endpoint", 500, 250, 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payload"]["base_token_price_usd"], 4)
        self.assertEqual(rows[0]["payload"]["quote_token_price_usd"], 2)
        self.assertEqual(rows[0]["status"], "observed")

    def test_rejects_unparseable_pool_records(self):
        with self.assertRaises(ValueError):
            normalize_dexpaprika_pools({"data": []}, "endpoint", 1, 1, 1)


if __name__ == "__main__":
    unittest.main()
