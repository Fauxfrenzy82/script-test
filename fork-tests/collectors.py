"""Read-only RPC and public protocol catalog collectors."""
from __future__ import annotations
import json, os, time, re, hashlib, math, urllib.request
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
        return {"ok":True,"vaults_seen":len(vaults),"candidates_persisted":count}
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
          "interpretation":"protocol TVL context only; not executable pool liquidity or yield"}
    except Exception as exc:
        store.artifact(run_id,"collector_error","defillama-error.txt",repr(exc))
        return {"ok":False,"error":type(exc).__name__+": "+str(exc)[:300]}
