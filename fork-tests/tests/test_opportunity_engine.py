import unittest
from decimal import Decimal
from unittest.mock import patch
from opportunity_engine import _quote_v2, _cycles, _security_grade, _quote_algebra, _rpc_read, _token_prices, _RPC_VALIDATED, _RPC_FAILOVERS, PUBLIC_POLYGON_RPCS, QUICKSWAP_V3_QUOTER, ALGEBRA_QUOTE_SELECTOR


class OpportunityEngineTests(unittest.TestCase):
    def pool(self, address, token0, token1, r0, r1, fee=30):
        return {"address": address, "token0": token0, "token1": token1,
                "reserves0": r0, "reserves1": r1, "fee_bps": fee,
                "quote_type": "constant_product_v2"}

    def test_v2_quote_applies_fee_and_constant_product(self):
        p = self.pool("pool-a", "token-a", "token-b", 1_000_000, 2_000_000)
        out = _quote_v2(p, "token-a", 10_000)
        self.assertGreater(out, 0)
        self.assertLess(out, 20_000)
        self.assertEqual(_quote_v2(p, "token-c", 10_000), 0)

    def test_two_pool_cycle_requires_distinct_pool_contracts(self):
        a = self.pool("pool-a", "token-a", "token-b", 1_000_000, 2_000_000)
        b = self.pool("pool-b", "token-a", "token-b", 1_000_000, 2_100_000)
        cycles = _cycles([a, b], 100)
        self.assertTrue(any(len(hops) == 2 for _, hops in cycles))
        self.assertTrue(all(hops[0][0]["address"] != hops[1][0]["address"]
                            for _, hops in cycles if len(hops) == 2))

    def test_three_pool_triangle_is_discovered(self):
        pools = [
            self.pool("ab", "a", "b", 1_000_000, 1_000_000),
            self.pool("bc", "b", "c", 1_000_000, 1_000_000),
            self.pool("ca", "c", "a", 1_000_000, 1_000_000),
        ]
        cycles = _cycles(pools, 100)
        self.assertTrue(any(len(hops) == 3 for _, hops in cycles))

    def test_quickswap_algebra_quoter_uses_official_selector_and_dynamic_fee(self):
        pool={"quoter":QUICKSWAP_V3_QUOTER}
        amount_out=123456
        dynamic_fee=170
        returned="0x"+format(amount_out,"064x")+format(dynamic_fee,"064x")
        with patch("opportunity_engine._call",return_value=returned) as call:
            result=_quote_algebra("rpc",pool,"0x"+"11"*20,"0x"+"22"*20,999,"0x123")
        self.assertEqual(result[0],amount_out)
        self.assertEqual(result[2]["dynamic_fee_raw"],dynamic_fee)
        self.assertEqual(call.call_args.args[2][:10],ALGEBRA_QUOTE_SELECTOR)
    def test_rpc_reader_fails_over_after_rate_limit(self):
        primary, fallback = PUBLIC_POLYGON_RPCS[:2]
        _RPC_VALIDATED.clear()
        _RPC_FAILOVERS.clear()
        def fake_rpc(url, method, params=None):
            if method == "eth_chainId":
                return "0x89"
            if method == "eth_blockNumber" and url == primary:
                raise RuntimeError("HTTP 429 Too Many Requests")
            if method == "eth_blockNumber" and url == fallback:
                return "0x1234"
            raise AssertionError((url, method))
        with patch("opportunity_engine.rpc", side_effect=fake_rpc):
            result = _rpc_read(primary, "eth_blockNumber")
        self.assertEqual(result, "0x1234")
        self.assertIn(fallback, _RPC_FAILOVERS)
        _RPC_VALIDATED.clear()
        _RPC_FAILOVERS.clear()
    def test_token_price_gate_checks_quote_token_too(self):
        payload={"base_token_address":"0x"+"11"*20,"quote_token_address":"0x"+"22"*20,
          "base_token_price_usd":"2","quote_token_price_usd":"1",
          "cross_source":{"price_usd":"2","quote_price_usd":"4"}}
        self.assertEqual(_token_prices(payload),{})
    def test_token_price_gate_requires_both_independent_prices(self):
        payload={"base_token_address":"0x"+"11"*20,"quote_token_address":"0x"+"22"*20,
          "base_token_price_usd":"2","quote_token_price_usd":"1",
          "cross_source":{"price_usd":"2"}}
        self.assertEqual(_token_prices(payload),{})
    def test_security_unknown_is_not_passed(self):
        result = _security_grade(["0x" + "11" * 20], {})
        self.assertEqual(result["0x" + "11" * 20]["status"], "unknown")

    def test_security_honeypot_or_high_tax_fails(self):
        address = "0x" + "11" * 20
        checks = _security_grade([address], {address: {
            "is_honeypot": "0", "is_blacklisted": "0", "cannot_sell_all": "0",
            "buy_tax": "0.02", "sell_tax": "0.00", "is_open_source": "1"}})
        self.assertEqual(checks[address]["status"], "screen_fail")


if __name__ == "__main__":
    unittest.main()
