import unittest
from decimal import Decimal
from pool_engine import (
    _v2_amount_out, _usd_amount_to_raw, _raw_to_decimal, _gas_cost_usd,
    _word, _address_word, QUOTE_SIZES_USD, V2_FEE_NUMERATOR,
)

class PoolEngineMathTests(unittest.TestCase):
    def setUp(self):
        self.a="0x"+"11"*20
        self.b="0x"+"22"*20

    def test_v2_quote_uses_fee_adjusted_constant_product(self):
        state={"kind":"v2","token0":self.a,"token1":self.b,
               "reserve0":1_000_000,"reserve1":2_000_000}
        out=_v2_amount_out(state,self.a,10_000)
        self.assertEqual(out,19_743)
        self.assertLess(out,20_000)

    def test_v2_quote_is_directional(self):
        state={"kind":"v2","token0":self.a,"token1":self.b,
               "reserve0":1_000_000,"reserve1":2_000_000}
        forward=_v2_amount_out(state,self.a,10_000)
        reverse=_v2_amount_out(state,self.b,20_000)
        self.assertGreater(forward,0)
        self.assertGreater(reverse,0)
        self.assertNotEqual(forward,reverse)

    def test_v2_rejects_foreign_token(self):
        state={"kind":"v2","token0":self.a,"token1":self.b,
               "reserve0":1000,"reserve1":2000}
        with self.assertRaises(ValueError):
            _v2_amount_out(state,"0x"+"33"*20,10)

    def test_decimal_conversion_preserves_micro_amounts(self):
        raw=_usd_amount_to_raw(Decimal("0.50"),Decimal("0.25"),6)
        self.assertEqual(raw,2_000_000)
        self.assertEqual(_raw_to_decimal(raw,6),Decimal("2"))

    def test_gas_cost_is_native_amount_times_native_price(self):
        cost=_gas_cost_usd(330_000,50_000_000_000,Decimal("0.50"))
        self.assertEqual(cost,Decimal("0.00825"))

    def test_abi_words_and_address_padding(self):
        self.assertEqual(len(_word(137)),64)
        self.assertEqual(_address_word(self.a)[-40:],"11"*20)
        self.assertEqual(len(QUOTE_SIZES_USD),7)
        self.assertEqual(QUOTE_SIZES_USD[0],Decimal("0.50"))

if __name__=="__main__":
    unittest.main()
