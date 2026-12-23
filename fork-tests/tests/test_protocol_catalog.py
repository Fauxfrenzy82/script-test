import unittest

from protocol_catalog import (
    POLYGON_LENDING_PROTOCOLS, DEPRECATED, PROTOCOL_PROFILES,
    VERIFIED_BORROWER_ADAPTERS, _key, _polygon_lending_rows,
)

class PolygonProtocolCatalogTests(unittest.TestCase):
    def test_catalog_meets_fifty_protocol_floor(self):
        self.assertEqual(len(POLYGON_LENDING_PROTOCOLS), 50)
        self.assertEqual(len({_key(x) for x in POLYGON_LENDING_PROTOCOLS}), 50)

    def test_every_target_has_a_protocol_specific_profile(self):
        self.assertTrue(set(POLYGON_LENDING_PROTOCOLS).issubset(set(PROTOCOL_PROFILES)))
        self.assertTrue({"Aave V2", "Aave V3", "Timeswap V1", "Timeswap V2",
                         "RociFi V1", "RociFi V2", "Unitus", "Impermax V2", "Fuji V1",
                         "dForce Lending"}.issubset(set(PROTOCOL_PROFILES)))
        self.assertTrue(all(p["family"] and p["model"] and p["discovery"]
                            for p in PROTOCOL_PROFILES.values()))

    def test_only_existing_partial_adapters_are_scan_enabled(self):
        self.assertEqual(set(VERIFIED_BORROWER_ADAPTERS), {
            "Aave", "wefi", "Aave V2", "Aave V3", "RNT Lend", "Compound V3", "Fluid Lending", "Morpho Blue",
            "WePiggy", "CREAM Lending", "Compound Blue", "Unitus", "Impermax V2"
        })

    def test_deprecated_protocols_are_retained_for_history(self):
        self.assertEqual(len(DEPRECATED), 12)
        self.assertIn("Hundred Finance", DEPRECATED)
        self.assertEqual(PROTOCOL_PROFILES["Hundred Finance"]["family"], "historical_only")
        self.assertTrue(DEPRECATED.issubset(set(POLYGON_LENDING_PROTOCOLS)))
        self.assertTrue(all(PROTOCOL_PROFILES[n]["model"] == "deprecated"
                            for n in DEPRECATED))

    def test_live_polygon_lending_feed_is_filtered_by_chain_and_category(self):
        payload = {
            "a": {"name":"Aave", "category":"Lending", "chains":["Polygon"],
                  "chainTvls":{"Polygon": 100}},
            "b": {"name":"Not lending", "category":"Dexs", "chains":["Polygon"],
                  "chainTvls":{"Polygon": 200}},
            "c": {"name":"Other chain", "category":"Lending", "chains":["Ethereum"],
                  "chainTvls":{"Ethereum": 300}},
        }
        rows = _polygon_lending_rows(payload)
        self.assertEqual(rows, [("Aave", payload["a"])])

if __name__ == "__main__":
    unittest.main()
