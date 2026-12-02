import io, json, unittest
from unittest.mock import patch
from collectors import CHAINS, endpoint_label, rpc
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

if __name__=="__main__": unittest.main()
