import os
import unittest
from unittest.mock import patch

from morpho_execution import _best_route_quote


class FakeCall:
    def __init__(self,path): self.path=path
    def _encode_transaction_data(self): return b"quote:"+self.path
    def call(self): return (len(self.path),[],[],1)

class FakeFunctions:
    def quoteExactInput(self,path,amount): return FakeCall(path)

class FakeQuoter:
    functions=FakeFunctions()

class FakeEth:
    def contract(self,**kwargs): raise RuntimeError("multicall unavailable")
class FakeWeb3:
    eth=FakeEth()


class MorphoRouteSearchTests(unittest.TestCase):
    def setUp(self):
        self.token_in="0x"+"11"*20
        self.token_out="0x"+"22"*20
        self.mid_a="0x"+"33"*20
        self.mid_b="0x"+"44"*20

    def test_three_hop_route_is_considered_when_enabled(self):
        env={"MORPHO_ROUTE_THREE_HOP_ENABLED":"true",
             "MORPHO_INTERMEDIATE_TOKENS":self.mid_a+","+self.mid_b,
             "MORPHO_THREE_HOP_INTERMEDIATES":self.mid_a+","+self.mid_b}
        with patch.dict(os.environ,env,clear=False):
            amount,path,fees,gas,tokens=_best_route_quote(FakeWeb3(),FakeQuoter(),self.token_in,self.token_out,100)
        self.assertEqual(len(fees),3)
        self.assertEqual(len(tokens),4)
        self.assertEqual(len(path),89)

    def test_gas_conversion_can_bound_route_search_to_two_hops(self):
        env={"MORPHO_ROUTE_THREE_HOP_ENABLED":"true",
             "MORPHO_INTERMEDIATE_TOKENS":self.mid_a+","+self.mid_b,
             "MORPHO_THREE_HOP_INTERMEDIATES":self.mid_a+","+self.mid_b}
        with patch.dict(os.environ,env,clear=False):
            amount,path,fees,gas,tokens=_best_route_quote(
                FakeWeb3(),FakeQuoter(),self.token_in,self.token_out,100,allow_three_hop=False
            )
        self.assertEqual(len(fees),2)
        self.assertEqual(len(tokens),3)
        self.assertEqual(len(path),66)


if __name__=="__main__":
    unittest.main()
