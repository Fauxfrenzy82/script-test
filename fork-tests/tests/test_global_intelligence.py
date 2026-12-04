import unittest
from chain_registry import EVM_CHAINS,NON_EVM_NETWORKS
from gas_intelligence import BENCHMARKS
from capital_intelligence import SECTORS,classify
class GlobalIntelligenceTests(unittest.TestCase):
 def test_unique_chain_ids_and_core_coverage(self):
  ids=[v["id"] for v in EVM_CHAINS.values()];self.assertEqual(len(ids),len(set(ids)))
  for c in ("ethereum","polygon","base","arbitrum","optimism"):self.assertIn(c,EVM_CHAINS)
 def test_non_evm_are_separate_candidates(self):self.assertGreaterEqual(len(NON_EVM_NETWORKS),7)
 def test_benchmarks_are_positive_and_explicit(self):self.assertGreaterEqual(len(BENCHMARKS),12);self.assertTrue(all(isinstance(v,int) and v>0 for v in BENCHMARKS.values()))
 def test_sector_classification(self):
  self.assertEqual(classify("DEX","Uniswap"),"dex_liquidity");self.assertEqual(classify("Lending","Aave"),"lending_credit");self.assertEqual(classify("Real World Assets","Tokenized Treasury"),"real_world_assets");self.assertIsNone(classify("NFT","market"))
if __name__=="__main__":unittest.main()
