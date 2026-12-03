"""Read-only RPC and public protocol catalog collectors."""
from __future__ import annotations
import json, os, time, re, hashlib, math, urllib.request
from decimal import Decimal
from datetime import datetime, timezone
from urllib.parse import urlsplit

CHAINS = {
 "ethereum": ("MAINNET_RPC_URL", 1), "arbitrum": ("ARBITRUM_RPC_URL",42161),
 "base": ("BASE_RPC_URL",8453), "optimism": ("OPTIMISM_RPC_URL",10),
 "polygon": ("POLYGON_RPC_URL",137)
}
CHAIN_IDS = {"ethereum": 1, "polygon": 137}
POLYGON_NATIVE_PRICE_ID = "coingecko:polygon-ecosystem-token"
POLYGON_NATIVE_TOKEN = "0x0000000000000000000000000000000000001010"
PUBLIC_POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://polygon-rpc.com",
    "https://polygon.llamarpc.com",
    "https://rpc.ankr.com/polygon",
)

def active_chain():
    chain = os.getenv("ACTIVE_CHAIN", "polygon").strip().lower()
    if chain not in CHAIN_IDS:
        raise ValueError(f"Unsupported ACTIVE_CHAIN={chain!r}; supported: {', '.join(CHAIN_IDS)}")
    return chain

def beefy_config(chain=None):
    chain = chain or active_chain()
    if chain == "polygon":
        return {"chain_key": chain, "chain_id": 137,
                "rpc_url": os.getenv("BEEFY_RPC_URL_POLYGON") or os.getenv("POLYGON_RPC_URL"),
                "strategy": os.getenv("BEEFY_STRATEGY_POLYGON"),
                "gas_token_symbol": "POL", "reward_token_symbol": "WRAPPED_NATIVE"}
    return {"chain_key": "ethereum", "chain_id": 1,
            "rpc_url": os.getenv("BEEFY_RPC_URL_ETHEREUM") or os.getenv("BEEFY_RPC_URL") or os.getenv("MAINNET_RPC_URL"),
            "strategy": os.getenv("BEEFY_STRATEGY_ETHEREUM") or os.getenv("BEEFY_STRATEGY"),
            "gas_token_symbol": "ETH", "reward_token_symbol": "WETH"}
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
          "client_version":None,
          "raw_response":{"chain_id":actual,"block_number":block_number,"gas_price_wei":str(gas_price),
            "base_fee_wei":block.get("baseFeePerGas"),"block_hash":block.get("hash")}})
        try: row["client_version"]=rpc(url,"web3_clientVersion")
        except Exception: row["client_version"]=None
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
        configured=os.getenv(env)
        if chain=="polygon":
            candidates=([configured] if configured else [])+([os.getenv("BEEFY_RPC_URL_POLYGON")] if os.getenv("BEEFY_RPC_URL_POLYGON") else [])+list(PUBLIC_POLYGON_RPCS)
            last=None
            for url in candidates:
                if not url or url in seen: continue
                seen.add(url)
                last=probe_rpc(store,run_id,chain,url,expected)
                if last.get("success"):
                    results.append(last)
                    break
            if last and not last.get("success"):
                results.append(last)
        elif configured and configured not in seen:
            seen.add(configured); results.append(probe_rpc(store,run_id,chain,configured,expected))
    url=os.getenv("BEEFY_RPC_URL_ETHEREUM")
    if url and url not in seen:
        seen.add(url); results.append(probe_rpc(store,run_id,"ethereum",url,CHAIN_IDS["ethereum"]))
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
            vid=str(v.get("id") or ""); apy=apys.get(vid)
            chain_ids={"ethereum":"1","arbitrum":"42161","optimism":"10","base":"8453","polygon":"137"}
            chain_tvl=tvls.get(chain_ids[chain],tvls)
            tvl=chain_tvl.get(vid) if isinstance(chain_tvl,dict) else None
            if tvl is None and chain_tvl is not tvls: tvl=tvls.get(vid)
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

def discover_beefy_fork_target(store,run_id,chain_key):
    """Resolve an explicit strategy or select an active Polygon Beefy vault for fork verification."""
    cfg=beefy_config(chain_key)
    if cfg.get("strategy"):
        return {"ok":True,"kind":"strategy","address":cfg["strategy"],"selection":"explicit_chain_specific_strategy"}
    if chain_key!="polygon":
        return {"ok":False,"error":f"no explicit Beefy strategy configured for {chain_key}"}
    try:
        base="https://api.beefy.finance"
        vaults=http_json(base+"/vaults",timeout=30)
        apys=http_json(base+"/apy",timeout=30)
        tvls=http_json(base+"/tvl",timeout=30)
        if not isinstance(vaults,list) or not isinstance(apys,dict) or not isinstance(tvls,dict):
            raise ValueError("Beefy API response shape changed during Polygon target discovery")
        requested_id=os.getenv("BEEFY_VAULT_ID_POLYGON")
        candidates=[]
        for vault in vaults:
            if not isinstance(vault,dict) or str(vault.get("chain","")).lower()!="polygon":
                continue
            if str(vault.get("status","")).lower()!="active":
                continue
            vault_id=str(vault.get("id") or "")
            address=vault.get("earnContractAddress") or vault.get("vaultAddress")
            if not vault_id or not isinstance(address,str) or not re.fullmatch(r"0x[a-fA-F0-9]{40}",address):
                continue
            chain_tvl=tvls.get("137",tvls)
            tvl_raw=chain_tvl.get(vault_id) if isinstance(chain_tvl,dict) else None
            if tvl_raw is None and chain_tvl is not tvls: tvl_raw=tvls.get(vault_id)
            tvl=finite_number(tvl_raw)
            apy=finite_number(apys.get(vault_id))
            if tvl is None or tvl<=0:
                continue
            candidates.append({"id":vault_id,"vault_address":address,"tvl_usd":tvl,"apy":apy,
                "name":vault.get("name"),"token":vault.get("token"),"platform":vault.get("platform"),
                "strategy_type":vault.get("strategyType"),"status":vault.get("status")})
        if requested_id:
            selected=next((x for x in candidates if x["id"]==requested_id),None)
            if not selected:
                raise ValueError(f"configured BEEFY_VAULT_ID_POLYGON={requested_id} is not an active Polygon vault with positive TVL")
            selection="explicit_vault_id"
        else:
            if not candidates:
                evidence={"chain_key":"polygon","chain_id":137,"selection":"no_active_candidate",
                    "eligible_candidate_count":0,"reason":"Beefy API currently exposes no active Polygon vault with positive TVL and a vault contract",
                    "selection_is_not_profitability_claim":True,"source":base+"/vaults, /apy, /tvl",
                    "selected_at":datetime.now(timezone.utc).isoformat()}
                store.artifact(run_id,"fork_target_selection","polygon-beefy-fork-target.json",json.dumps(evidence,sort_keys=True))
                return {"ok":True,"kind":"none","reason":evidence["reason"],"eligible_candidate_count":0,
                        "selection":"no_active_candidate"}
            selected=max(candidates,key=lambda x:(x["tvl_usd"],x.get("apy") or 0))
            selection="highest_reported_tvl_active_polygon_vault"
        evidence={"chain_key":"polygon","chain_id":137,"selection":selection,"selected":selected,
                  "eligible_candidate_count":len(candidates),"selection_is_not_profitability_claim":True,
                  "source":base+"/vaults, /apy, /tvl","selected_at":datetime.now(timezone.utc).isoformat()}
        store.artifact(run_id,"fork_target_selection","polygon-beefy-fork-target.json",json.dumps(evidence,sort_keys=True))
        return {"ok":True,"kind":"vault","address":selected["vault_address"],"vault_id":selected["id"],
                "tvl_usd":selected["tvl_usd"],"apy":selected.get("apy"),"selection":selection,
                "eligible_candidate_count":len(candidates)}
    except Exception as exc:
        error=type(exc).__name__+": "+str(exc)[:400]
        store.artifact(run_id,"fork_target_selection_error","polygon-beefy-target-error.txt",error)
        return {"ok":False,"error":error}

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


def collect_beefy_economics(store,run_id,rpc_url,fork_block,reward_wei,gas_cost_wei,gas_price_wei=None,gas_used=None,chain_key="ethereum",reward_token_address=None,reward_token_decimals=None):
    """Value a Beefy wrapped-native reward and native gas at the exact fork block."""
    try:
        if chain_key not in CHAIN_IDS:
            raise ValueError(f"Unsupported Beefy economics chain: {chain_key}")
        if reward_token_decimals is None or not 0 <= int(reward_token_decimals) <= 36:
            raise ValueError("verified reward-token decimals are required for economic valuation")
        if not rpc_url or fork_block is None or reward_wei is None or gas_cost_wei is None:
            raise ValueError("missing RPC URL, fork block, reward amount, or gas estimate")
        block=rpc(rpc_url,"eth_getBlockByNumber",[hex(int(fork_block)),False])
        if not block: raise ValueError("fork block unavailable from RPC")
        block_ts=int(block["timestamp"],16)

        if chain_key == "ethereum":
            weth="0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
            chainlink="0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419"
            if not reward_token_address or reward_token_address.lower()!=weth:
                raise ValueError("Ethereum strategy native() token is not verified as WETH; refusing mismatched reward valuation")
            historical_url=f"https://coins.llama.fi/prices/historical/{block_ts}/ethereum:{weth}?searchWidth=4h"
            llama=http_json(historical_url,timeout=25)
            coin=(llama.get("coins") or {}).get("ethereum:"+weth)
            if not coin or not isinstance(coin.get("price"),(int,float)) or coin["price"]<=0:
                raise ValueError("DefiLlama has no valid historical WETH price for the fork block")
            llama_ts=int(coin.get("timestamp") or 0)
            raw=rpc(rpc_url,"eth_call",[{"to":chainlink,"data":"0xfeaf968c"},hex(int(fork_block))])
            decimals=int(rpc(rpc_url,"eth_call",[{"to":chainlink,"data":"0x313ce567"},hex(int(fork_block))]),16)
            if not isinstance(raw,str) or len(raw)<2+64*5: raise ValueError("unexpected Chainlink latestRoundData response")
            answer=int(raw[2+64:2+128],16)
            if answer >= 2**255: answer-=2**256
            updated_at=int(raw[2+192:2+256],16)
            native_price=Decimal(answer)/(Decimal(10)**decimals)
            reward_price=Decimal(str(coin["price"]))
            if native_price<=0: raise ValueError("Chainlink ETH/USD answer is not positive")
            reward_source_ts=llama_ts
            native_source_ts=updated_at
            reward_asset_key="ethereum:WETH"
            native_asset_key="ethereum:ETH"
            reward_token_address=weth
            native_token_address=chainlink
            reward_symbol="WETH"
            native_symbol="ETH"
            spread_bps=(abs(reward_price-native_price)/((reward_price+native_price)/2))*Decimal(10000)
            reward_age=(block_ts-reward_source_ts) if reward_source_ts else 10**9
            native_age=(block_ts-native_source_ts) if native_source_ts else 10**9
            fresh=(0<=reward_age<=3600 and 0<=native_age<=3600)
            grade="partial_upper_bound_crosschecked" if fresh and spread_bps<=100 else (
                "price_disagreement" if spread_bps>100 else "stale_price_evidence")
            price_payload={"reward_price_record":coin,"chainlink_round_data":raw,
                           "chainlink_feed":chainlink,"chainlink_decimals":decimals}
            reward_price_id=store.price_observation(run_id,{"asset_key":reward_asset_key,"chain_key":chain_key,
                "token_address":reward_token_address,"symbol":reward_symbol,"source":"defillama-coins-historical",
                "price_usd":reward_price,"source_timestamp":datetime.fromtimestamp(reward_source_ts,timezone.utc) if reward_source_ts else None,
                "block_number":int(fork_block),"confidence":coin.get("confidence"),"payload":price_payload})
            native_price_id=store.price_observation(run_id,{"asset_key":native_asset_key,"chain_key":chain_key,
                "token_address":native_token_address,"symbol":native_symbol,"source":"chainlink-aggregator-v3",
                "price_usd":native_price,"source_timestamp":datetime.fromtimestamp(native_source_ts,timezone.utc) if native_source_ts else None,
                "block_number":int(fork_block),"confidence":None,"payload":price_payload})
        else:
            # Polygon gas is paid in native POL. Price the strategy's actual native() reward
            # token independently; only a known WMATIC contract may use an explicit peg fallback.
            if not reward_token_address:
                raise ValueError("Beefy strategy did not expose native() reward-token address; refusing to assume a wrapped-native peg")
            reward_coin_id="polygon:"+reward_token_address.lower()
            price_url=f"https://coins.llama.fi/prices/historical/{block_ts}/{POLYGON_NATIVE_PRICE_ID},{reward_coin_id}?searchWidth=4h"
            price_data=http_json(price_url,timeout=25)
            coins=price_data.get("coins") or {}
            native_coin=coins.get(POLYGON_NATIVE_PRICE_ID)
            if not native_coin or not isinstance(native_coin.get("price"),(int,float)) or native_coin["price"]<=0:
                raise ValueError("DefiLlama has no valid historical POL price for the Polygon fork block")
            price_ts=int(native_coin.get("timestamp") or 0)
            native_price=Decimal(str(native_coin["price"]))
            reward_coin=coins.get(reward_coin_id)
            native_source_ts=price_ts
            native_asset_key="polygon:POL"
            reward_asset_key=reward_coin_id
            native_token_address=POLYGON_NATIVE_TOKEN
            reward_symbol=(reward_coin or {}).get("symbol") or "Beefy native reward"
            native_symbol="POL"
            if reward_coin and isinstance(reward_coin.get("price"),(int,float)) and reward_coin["price"]>0:
                reward_price=Decimal(str(reward_coin["price"]))
                reward_source_ts=int(reward_coin.get("timestamp") or 0)
                spread_bps=(abs(reward_price-native_price)/((reward_price+native_price)/2))*Decimal(10000)
                reward_age=(block_ts-reward_source_ts) if reward_source_ts else 10**9
                native_age=(block_ts-price_ts) if price_ts else 10**9
                fresh=reward_age<=3600 and native_age<=3600
                grade="partial_upper_bound_crosschecked" if fresh and spread_bps<=100 else (
                    "price_disagreement" if spread_bps>100 else "stale_price_evidence")
                price_payload={"reward_price_record":reward_coin,"native_price_record":native_coin,
                               "reward_coin_id":reward_coin_id,"native_price_id":POLYGON_NATIVE_PRICE_ID}
            elif reward_token_address.lower()=="0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270":
                reward_price=native_price
                reward_source_ts=price_ts
                spread_bps=Decimal(0)
                reward_age=native_age=(block_ts-price_ts) if price_ts else 10**9
                fresh=0<=reward_age<=3600
                grade="partial_single_source_wrapped_native_assumption" if fresh else "stale_price_evidence"
                price_payload={"native_price_record":native_coin,"native_price_id":POLYGON_NATIVE_PRICE_ID,
                               "wrapped_native_assumption":"known WMATIC contract treated as 1:1 with Polygon native POL"}
            else:
                raise ValueError("DefiLlama has no historical price for the strategy native() reward token")
            reward_price_id=store.price_observation(run_id,{"asset_key":reward_asset_key,"chain_key":chain_key,
                "token_address":reward_token_address,"symbol":reward_symbol,"source":"defillama-historical-token-price",
                "price_usd":reward_price,"source_timestamp":datetime.fromtimestamp(reward_source_ts,timezone.utc) if reward_source_ts else None,
                "block_number":int(fork_block),"confidence":(reward_coin or native_coin).get("confidence"),"payload":price_payload})
            native_price_id=store.price_observation(run_id,{"asset_key":native_asset_key,"chain_key":chain_key,
                "token_address":native_token_address,"symbol":native_symbol,"source":"defillama-coingecko-historical",
                "price_usd":native_price,"source_timestamp":datetime.fromtimestamp(price_ts,timezone.utc) if price_ts else None,
                "block_number":int(fork_block),"confidence":native_coin.get("confidence"),"payload":price_payload})

        reward_native=Decimal(int(reward_wei))/Decimal(10**int(reward_token_decimals))
        gas_native=Decimal(int(gas_cost_wei))/Decimal(10**18)
        gross_usd=reward_native*reward_price
        gas_usd=gas_native*native_price
        net_usd=gross_usd-gas_usd
        estimate_id=store.economic_estimate(run_id,{"opportunity_key":"beefy-harvest-caller-reward",
          "chain_key":chain_key,"protocol":"beefy","gross_revenue_usd":gross_usd,
          "gas_cost_usd":gas_usd,"slippage_usd":Decimal(0),"protocol_fees_usd":Decimal(0),
          "other_costs_usd":None,"net_profit_usd":net_usd if fresh and grade not in ("price_disagreement","stale_price_evidence") else None,
          "capital_committed_usd":None,"duration_seconds":None,"annualized_return":None,"evidence_grade":grade,
          "source_observation_ids":[reward_price_id,native_price_id],"assumptions":{
            "chain_key":chain_key,"chain_id":CHAIN_IDS[chain_key],"fork_block":int(fork_block),
            "fork_block_timestamp":block_ts,"gross_reward_token":reward_symbol,"gross_reward_wei":str(reward_wei),"reward_token_decimals":int(reward_token_decimals),
            "gas_token":native_symbol,"internal_gas_cost_wei":str(gas_cost_wei),
            "simulated_gas_price_wei":str(gas_price_wei) if gas_price_wei is not None else None,
            "internal_gas_used":gas_used,"reward_usd_price":str(reward_price),"native_usd_price":str(native_price),
            "price_source_timestamp":reward_source_ts,"price_age_seconds":reward_age,
            "price_spread_bps":str(spread_bps),"gas_scope":"internal-call gas estimate only; excludes transaction intrinsic gas and outer execution overhead",
            "calculated_net_before_overhead_usd":str(net_usd),
            "net_profit_interpretation":"upper-bound estimate before unmeasured transaction overhead and other costs",
            "wrapped_native_assumption":"1 WPOL = 1 POL only when the known WMATIC contract fallback is used" if chain_key=="polygon" else "1 WETH = 1 ETH",
            "no_swap":"harvest reward is paid directly; no swap slippage applied",
            "no_annualization":"single-run observation only"}})
        return {"ok":True,"estimate_id":estimate_id,"chain_key":chain_key,
          "gross_reward_usd":str(gross_usd),"estimated_gas_cost_usd":str(gas_usd),
          "net_before_outer_overhead_usd":str(net_usd),"price_spread_bps":str(spread_bps),
          "evidence_grade":grade,"price_observation_ids":[reward_price_id,native_price_id]}
    except Exception as exc:
        error=type(exc).__name__+": "+str(exc)[:500]
        store.artifact(run_id,"collector_error",f"{chain_key}-beefy-economics-error.txt",error)
        return {"ok":False,"error":error}
