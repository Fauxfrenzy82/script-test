import os
import unittest
from unittest.mock import patch

from morpho_execution import _best_quickswap_v2_route


class FakeQuoteCall:
    def __init__(self, amount, path):
        self.amount = amount
        self.path = path

    def _encode_transaction_data(self):
        return b"quote:" + b"".join(bytes.fromhex(x[2:]) for x in self.path)

    def call(self):
        # Prefer paths with more hops so the helper must compare all routes.
        return [self.amount] + [self.amount + 10 * i for i in range(1, len(self.path))]


class FakeRouterFunctions:
    def getAmountsOut(self, amount, path):
        return FakeQuoteCall(amount, path)


class FakeRouter:
    functions = FakeRouterFunctions()


class FakeEth:
    def contract(self, **kwargs):
        # Multicall is intentionally unavailable; exercise the direct-call fallback.
        return FakeRouter()


class FakeWeb3:
    eth = FakeEth()


class QuickSwapV2RouteTests(unittest.TestCase):
    def test_discovers_best_direct_two_and_three_hop_route(self):
        token_in = "0x" + "11" * 20
        token_out = "0x" + "22" * 20
        mid_a = "0x" + "33" * 20
        mid_b = "0x" + "44" * 20
        env = {"MORPHO_INTERMEDIATE_TOKENS": mid_a + "," + mid_b}
        with patch.dict(os.environ, env, clear=False):
            amount_out, packed_path, gas_estimate, tokens = _best_quickswap_v2_route(
                FakeWeb3(), token_in, token_out, 100
            )
        self.assertEqual(amount_out, 130)
        self.assertEqual(len(tokens), 4)
        self.assertEqual(len(packed_path), 80)
        self.assertIsNone(gas_estimate)

    def test_rejects_identical_route_endpoints(self):
        token = "0x" + "11" * 20
        with self.assertRaises(RuntimeError):
            _best_quickswap_v2_route(FakeWeb3(), token, token, 100)


if __name__ == "__main__":
    unittest.main()
