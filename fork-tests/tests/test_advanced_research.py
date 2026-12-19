import unittest
from unittest.mock import patch

from advanced_research import collect_advanced_research, collect_morpho_polygon_readiness


class FakeStore:
    def __init__(self): self.artifacts=[]
    def artifact(self,*args): self.artifacts.append(args)


class FakeEth:
    chain_id=137
    block_number=123456
    def get_code(self,address): return b"\x60\x00\x60\x01"

class FakeWeb3:
    eth=FakeEth()


class PolygonMorphoReadinessTests(unittest.TestCase):
    def test_readiness_records_polygon_contract_code_and_block(self):
        store=FakeStore()
        with patch("advanced_research.connect_polygon_web3",return_value=(FakeWeb3(),"https://polygon-rpc")):
            result=collect_morpho_polygon_readiness(store,"run")
        self.assertTrue(result["ok"])
        self.assertEqual(result["chain_id"],137)
        self.assertEqual(result["block_number"],123456)
        self.assertGreater(result["runtime_code_bytes"],0)
        self.assertEqual(len(store.artifacts),1)

    def test_active_advanced_research_is_polygon_only(self):
        store=FakeStore()
        with patch("advanced_research.collect_morpho_polygon_readiness",return_value={"ok":True}) as polygon:
            result=collect_advanced_research(store,"run")
        polygon.assert_called_once_with(store,"run")
        self.assertTrue(result["ok"])
        self.assertEqual(result["scope"]["chain"],"polygon")
        self.assertFalse(result["scope"]["cross_chain"])
        self.assertFalse(result["scope"]["cross_dex"])
        self.assertNotIn("base_markets",result)
        self.assertNotIn("morpho_base",result)
        self.assertEqual(len(store.artifacts),1)

    def test_readiness_failure_is_recorded_without_exposing_exception_text(self):
        store=FakeStore()
        with patch("advanced_research.connect_polygon_web3",side_effect=RuntimeError("secret-token")):
            with patch("advanced_research.redact_secrets",return_value="[REDACTED]"):
                result=collect_morpho_polygon_readiness(store,"run")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"],"[REDACTED]")


if __name__=="__main__":
    unittest.main()
