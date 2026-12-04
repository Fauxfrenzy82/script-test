import io, json, unittest
from decimal import Decimal
from unittest.mock import patch
from collectors import CHAINS, endpoint_label, rpc, collect_beefy_economics, beefy_config, discover_beefy_fork_target, collect_beefy_catalog
from market_discovery import normalize_pools, verify_pool_contracts, corroborate_with_dexscreener, collect_market_quotes, _dexscreener_fallback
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
    def test_polygon_target_discovery_selects_active_highest_tvl_vault(self):
        class FakeStore:
            def __init__(self): self.artifacts=[]
            def artifact(self,*args): self.artifacts.append(args)
        vaults=[
            {"id":"polygon-small","chain":"polygon","status":"active","earnContractAddress":"0x"+"11"*20,"name":"Small"},
            {"id":"polygon-large","chain":"polygon","status":"active","earnContractAddress":"0x"+"22"*20,"name":"Large"},
            {"id":"ethereum-large","chain":"ethereum","status":"active","earnContractAddress":"0x"+"33"*20,"name":"Wrong chain"}]
        apys={"polygon-small":0.04,"polygon-large":0.08}
        tvls={"polygon-small":100000,"polygon-large":900000}
        with patch.dict("os.environ",{},clear=True), patch("collectors.http_json",side_effect=[vaults,apys,tvls]):
            store=FakeStore()
            result=discover_beefy_fork_target(store,"run-id","polygon")
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"],"vault")
        self.assertEqual(result["vault_id"],"polygon-large")
        self.assertEqual(result["address"],"0x"+"22"*20)
        self.assertEqual(result["selection"],"highest_reported_tvl_active_polygon_vault")
        self.assertEqual(len(store.artifacts),1)


    def test_beefy_catalog_reads_chain_nested_tvl(self):
        class FakeStore:
            def __init__(self): self.rows=[]
            def artifact(self,*args): pass
            def protocol_observations(self,run_id,rows): self.rows.extend(rows); return len(rows)
        vaults=[{"id":"poly-vault","chain":"polygon","status":"active","earnContractAddress":"0x"+"11"*20},
                {"id":"eth-vault","chain":"ethereum","status":"active","earnContractAddress":"0x"+"22"*20}]
        with patch("collectors.http_json",side_effect=[vaults,{"poly-vault":0.1,"eth-vault":0.2},
             {"137":{"poly-vault":123456},"1":{"eth-vault":654321}}]):
            store=FakeStore(); result=collect_beefy_catalog(store,"run-id")
        self.assertTrue(result["ok"])
        by_chain={row["chain_key"]:row for row in store.rows}
        self.assertEqual(by_chain["polygon"]["tvl_usd"],123456)
        self.assertEqual(by_chain["ethereum"]["tvl_usd"],654321)

    def test_beefy_target_discovery_reads_nested_polygon_tvl(self):
        class FakeStore:
            def artifact(self,*args): pass
        vaults=[{"id":"poly-vault","chain":"polygon","status":"active","earnContractAddress":"0x"+"11"*20}]
        with patch.dict("os.environ",{},clear=True), patch("collectors.http_json",side_effect=[vaults,{"poly-vault":0.1},{"137":{"poly-vault":555000}}]):
            result=discover_beefy_fork_target(FakeStore(),"run-id","polygon")
        self.assertEqual(result["kind"],"vault")
        self.assertEqual(result["tvl_usd"],555000)

    def test_gecko_pool_screen_requires_all_three_thresholds(self):
        payload={"data":[{"attributes":{"address":"0x"+"11"*20,"name":"AAA / USDC","reserve_in_usd":"250000",
            "volume_usd":{"h24":"400000"},"transactions":{"h24":{"buys":150,"sells":120}}},
            "relationships":{"dex":{"data":{"id":"quickswap"}}}},
            {"attributes":{"address":"0x"+"22"*20,"reserve_in_usd":"1000","volume_usd":{"h24":"100"},
            "transactions":{"h24":{"buys":1,"sells":1}}}}]}
        rows=normalize_pools(payload,"test",50000,100000,100)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["status"],"candidate")
        self.assertEqual(rows[1]["status"],"observed")
        self.assertTrue(rows[0]["payload"]["screening"]["candidate_is_not_profitability_claim"])


    def test_pool_contract_verification_checks_polygon_chain_and_bytecode(self):
        row={"product_id":"0x"+"11"*20,"contract_address":"0x"+"11"*20,"status":"candidate","tvl_usd":200000,"payload":{}}
        with patch.dict("os.environ",{"POLYGON_RPC_URL":"https://rpc.invalid"}), patch("market_discovery.rpc",side_effect=["0x89","0x6001"]):
            result=verify_pool_contracts([row])
        self.assertEqual(result["verified"],1)
        self.assertEqual(row["payload"]["contract_verification"]["status"],"verified")

    def test_dexscreener_cross_source_corroboration(self):
        address="0x"+"11"*20
        row={"product_id":address,"tvl_usd":100000,"payload":{}}
        payload={"pairs":[{"pairAddress":address,"liquidity":{"usd":110000},"volume":{"h24":200000},
            "priceUsd":"1.0","dexId":"quickswap","url":"https://dexscreener.com/polygon/"+address}]}
        with patch("market_discovery._get",return_value=payload):
            result=corroborate_with_dexscreener([row])
        self.assertEqual(result["matched"],1)
        self.assertEqual(result["corroborated"],1)
        self.assertTrue(row["payload"]["cross_source"]["corroborated"])


    def test_lifi_reference_quote_is_cached_and_records_gas_cost(self):
        address="0x"+"11"*20
        payload={"contract_verification":{"status":"verified"},"cross_source":{"corroborated":True,"price_usd":"1","quote_price_usd":"2500"},
          "base_token_address":"0x"+"22"*20,"quote_token_address":"0x"+"33"*20,
          "base_token_price_usd":"1","quote_token_price_usd":"2500"}
        class Cursor:
            def __init__(self,rows): self.rows=rows
            def fetchall(self): return self.rows
        class Connection:
            def __init__(self): self.calls=0
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def execute(self,*args):
                self.calls+=1
                return Cursor([] if self.calls==1 else [(address,payload,100000)])
        class FakeStore:
            def __init__(self): self.rows=[]; self.conn=Connection()
            def connect(self): return self.conn
            def protocol_observations(self,run_id,rows): self.rows.extend(rows); return len(rows)
            def artifact(self,*args): pass
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self):
                return json.dumps({"tool":"uniswap","transactionRequest":{"to":"0x"+"44"*20},
                  "estimate":{"toAmount":"20000000000000000","toAmountMin":"19900000000000000",
                    "gasCosts":[{"amountUSD":"0.02"}],"feeCosts":[],"priceImpact":"0.001",
                    "executionDuration":5},"includedSteps":[{"tool":"uniswap","action":{"description":"swap"}}]}).encode()
        store=FakeStore()
        with patch.dict("os.environ",{"POLYGON_RPC_URL":"https://rpc.invalid","POOL_QUOTE_NOTIONAL_USD":"50"}), \
             patch("market_discovery.rpc",side_effect=["0x6","0x12"]), \
             patch("market_discovery.urllib.request.urlopen",return_value=Response()):
            result=collect_market_quotes(store,"run-id","polygon")
        self.assertEqual(result["quoted"],1)
        self.assertEqual(store.rows[0]["payload"]["route_quote"]["status"],"quoted")
        self.assertAlmostEqual(store.rows[0]["payload"]["route_quote"]["reference_value_delta_after_costs_usd"],-0.02,places=6)



    def test_lifi_quote_refuses_mismatched_token_usd_reference(self):
        address="0x"+"11"*20
        payload={"contract_verification":{"status":"verified"},
          "cross_source":{"corroborated":True,"price_usd":"1588","quote_price_usd":"67"},
          "base_token_address":"0x"+"22"*20,"quote_token_address":"0x"+"33"*20,
          "base_token_price_usd":"67","quote_token_price_usd":"67"}
        class Cursor:
            def __init__(self,rows): self.rows=rows
            def fetchall(self): return self.rows
        class Connection:
            def __init__(self): self.calls=0
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def execute(self,*args):
                self.calls+=1
                return Cursor([] if self.calls==1 else [(address,payload,100000)])
        class FakeStore:
            def __init__(self): self.rows=[]; self.conn=Connection()
            def connect(self): return self.conn
            def protocol_observations(self,run_id,rows): self.rows.extend(rows); return len(rows)
            def artifact(self,*args): pass
        store=FakeStore()
        with patch.dict("os.environ",{"POLYGON_RPC_URL":"https://rpc.invalid","POOL_QUOTE_NOTIONAL_USD":"0.5"}), \
             patch("market_discovery.urllib.request.urlopen",side_effect=AssertionError("must not quote mismatched price")):
            result=collect_market_quotes(store,"run-id","polygon")
        self.assertEqual(result["attempted"],0)
        self.assertEqual(store.rows[0]["status"],"skipped_price_or_quote")
    def test_dexscreener_fallback_refreshes_last_known_polygon_pools(self):
        address="0x"+"11"*20
        payload={"pool_name":"AAA / USDC","cross_source":{}}
        class Cursor:
            def fetchall(self): return [(address,"quickswap","candidate",Decimal("120000"),payload)]
        class Connection:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def execute(self,*args): return Cursor()
        class FakeStore:
            def __init__(self): self.rows=[]
            def connect(self): return Connection()
            def protocol_observations(self,run_id,rows): self.rows.extend(rows); return len(rows)
        pair={"pairs":[{"pairAddress":address,"liquidity":{"usd":125000},"volume":{"h24":250000},
          "txns":{"h24":{"buys":180,"sells":170}},"dexId":"quickswap"}]}
        store=FakeStore()
        with patch("market_discovery._get",return_value=pair), patch("market_discovery.verify_pool_contracts",return_value={"checked":1,"verified":1,"failed":0,"unavailable":0}):
            result=_dexscreener_fallback(store,"run-id",50000,100000,100)
        self.assertTrue(result["ok"])
        self.assertEqual(store.rows[0]["source"],"dexscreener")
        self.assertEqual(store.rows[0]["status"],"candidate")
        self.assertEqual(store.rows[0]["tvl_usd"],125000)


    def test_polygon_beefy_config_never_falls_back_to_ethereum_strategy(self):
        with patch.dict("os.environ", {"POLYGON_RPC_URL":"https://polygon.invalid","BEEFY_STRATEGY":"0x"+"11"*20}, clear=True):
            cfg=beefy_config("polygon")
        self.assertEqual(cfg["chain_id"],137)
        self.assertEqual(cfg["rpc_url"],"https://polygon.invalid")
        self.assertIsNone(cfg["strategy"])
        self.assertEqual(cfg["gas_token_symbol"],"POL")

    def test_rpc_json_response(self):
        payload=json.dumps({"jsonrpc":"2.0","id":1,"result":"0x89"}).encode()
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self,*args): self.close()
        with patch("urllib.request.urlopen",return_value=Response(payload)):
            self.assertEqual(rpc("https://rpc.invalid","eth_chainId"),"0x89")
    def test_schema_contains_append_only_evidence_tables(self):
        sql=" ".join(DDL)
        for table in ("research_runs","rpc_observations","protocol_observations","simulation_results","raw_artifacts","price_observations","economic_estimates"):
            self.assertIn("CREATE TABLE IF NOT EXISTS "+table,sql)


    def test_polygon_historical_pol_price_is_recorded_as_single_source(self):
        class FakeStore:
            def __init__(self): self.prices=[]; self.estimate=None; self.artifacts=[]
            def price_observation(self,run_id,row): self.prices.append(row); return len(self.prices)
            def economic_estimate(self,run_id,row): self.estimate=row; return 88
            def artifact(self,*args): self.artifacts.append(args)
        ts=1_800_000_000
        key="coingecko:polygon-ecosystem-token"
        reward_address="0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270"
        reward_key="polygon:"+reward_address
        fake_price={"coins":{
            key:{"price":0.25,"timestamp":ts,"symbol":"POL","confidence":0.99},
            reward_key:{"price":0.249,"timestamp":ts,"symbol":"WMATIC","confidence":0.99}}}
        with patch("collectors.rpc",return_value={"timestamp":hex(ts)}), patch("collectors.http_json",return_value=fake_price):
            store=FakeStore()
            result=collect_beefy_economics(store,"run-id","https://polygon.invalid",123,10**18,2*10**18,
                                           30_000_000_000,100_000,"polygon",reward_address,18)
        self.assertTrue(result["ok"])
        self.assertEqual(result["chain_key"],"polygon")
        self.assertEqual(result["evidence_grade"],"partial_upper_bound_crosschecked")
        self.assertEqual(store.estimate["chain_key"],"polygon")
        self.assertEqual(store.estimate["gross_revenue_usd"],Decimal("0.249"))
        self.assertEqual(store.estimate["gas_cost_usd"],Decimal("0.5"))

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
            result=collect_beefy_economics(store,"run-id","https://rpc.invalid",123,10**15,10**15,chain_key="ethereum",reward_token_address="0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",reward_token_decimals=18)
        self.assertTrue(result["ok"])
        self.assertEqual(result["evidence_grade"],"partial_upper_bound_crosschecked")
        self.assertEqual(store.estimate["source_observation_ids"],[1,2])
        self.assertEqual(store.estimate["net_profit_usd"],0)

if __name__=="__main__": unittest.main()
