"""Read-only RPC and public protocol catalog collectors."""
from __future__ import annotations
import json, os, time, re, hashlib, math, urllib.request
from decimal import Decimal
from datetime import datetime, timezone
from urllib.parse import urlsplit
from datetime import datetime, timezone

CHAINS = {
 "ethereum": ("MAINNET_RPC_URL", 1), "arbitrum": ("ARBITRUM_RPC_URL",42161),
 "base": ("BASE_RPC_URL",8453), "optimism": ("OPTIMISM_RPC_URL",10),
 "polygon": ("POLYGON_RPC_URL",137)
}
def finite_number(value):
    return value if isinstance(value,(int,float)) and math.isfinite(value) else None

def endpoint_label(url):
    try: return urlsplit(url).hostname or "configured-rpc"
    except Exception: return "configured-rpc"

def rpc(url, method, params=None, timeout=15):
    body=json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params or []}).encode()
    req=urllib.request.Request(url,data=body,headers={"Content-Type":"application/json","User-Agent":"script-test-research/1.0"})
    with urllib.request.urlopen(req,timeout=timeout) as response: result=json.loads(response.read().decode())
    if "error" in result: raise RuntimeError(str(result["error"])[:500])
    return result.get("result")

def probe_rpc(store,run_id,chain_key,url,expected_chain_id=None):
    started=time.perf_counter()
    row={"chain_key":chain_key,"expected_chain_id":expected_chain_id,"endpoint_label":endpoint_label(url),"success":False}
    try:
        actual=int(rpc(url,"eth_chainId"),16); block_number=int(rpc(url,"eth_blockNumber"),16)
        gas_price=int(rpc(url,"eth_gasPrice"),16); block=rpc(url,"eth_getBlockByNumber",["latest",False]) or {}
        row.update({"actual_chain_id":actual,"block_number":block_number,"block_hash":block.get("hash"),
          "gas_price_wei":str(gas_price),"base_fee_wei":str(int(block["baseFeePerGas"],16)) if block.get("baseFeePerGas") else None,
          "block_timestamp":datetime.fromtimestamp(int(block["timestamp"],16),timezone.utc) if block.get("timestamp") else None,
          "client_version":rpc(url,"web3_clientVersion"),
          "raw_response":{"chain_id":actual,"block_number":block_number,"gas_price_wei":str(gas_price),
            "base_fee_wei":block.get("baseFeePerGas"),"block_hash":block.get("hash")}})
        row["success"]=(expected_chain_id is None or actual==expected_chain_id)
        if not row["success"]: row["error_message"]=f"chain_id_mismatch expected={expected_chain_id} actual={actual}"
    except Exception as exc:
        row.update({"error_class":type(exc).__name__,"error_message":re.sub(r"https?://\S+","[REDACTED_URL]",str(exc))[:500]})
    row["latency_ms"]=round((time.perf_counter()-started)*1000,2)
    store.rpc_observation(run_id,row)
    return row

def collect_rpc(store,run_id):
    seen=set(); results=[]
    for chain,(env,expected) in CHAINS.items():
        url=os.getenv(env)
        if url and url not in seen:
            seen.add(url); results.append(probe_rpc(store,run_id,chain,url,expected))
    url=os.getenv("BEEFY_RPC_URL")
    if url and url not in seen: results.append(probe_rpc(store,run_id,"beefy",url,None))
    return results

def http_json(url,timeout=25):
    req=urllib.request.Request(url,headers={"User-Agent":"script-test-research/1.0","Accept":"application/json"})
    with urllib.request.urlopen(req,timeout=timeout) as response: return json.loads(response.read().decode())

def collect_beefy_catalog(store,run_id):
    base="https://api.beefy.finance"
    try:
        vaults=http_json(base+"/vaults"); apys=http_json(base+"/apy"); tvls=http_json(base+"/tvl")
        if not isinstance(vaults,list): raise ValueError("Beefy /vaults response is not a list")
        if not isinstance(apys,dict) or not isinstance(tvls,dict): raise ValueError("Beefy APY/TVL response shape changed")
        store.artifact(run_id,"source_snapshot","beefy-vaults.json",json.dumps(vaults,separators=(",",":")))
        store.artifact(run_id,"source_snapshot","beefy-apy.json",json.dumps(apys,separators=(",",":")))
        store.artifact(run_id,"source_snapshot","beefy-tvl.json",json.dumps(tvls,separators=(",",":")))
        store.artifact(run_id,"catalog_manifest","beefy-api-manifest.json",json.dumps({
          "source":base,"retrieved_at":datetime.now(timezone.utc).isoformat(),"vault_count":len(vaults),
          "apy_count":len(apys),"tvl_count":len(tvls),
          "vaults_sha256":hashlib.sha256(json.dumps(vaults,sort_keys=True).encode()).hexdigest(),
          "apy_sha256":hashlib.sha256(json.dumps(apys,sort_keys=True).encode()).hexdigest(),
          "tvl_sha256":hashlib.sha256(json.dumps(tvls,sort_keys=True).encode()).hexdigest()
        },sort_keys=True))
        rows=[]; allowed={"ethereum","arbitrum","base","optimism","polygon"}
        for v in vaults:
            if not isinstance(v,dict): continue
            chain=str(v.get("chain","")).lower()
            if chain not in allowed: continue
            vid=str(v.get("id") or ""); apy=apys.get(vid); tvl=tvls.get(vid)
            rows.append({"source":"beefy-api","chain_key":chain,"protocol":"beefy",
              "product_id":vid,"contract_address":v.get("earnContractAddress") or v.get("vaultAddress"),
              "status":str(v.get("status") or ""),"tvl_usd":finite_number(tvl),
              "apy":finite_number(apy),"apr":finite_number(v.get("apr")),
              "last_harvest_block":v.get("lastHarvest") if isinstance(v.get("lastHarvest"),int) else None,"payload":{"vault":v,"apy":apy,"tvl_usd":tvl}})
        count=store.protocol_observations(run_id,rows)
        return {"ok":True,"vaults_seen":len(vaults),"candidates_persisted":count,
          "content_hashes":{"vaults":hashlib.sha256(json.dumps(vaults,sort_keys=True).encode()).hexdigest(),
                            "apy":hashlib.sha256(json.dumps(apys,sort_keys=True).encode()).hexdigest(),
                            "tvl":hashlib.sha256(json.dumps(tvls,sort_keys=True).encode()).hexdigest()}}
    except Exception as exc:
        store.artifact(run_id,"collector_error","beefy-catalog-error.txt",repr(exc))
        return {"ok":False,"error":type(exc).__name__+": "+str(exc)[:300]}

def collect_defillama_protocols(store,run_id):
    """Broad protocol/chain TVL discovery; protocol TVL is not pool liquidity."""
    url="https://api.llama.fi/protocols"
    try:
        protocols=http_json(url,timeout=35)
        if not isinstance(protocols,list): raise ValueError("DefiLlama /protocols response is not a list")
        body=json.dumps(protocols,sort_keys=True,separators=(",",":"))
        store.artifact(run_id,"source_snapshot","defillama-protocols.json",body)
        supported={"Ethereum":"ethereum","Arbitrum":"arbitrum","Base":"base","Optimism":"optimism","Polygon":"polygon"}
        store.artifact(run_id,"catalog_manifest","defillama-protocols-manifest.json",json.dumps({
          "source":url,"retrieved_at":datetime.now(timezone.utc).isoformat(),"protocol_count":len(protocols),
          "response_sha256":hashlib.sha256(body.encode()).hexdigest()
        },sort_keys=True))
        rows=[]
        for p in protocols:
            if not isinstance(p,dict): continue
            chains=p.get("chains") or []; chain_tvl=p.get("chainTvls") or {}
            for label,key in supported.items():
                if label not in chains: continue
                raw_tvl=chain_tvl.get(label)
                if isinstance(raw_tvl,dict): raw_tvl=raw_tvl.get("tvl")
                tvl=finite_number(raw_tvl)
                rows.append({"source":"defillama-protocols","chain_key":key,
                  "protocol":p.get("name"),"product_id":p.get("slug") or p.get("id"),"status":"listed",
                  "tvl_usd":tvl,"payload":{"name":p.get("name"),"slug":p.get("slug"),"category":p.get("category"),
                  "chains":chains,"chain_tvl_usd":tvl,"tvl_usd":p.get("tvl"),"mcap":p.get("mcap"),
                  "url":p.get("url"),"audits":p.get("audits"),"audit_note":p.get("audit_note")}})
        count=store.protocol_observations(run_id,rows)
        return {"ok":True,"protocols_seen":len(protocols),"chain_observations_persisted":count,
          "interpretation":"protocol TVL context only; not executable pool liquidity or yield",
          "content_hash":hashlib.sha256(body.encode()).hexdigest()}
    except Exception as exc:
        store.artifact(run_id,"collector_error","defillama-error.txt",repr(exc))
        return {"ok":False,"error":type(exc).__name__+": "+str(exc)[:300]}


def collect_beefy_economics(store,run_id,rpc_url,fork_block,reward_wei,gas_cost_wei,gas_price_wei=None,gas_used=None):
    """Value the harvester's WETH reward and ETH gas estimate at the exact fork block."""
    weth="0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
    chainlink="0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419"
    try:
        if not rpc_url or fork_block is None or reward_wei is None or gas_cost_wei is None:
            raise ValueError("missing RPC URL, fork block, reward amount, or gas estimate")
        block=rpc(rpc_url,"eth_getBlockByNumber",[hex(int(fork_block)),False])
        if not block: raise ValueError("fork block unavailable from RPC")
        block_ts=int(block["timestamp"],16)
        historical_url=f"https://coins.llama.fi/prices/historical/{block_ts}/ethereum:{weth}?searchWidth=4h"
        llama=http_json(historical_url,timeout=25)
        coin=(llama.get("coins") or {}).get("ethereum:"+weth)
        if not coin or not isinstance(coin.get("price"),(int,float)) or coin["price"]<=0:
            raise ValueError("DefiLlama has no valid historical WETH price for the fork block")
        llama_ts=int(coin.get("timestamp") or 0)
        # Chainlink AggregatorV3Interface: latestRoundData() and decimals(), both read at fork block.
        raw=rpc(rpc_url,"eth_call",[{"to":chainlink,"data":"0xfeaf968c"},hex(int(fork_block))])
        decimals=int(rpc(rpc_url,"eth_call",[{"to":chainlink,"data":"0x313ce567"},hex(int(fork_block))]),16)
        if not isinstance(raw,str) or len(raw)<2+64*5: raise ValueError("unexpected Chainlink latestRoundData response")
        answer=int(raw[2+64:2+128],16)
        if answer >= 2**255: answer-=2**256
        updated_at=int(raw[2+192:2+256],16)
        eth_price=Decimal(answer)/(Decimal(10)**decimals)
        weth_price=Decimal(str(coin["price"]))
        if eth_price<=0: raise ValueError("Chainlink ETH/USD answer is not positive")
        weth_source_ts=datetime.fromtimestamp(llama_ts,timezone.utc) if llama_ts else None
        eth_source_ts=datetime.fromtimestamp(updated_at,timezone.utc) if updated_at else None
        weth_id=store.price_observation(run_id,{"asset_key":"ethereum:WETH","chain_key":"ethereum",
          "token_address":weth,"symbol":coin.get("symbol") or "WETH","source":"defillama-coins-historical",
          "price_usd":weth_price,"source_timestamp":weth_source_ts,"block_number":int(fork_block),
          "confidence":coin.get("confidence"),"payload":{"requested_block_timestamp":block_ts,"price_record":coin,
          "endpoint":"coins.llama.fi/prices/historical"}})
        eth_id=store.price_observation(run_id,{"asset_key":"ethereum:ETH","chain_key":"ethereum",
          "token_address":chainlink,"symbol":"ETH/USD","source":"chainlink-aggregator-v3",
          "price_usd":eth_price,"source_timestamp":eth_source_ts,"block_number":int(fork_block),
          "confidence":None,"payload":{"feed":chainlink,"decimals":decimals,"round_data":raw,
          "answer":str(answer),"updated_at":updated_at,"block_timestamp":block_ts}})
        spread_bps=(abs(weth_price-eth_price)/((weth_price+eth_price)/2))*Decimal(10000)
        weth_age=abs(block_ts-llama_ts) if llama_ts else 10**9
        eth_age=(block_ts-updated_at) if updated_at else 10**9
        fresh=(weth_age<=3600 and 0<=eth_age<=3600)
        grade="partial_upper_bound_crosschecked" if fresh and spread_bps<=100 else (
          "price_disagreement" if spread_bps>100 else "stale_price_evidence")
        reward_native=Decimal(int(reward_wei))/Decimal(10**18)
        gas_native=Decimal(int(gas_cost_wei))/Decimal(10**18)
        gross_usd=reward_native*weth_price
        gas_usd=gas_native*eth_price
        net_usd=gross_usd-gas_usd
        estimate_id=store.economic_estimate(run_id,{"opportunity_key":"beefy-harvest-caller-reward",
          "chain_key":"ethereum","protocol":"beefy","gross_revenue_usd":gross_usd,
          "gas_cost_usd":gas_usd,"slippage_usd":Decimal(0),"protocol_fees_usd":Decimal(0),
          "other_costs_usd":None,"net_profit_usd":net_usd if grade=="partial_upper_bound_crosschecked" else None,"capital_committed_usd":None,
          "duration_seconds":None,"annualized_return":None,"evidence_grade":grade,
          "source_observation_ids":[weth_id,eth_id],"assumptions":{
            "fork_block":int(fork_block),"fork_block_timestamp":block_ts,
            "gross_reward_token":"WETH","gross_reward_wei":str(reward_wei),
            "gas_token":"ETH","internal_gas_cost_wei":str(gas_cost_wei),
            "simulated_gas_price_wei":str(gas_price_wei) if gas_price_wei is not None else None,
            "internal_gas_used":gas_used,
            "gas_price_source":"eth_gasPrice from configured BEEFY_RPC_URL unless SIM_GAS_PRICE_WEI overrides it",
            "weth_usd_price":str(weth_price),"eth_usd_price":str(eth_price),
            "weth_price_timestamp":llama_ts,"chainlink_updated_at":updated_at,
            "price_spread_bps":str(spread_bps),"weth_price_age_seconds":weth_age,
            "chainlink_price_age_seconds":eth_age,
            "gas_scope":"internal-call gas estimate only; excludes transaction intrinsic gas and outer execution overhead",
            "calculated_net_before_overhead_usd":str(net_usd),
            "net_profit_interpretation":"optimistic upper bound before unmeasured transaction overhead and other costs; stored in net_profit_usd only when both price sources are fresh and cross-checked",
            "no_swap":"harvest reward is paid directly; no swap slippage applied",
            "no_annualization":"single-run observation only"}})
        return {"ok":True,"estimate_id":estimate_id,"gross_reward_usd":str(gross_usd),
          "estimated_gas_cost_usd":str(gas_usd),"net_before_outer_overhead_usd":str(net_usd),
          "price_spread_bps":str(spread_bps),"evidence_grade":grade,"price_observation_ids":[weth_id,eth_id]}
    except Exception as exc:
        error=type(exc).__name__+": "+str(exc)[:500]
        store.artifact(run_id,"collector_error","beefy-economics-error.txt",error)
        return {"ok":False,"error":error}
