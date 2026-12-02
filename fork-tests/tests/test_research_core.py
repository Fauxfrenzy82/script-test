import io, json, unittest
from unittest.mock import patch
from collectors import CHAINS, endpoint_label, rpc, collect_beefy_economics
from research_store import DDL

class CollectorTests(unittest.TestCase):
    def test_rpc_endpoint_label_never_exposes_path_tokens(self):
        self.assertEqual(endpoint_label("https://example.invalid/v2/super-secret-token?key=hidden"),"example.invalid")
    def test_chain_registry_uses_expected_evm_chain_ids(self):
        self.assertEqual(CHAINS["ethereum"][1],1)
        self.assertEqual(CHAINS["arbitrum"][1],42161)
        self.assertEqual(CHAINS["base"][1],8453)
        self.assertEqual(CHAINS["optimism"][1],10)
        self.assertEqual(CHAINS["polygon"][1],137)
    def test_rpc_json_response(self):
        payload=json.dumps({"jsonrpc":"2.0","id":1,"result":"0x89"}).encode()
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self,*args): self.close()
        with patch("urllib.request.urlopen",return_value=Response(payload)):
            self.assertEqual(rpc("https://rpc.invalid","eth_chainId"),"0x89")
    def test_schema_contains_append_only_evidence_tables(self):
        sql=" ".join(DDL)
        for table in ("research_runs","rpc_observations","protocol_observations","simulation_results","raw_artifacts","economic_estimates"):
            self.assertIn("CREATE TABLE IF NOT EXISTS "+table,sql)


    def test_historical_price_crosscheck_produces_partial_upper_bound(self):
        class FakeStore:
            def __init__(self):
                self.prices=[]; self.estimate=None; self.artifacts=[]
            def price_observation(self,run_id,row):
                self.prices.append(row); return len(self.prices)
            def economic_estimate(self,run_id,row):
                self.estimate=row; return 77
            def artifact(self,*args):
                self.artifacts.append(args)
        ts=1_800_000_000
        word=lambda n: format(n,"064x")
        chainlink_raw="0x"+word(1)+word(3000*10**8)+word(ts-60)+word(ts-60)+word(1)
        def fake_rpc(url,method,params=None,timeout=15):
            if method=="eth_getBlockByNumber": return {"timestamp":hex(ts)}
            if method=="eth_call" and params[0]["data"]=="0xfeaf968c": return chainlink_raw
            if method=="eth_call" and params[0]["data"]=="0x313ce567": return hex(8)
            raise AssertionError(method)
        fake_price={"coins":{"ethereum:0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2":{
            "price":3000.0,"timestamp":ts,"symbol":"WETH","confidence":0.99}}}
        store=FakeStore()
        with patch("collectors.rpc",side_effect=fake_rpc), patch("collectors.http_json",return_value=fake_price):
            result=collect_beefy_economics(store,"run-id","https://rpc.invalid",123,10**15,10**15)
        self.assertTrue(result["ok"])
        self.assertEqual(result["evidence_grade"],"partial_upper_bound_crosschecked")
        self.assertEqual(store.estimate["source_observation_ids"],[1,2])
        self.assertEqual(store.estimate["net_profit_usd"],0)

if __name__=="__main__": unittest.main()
