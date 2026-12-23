import unittest

from protocol_catalog import (
    POLYGON_LENDING_PROTOCOLS, DEPRECATED, IMPLEMENTED, _key,
)

class PolygonProtocolCatalogTests(unittest.TestCase):
    def test_catalog_meets_fifty_protocol_floor(self):
        self.assertGreaterEqual(len(POLYGON_LENDING_PROTOCOLS), 50)
        self.assertEqual(len({_key(x) for x in POLYGON_LENDING_PROTOCOLS}),
                         len(POLYGON_LENDING_PROTOCOLS))

    def test_existing_adapters_are_not_overstated(self):
        self.assertEqual(set(IMPLEMENTED), {
            "Aave", "RNT Lend", "Compound V3", "Fluid Lending", "Morpho Blue"
        })
        self.assertTrue(all(status == "discovery_partial"
                            for _, status in IMPLEMENTED.values()))

    def test_deprecated_protocols_are_retained_for_history(self):
        self.assertTrue(DEPRECATED.issubset(set(POLYGON_LENDING_PROTOCOLS)))

if __name__ == "__main__":
    unittest.main()
