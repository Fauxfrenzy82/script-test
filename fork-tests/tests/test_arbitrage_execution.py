import unittest
from arbitrage_execution import _router, MORPHO, UNISWAP_V3_ROUTER

class ArbitrageExecutionAdapterTests(unittest.TestCase):
    def test_polygon_morpho_address_is_configured(self):
        self.assertEqual(MORPHO.lower(),"0x1bf0c2541f820e775182832f06c0b7fc27a25f67")

    def test_quickswap_v2_router_adapter(self):
        router,venue=_router("quickswap","constant_product_v2")
        self.assertIsNotNone(router)
        self.assertEqual(venue,0)

    def test_sushi_v2_router_adapter(self):
        router,venue=_router("sushiswap","constant_product_v2")
        self.assertIsNotNone(router)
        self.assertEqual(venue,0)

    def test_uniswap_v3_router_adapter(self):
        router,venue=_router("uniswap-v3","uniswap_v3_quoter_v2")
        self.assertEqual(router,UNISWAP_V3_ROUTER)
        self.assertEqual(venue,1)

    def test_algebra_route_is_not_misrepresented_as_uniswap(self):
        router,venue=_router("quickswap-v3-algebra","quickswap_v3_algebra")
        self.assertIsNone(router)
        self.assertIsNone(venue)

if __name__=="__main__":
    unittest.main()
