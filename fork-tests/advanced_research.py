"""Polygon-only Morpho core readiness research; legacy cross-chain adapters are dormant."""
from __future__ import annotations
from security_utils import redact_secrets
import hashlib
import json
import math
import os
import statistics
import time
import urllib.parse
import urllib.request
from decimal import Decimal
from datetime import datetime, timezone
from polygon_rpc import connect_polygon_web3

BASE_RPC_FALLBACK = "https://mainnet.base.org"
POLYGON_RPC_FALLBACK = "https://polygon-bor-rpc.publicnode.com"
MORPHO_BLUE_BASE = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"
MORPHO_BLUE_POLYGON = "0x1bF0c2541F820E775182832f06c0B7Fc27A25f67"
MORPHO_BASE_SEED_MARKET_ID = "0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836"
MORPHO_BLUE_BUNDLES_BASE = "0x4D28D900e381eCE4B351302f1Abe588496793A2b"
MORPHO_ADDRESSES_SOURCE = "https://docs.morpho.org/developers/contracts/addresses/"
MORPHO_BUNDLES_DOCS = "https://docs.morpho.org/developers/contracts/bundles/"
MERKL_API = "https://api.merkl.xyz/v4"
ZEROX_API = "https://api.0x.org/swap/allowance-holder/price"

ZEROX_PAIRS = {
    "base": {
        "chain_id": 8453,
        "pairs": [
            {"sell":"0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913","buy":"0x4200000000000000000000000000000000000006","sell_decimals":6,"buy_decimals":18,"sell_symbol":"USDC","buy_symbol":"WETH","amount":"1000000"},
            {"sell":"0x4200000000000000000000000000000000000006","buy":"0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913","sell_decimals":18,"buy_decimals":6,"sell_symbol":"WETH","buy_symbol":"USDC","amount":"1000000000000000"}
        ]
    },
    "polygon": {
        "chain_id": 137,
        "pairs": [
            {"sell":"0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359","buy":"0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270","sell_decimals":6,"buy_decimals":18,"sell_symbol":"USDC","buy_symbol":"WPOL","amount":"1000000"},
            {"sell":"0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270","buy":"0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359","sell_decimals":18,"buy_decimals":6,"sell_symbol":"WPOL","buy_symbol":"USDC","amount":"1000000000000000000"}
        ]
    }
}

def _now():
    return datetime.now(timezone.utc).isoformat()

def _http_json(url, headers=None, timeout=18):
    request = urllib.request.Request(url, headers={"Accept":"application/json","User-Agent":"KRATOS-research/2.0", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

def _rpc(url, method, params=None, timeout=10):
    body=json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params or []}).encode()
    request=urllib.request.Request(url,data=body,headers={"Content-Type":"application/json","Accept":"application/json","User-Agent":"KRATOS-research/2.0"})
    with urllib.request.urlopen(request,timeout=timeout) as response:
        result=json.loads(response.read().decode("utf-8"))
    if result.get("error"):
        raise RuntimeError(str(result["error"])[:500])
    return result.get("result")

def _record(store, run_id, source, chain, product_id, protocol, status, payload, contract=None, tvl=None, apy=None, apr=None):
    row={"source":source,"chain_key":chain,"protocol":protocol,"product_id":str(product_id),
         "contract_address":contract,"status":status,"tvl_usd":tvl,"apy":apy,"apr":apr,"payload":payload}
    store.protocol_observation(run_id,row)

def _safe_float(value):
    try:
        number=float(value)
        return number if math.isfinite(number) else None
    except (TypeError,ValueError):
        return None

def _host(url):
    try:
        from urllib.parse import urlsplit
        return urlsplit(url).hostname or "unknown"
    except Exception:
        return "unknown"

def _p95(values):
    if not values: return None
    ordered=sorted(values)
    return ordered[max(0,math.ceil(0.95*len(ordered))-1)]

def collect_0x_research(store, run_id):
    api_key=os.getenv("ZEROX_API_KEY")
    taker=os.getenv("ZEROX_RESEARCH_TAKER")
    summary={"ok":True,"provider":"0x Swap API v2","mode":"read_only_price_research","chains":{},"quotes":0,"errors":[]}
    for chain, config in ZEROX_PAIRS.items():
        rows=[]
        for pair in config["pairs"]:
            label=pair["sell_symbol"]+"-"+pair["buy_symbol"]
            product_id=label.lower()+"-"+pair["sell"].lower()
            if not api_key:
                payload={"status":"blocked_missing_api_key","reason":"ZEROX_API_KEY is required by the 0x Swap API","chain_id":config["chain_id"],"sell_token":pair["sell"],"buy_token":pair["buy"],"sell_amount_base_units":pair["amount"],"api_docs":"https://docs.0x.org/docs/introduction/quickstart/swap-tokens-with-0x-swap-api"}
                _record(store,run_id,"0x-price",chain,product_id,"0x Swap API","blocked_missing_api_key",payload)
                rows.append({"pair":label,"status":"blocked_missing_api_key"})
                continue
            params={"chainId":str(config["chain_id"]),"sellToken":pair["sell"],"buyToken":pair["buy"],"sellAmount":pair["amount"]}
            if taker: params["taker"]=taker
            url=ZEROX_API+"?"+urllib.parse.urlencode(params)
            started=time.perf_counter()
            try:
                response=_http_json(url,headers={"0x-api-key":api_key,"0x-version":"v2"},timeout=20)
                latency=(time.perf_counter()-started)*1000
                buy_amount=response.get("buyAmount")
                min_buy=response.get("minBuyAmount")
                route=response.get("route") or {}
                sources=route.get("fills") or route.get("sources") or []
                payload={"status":"quoted","chain_id":config["chain_id"],"sell_token":pair["sell"],"buy_token":pair["buy"],
                    "sell_symbol":pair["sell_symbol"],"buy_symbol":pair["buy_symbol"],"sell_amount_base_units":pair["amount"],
                    "buy_amount_base_units":buy_amount,"min_buy_amount_base_units":min_buy,"gas":response.get("gas"),
                    "gas_price":response.get("gasPrice"),"total_network_fee":response.get("totalNetworkFee"),
                    "block_number":response.get("blockNumber"),"latency_ms":round(latency,2),
                    "liquidity_sources":sources,"issues":response.get("issues"),"allowance":response.get("allowance"),
                    "route":route,"interpretation":"Indicative route price only; not a pool-isolated quote, transaction simulation, or profit claim."}
                _record(store,run_id,"0x-price",chain,product_id,"0x Swap API","quoted",payload)
                rows.append({"pair":label,"status":"quoted","latency_ms":round(latency,2)})
                summary["quotes"]+=1
            except Exception as exc:
                latency=(time.perf_counter()-started)*1000
                payload={"status":"error","error_class":type(exc).__name__,"error":redact_secrets(exc)[:500],"latency_ms":round(latency,2),"chain_id":config["chain_id"]}
                _record(store,run_id,"0x-price",chain,product_id,"0x Swap API","error",payload)
                rows.append({"pair":label,"status":"error"})
                summary["errors"].append(chain+":"+label+":"+type(exc).__name__)
        summary["chains"][chain]=rows
    summary["configured"]=bool(api_key)
    store.artifact(run_id,"0x_research_summary","0x-research.json",json.dumps(summary,sort_keys=True,default=str))
    return summary

def _gecko_pool_rows(data, min_tvl=500.0, min_volume=250.0, min_transactions=10):
    rows=[]
    for item in data if isinstance(data,list) else []:
        attrs=item.get("attributes") or {}
        address=attrs.get("address")
        if not isinstance(address,str) or len(address)!=42 or not address.startswith("0x"): continue
        reserve=_safe_float(attrs.get("reserve_in_usd"))
        vol=attrs.get("volume_usd") or {}
        volume=_safe_float(vol.get("h24")) if isinstance(vol,dict) else None
        tx=attrs.get("transactions") or {}
        h24=tx.get("h24") or {}
        buys=_safe_float(h24.get("buys")) or 0
        sells=_safe_float(h24.get("sells")) or 0
        count=buys+sells
        checks={"tvl":reserve is not None and reserve>=min_tvl,"volume":volume is not None and volume>=min_volume,"transactions":count>=min_transactions}
        rel=item.get("relationships") or {}
        def rel_address(key):
            val=((rel.get(key) or {}).get("data") or {}).get("id")
            if isinstance(val,str) and val.rfind("_")>=0: return val.rsplit("_",1)[-1]
            return None
        rows.append({"address":address,"name":attrs.get("name"),"dex":((rel.get("dex") or {}).get("data") or {}).get("id"),
            "reserve":reserve,"volume":volume,"transactions":count,"candidate":all(checks.values()),
            "base_token":rel_address("base_token"),"quote_token":rel_address("quote_token"),
            "base_price_usd":_safe_float(attrs.get("base_token_price_usd")),"quote_price_usd":_safe_float(attrs.get("quote_token_price_usd")),
            "checks":checks,"raw":attrs})
    return rows

def collect_base_market_research(store, run_id):
    base="https://api.geckoterminal.com/api/v2/networks/base/pools"
    pages=[]; errors=[]; pools={}
    pages_requested=max(1,min(4,int(os.getenv("BASE_DISCOVERY_PAGES","1"))))
    for page in range(1,pages_requested+1):
        url=base+"?page="+str(page)+"&sort=h24_volume_usd_desc&include=base_token,quote_token,dex"
        try:
            payload=_http_json(url,timeout=25)
            rows=_gecko_pool_rows(payload.get("data") or [])
            for row in rows: pools[row["address"].lower()]=row
            pages.append({"page":page,"rows":len(rows),"ok":True})
        except Exception as exc:
            errors.append("page"+str(page)+":"+type(exc).__name__)
            pages.append({"page":page,"ok":False,"error":redact_secrets(exc)[:250]})
    rpc_url=os.getenv("BASE_RPC_URL") or BASE_RPC_FALLBACK
    rpc_ready=False; rpc_chain=None; latest_block=None
    try:
        rpc_chain=int(_rpc(rpc_url,"eth_chainId"),16)
        rpc_ready=rpc_chain==8453
        if rpc_ready: latest_block=int(_rpc(rpc_url,"eth_blockNumber"),16)
    except Exception as exc: errors.append("base_rpc:"+type(exc).__name__)
    checked=0; verified=0; corroborated=0
    for row in sorted(pools.values(),key=lambda x:x.get("reserve") or 0,reverse=True)[:30]:
        code_status="unavailable"
        if rpc_ready and checked<int(os.getenv("BASE_POOL_CODE_CHECKS","15")):
            checked+=1
            try:
                code=_rpc(rpc_url,"eth_getCode",[row["address"],"latest"])
                code_status="verified" if code and code!="0x" else "no_code"
                if code_status=="verified": verified+=1
            except Exception: code_status="rpc_error"
        dex_status="unavailable"; dex_payload=None
        if checked<=15 and row.get("candidate"):
            try:
                dex_payload=_http_json("https://api.dexscreener.com/latest/dex/pairs/base/"+row["address"],timeout=12)
                pairs=dex_payload.get("pairs") or []
                match=next((p for p in pairs if str(p.get("pairAddress","")).lower()==row["address"].lower() and p.get("chainId")=="base"),None)
                if match:
                    liq=_safe_float((match.get("liquidity") or {}).get("usd"))
                    vol=_safe_float((match.get("volume") or {}).get("h24"))
                    reserve=row.get("reserve")
                    close=liq is not None and reserve is not None and (abs(liq-reserve)/max(liq,reserve,1)<=0.5)
                    dex_status="corroborated" if liq and vol and close else "mismatch"
                    if dex_status=="corroborated": corroborated+=1
            except Exception as exc: dex_status="error"
        payload={"pool_name":row.get("name"),"dex":row.get("dex"),"reserve_usd":row.get("reserve"),
            "volume_24h_usd":row.get("volume"),"transactions_24h":row.get("transactions"),
            "base_token":row.get("base_token"),"quote_token":row.get("quote_token"),
            "base_token_price_usd":row.get("base_price_usd"),"quote_token_price_usd":row.get("quote_price_usd"),
            "screening":row.get("checks"),"contract_verification":{"status":code_status,"chain_id":rpc_chain,"block_number":latest_block},
            "independent_source":{"status":dex_status,"source":"DexScreener"},
            "interpretation":"Market activity lead only. No route execution, token safety, slippage or net profitability is established."}
        status="candidate" if row.get("candidate") else "observed"
        _record(store,run_id,"geckoterminal-base","base",row["address"].lower(),"Base pool discovery",status,payload,row["address"],row.get("reserve"))
    summary={"ok":bool(pools) and rpc_ready,"partial":bool(errors),"chain_id":rpc_chain,"rpc_verified":rpc_ready,"latest_block":latest_block,
        "pools_observed":len(pools),"screened_candidates":sum(1 for x in pools.values() if x.get("candidate")),
        "contract_checks":checked,"contracts_verified":verified,"dexscreener_corroborated":corroborated,"pages":pages,"errors":errors,
        "source":"GeckoTerminal Base pools + bounded DexScreener cross-check + optional on-chain bytecode verification"}
    store.artifact(run_id,"base_market_discovery","base-market-discovery.json",json.dumps(summary,sort_keys=True,default=str))
    return summary


def _morpho_data(response):
    if not isinstance(response,dict): return response
    return response.get("data",response)


def _morpho_market_list_page(response):
    body=_morpho_data(response)
    if isinstance(body,dict):
        markets=body.get("data") or body.get("markets") or []
        cursor=body.get("cursor") or body.get("next_cursor")
    else:
        markets=body if isinstance(body,list) else []
        cursor=None
    if isinstance(response,dict):
        cursor=cursor or response.get("cursor") or response.get("next_cursor")
    if not isinstance(markets,list):
        raise ValueError("Morpho market page did not contain a market list")
    return [item for item in markets if isinstance(item,dict)],cursor


def _morpho_market_metrics(state, liquidity, apy, token, token_price):
    state=state if isinstance(state,dict) else {}
    liquidity=liquidity if isinstance(liquidity,dict) else {}
    apy=apy if isinstance(apy,dict) else {}
    token=token if isinstance(token,dict) else {}
    decimals=token.get("decimals")
    price=_safe_float((token_price or {}).get("price") if isinstance(token_price,dict) else None)
    supply_raw=state.get("total_supply_assets")
    borrow_raw=state.get("total_borrow_assets")
    liquidity_raw=liquidity.get("market_liquidity")
    try:
        supply_int=int(str(supply_raw)) if supply_raw is not None else None
        borrow_int=int(str(borrow_raw)) if borrow_raw is not None else None
        liquidity_int=int(str(liquidity_raw)) if liquidity_raw is not None else None
    except (TypeError,ValueError):
        supply_int=borrow_int=liquidity_int=None
    supply_usd=borrow_usd=liquidity_usd=None
    if decimals is not None and price is not None:
        scale=Decimal(10) ** int(decimals)
        if supply_int is not None: supply_usd=float((Decimal(supply_int)/scale)*Decimal(str(price)))
        if borrow_int is not None: borrow_usd=float((Decimal(borrow_int)/scale)*Decimal(str(price)))
        if liquidity_int is not None: liquidity_usd=float((Decimal(liquidity_int)/scale)*Decimal(str(price)))
    utilization=(borrow_int/supply_int) if supply_int and borrow_int is not None else None
    supply_apy=apy.get("supply_apy_averages") or {}
    borrow_apy=apy.get("borrow_apy_averages") or {}
    return {"loan_token_decimals":decimals,"loan_token_symbol":token.get("symbol"),
        "loan_token_price_usd":price,"total_supply_assets_raw":supply_raw,
        "total_borrow_assets_raw":borrow_raw,"market_liquidity_raw":liquidity_raw,
        "total_supply_usd_estimate":supply_usd,"total_borrow_usd_estimate":borrow_usd,
        "market_liquidity_usd_estimate":liquidity_usd,"utilization_fraction":utilization,
        "supply_apy_averages":supply_apy,"borrow_apy_averages":borrow_apy,
        "supply_apy_24h_fraction":_safe_float(supply_apy.get("24h")),
        "borrow_apy_24h_fraction":_safe_float(borrow_apy.get("24h")),
        "supply_apy_7d_fraction":_safe_float(supply_apy.get("7d")),
        "borrow_apy_7d_fraction":_safe_float(borrow_apy.get("7d"))}

def _morpho_market_flags(metrics, indexer_block_lag=None, loan_verified=None, collateral_verified=None):
    flags=[]
    supply=metrics.get("total_supply_usd_estimate")
    liquidity=metrics.get("market_liquidity_usd_estimate")
    utilization=metrics.get("utilization_fraction")
    if supply is None: flags.append("supply_valuation_unavailable")
    elif supply<=0: flags.append("zero_supply")
    elif supply>10_000_000_000: flags.append("supply_value_outlier")
    if liquidity is None: flags.append("liquidity_valuation_unavailable")
    elif liquidity<1_000: flags.append("low_immediate_liquidity")
    if utilization is not None and utilization>=0.99: flags.append("near_full_utilization")
    if metrics.get("supply_apy_24h_fraction") is None: flags.append("no_24h_apy_history")
    if loan_verified is False: flags.append("loan_token_unverified")
    if collateral_verified is False: flags.append("collateral_token_unverified")
    if indexer_block_lag is not None and indexer_block_lag>1_000: flags.append("indexer_lag_high")
    return flags

def collect_morpho_base_markets(store, run_id):
    base="https://api.morpho.org"
    summary={"ok":False,"chain_id":8453,"markets_observed":0,"errors":[],"api":"Morpho Read API (public, no key)",
        "graphql_used":False,"limit":0,"trade_candidate_enabled":False}
    try:
        limit=max(1,min(20,int(os.getenv("MORPHO_BASE_MARKET_LIMIT","5"))))
        response=_http_json(base+"/v0/blue/markets?"+urllib.parse.urlencode({"chain_id":8453,"limit":100}),timeout=25)
        body=_morpho_data(response)
        if isinstance(body,dict): markets=body.get("data") or body.get("markets") or []
        else: markets=body if isinstance(body,list) else []
        summary["limit"]=limit
        summary["market_list_total"]=len(markets)
        market_by_id={str(m.get("market_id")):m for m in markets if isinstance(m,dict) and m.get("market_id")}
        if MORPHO_BASE_SEED_MARKET_ID not in market_by_id:
            try:
                seed=_morpho_data(_http_json(base+"/v0/blue/markets/8453:"+MORPHO_BASE_SEED_MARKET_ID,timeout=18))
                if isinstance(seed,dict) and seed.get("market_id"):
                    market_by_id[MORPHO_BASE_SEED_MARKET_ID]=seed
            except Exception as exc:
                summary["errors"].append("documented_seed_market:"+type(exc).__name__+":"+redact_secrets(exc)[:180])
        ordered_ids=[MORPHO_BASE_SEED_MARKET_ID]+[str(m.get("market_id")) for m in markets if isinstance(m,dict) and m.get("market_id") and str(m.get("market_id"))!=MORPHO_BASE_SEED_MARKET_ID]
        market_ids=list(dict.fromkeys(ordered_ids))[:limit]
        token_cache={}
        rpc_url=os.getenv("BASE_RPC_URL") or BASE_RPC_FALLBACK
        current_block=None
        try:
            if int(_rpc(rpc_url,"eth_chainId"),16)==8453:
                current_block=int(_rpc(rpc_url,"eth_blockNumber"),16)
        except Exception:
            pass
        rows=[]
        for market_id in market_ids:
            market=market_by_id.get(market_id)
            if not market: continue
            selector="8453:"+str(market_id)
            try:
                state=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/state",timeout=18))
                liquidity=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/liquidity",timeout=18))
                apy=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/apy-averages",timeout=18))
                def token_context(address):
                    if not address: return {},{}
                    key=str(address).lower()
                    if key not in token_cache:
                        try:
                            td=_morpho_data(_http_json(base+"/v0/tokens/8453:"+str(address),timeout=15))
                            pd=_morpho_data(_http_json(base+"/v0/tokens/8453:"+str(address)+"/price",timeout=15))
                            token_cache[key]=(td if isinstance(td,dict) else {},pd if isinstance(pd,dict) else {})
                        except Exception:
                            token_cache[key]=({}, {})
                    return token_cache[key]
                loan_token=market.get("loan_token")
                collateral_token=market.get("collateral_token")
                loan_meta,loan_price=token_context(loan_token)
                collateral_meta,collateral_price=token_context(collateral_token)
                metrics=_morpho_market_metrics(state,liquidity,apy,loan_meta,loan_price)
                lltv=_safe_float(market.get("lltv_wad"))
                if lltv is not None: lltv/=1e18
                fee=_safe_float(state.get("fee_wad")) if isinstance(state,dict) else None
                if fee is not None: fee/=1e18
                indexed_blocks=[]
                for obj in (state,liquidity,apy):
                    if isinstance(obj,dict) and obj.get("last_indexed_block") is not None:
                        try: indexed_blocks.append(int(obj["last_indexed_block"]))
                        except (TypeError,ValueError): pass
                indexed_block=min(indexed_blocks) if indexed_blocks else None
                indexer_lag=max(0,current_block-indexed_block) if current_block is not None and indexed_block is not None else None
                loan_verified=loan_meta.get("verified") if isinstance(loan_meta,dict) else None
                collateral_verified=collateral_meta.get("verified") if isinstance(collateral_meta,dict) else None
                flags=_morpho_market_flags(metrics,indexer_lag,loan_verified,collateral_verified)
                payload={"chain_id":8453,"market_id":market_id,"loan_token":loan_token,
                    "collateral_token":collateral_token,"oracle_address":market.get("oracle_address"),
                    "irm_address":market.get("irm_address"),"lltv_fraction":lltv,"fee_fraction":fee,
                    "last_accrual_timestamp":state.get("last_accrual_timestamp") if isinstance(state,dict) else None,
                    "current_base_block":current_block,"last_indexed_block":indexed_block,"indexer_block_lag":indexer_lag,
                    "reallocatable_liquidity_raw":liquidity.get("reallocatable_liquidity") if isinstance(liquidity,dict) else None,
                    "borrow_amount_to_target_utilization_raw":liquidity.get("borrow_amount_to_target_utilization") if isinstance(liquidity,dict) else None,
                    "collateral_token_metadata":{"symbol":collateral_meta.get("symbol"),"decimals":collateral_meta.get("decimals"),
                        "verified":collateral_verified,"price_usd":_safe_float(collateral_price.get("price")) if isinstance(collateral_price,dict) else None},
                    "loan_token_verified":loan_verified,"market_flags":flags,
                    "research_classification":"flagged_no_trade_candidate" if flags else "research_watch_only",
                    **metrics,"market_config":market,"state_raw":state,"liquidity_raw":liquidity,"apy_averages_raw":apy,
                    "apy_semantics":"Morpho APY values are realized historical averages; 24h/7d windows are fractions and exclude Merkl rewards.",
                    "reward_included":False,"source_docs":"https://docs.morpho.org/api/"}
                _record(store,run_id,"morpho-blue-market","base",str(market_id),"Morpho Blue",
                    "flagged" if flags else "observed",payload,MORPHO_BLUE_BASE,
                    metrics.get("total_supply_usd_estimate"),metrics.get("supply_apy_24h_fraction"))
                rows.append({"market_id":market_id,"loan_token":metrics.get("loan_token_symbol"),
                    "supply_usd":metrics.get("total_supply_usd_estimate"),
                    "liquidity_usd":metrics.get("market_liquidity_usd_estimate"),
                    "utilization":metrics.get("utilization_fraction"),
                    "supply_apy_24h":metrics.get("supply_apy_24h_fraction"),"flags":flags})
            except Exception as exc:
                summary["errors"].append(str(market_id)+":"+type(exc).__name__+":"+redact_secrets(exc)[:180])
        summary["markets_observed"]=len(rows)
        summary["flagged_markets"]=sum(1 for row in rows if row["flags"])
        summary["research_watch_markets"]=len(rows)-summary["flagged_markets"]
        summary["markets"]=rows
        summary["ok"]=bool(rows)
    except Exception as exc:
        summary["errors"].append(type(exc).__name__+":"+redact_secrets(exc)[:400])
    store.artifact(run_id,"morpho_base_markets","morpho-base-markets.json",json.dumps(summary,sort_keys=True,default=str))
    return summary

def collect_morpho_base_readiness(store, run_id):
    rpc_url=os.getenv("BASE_RPC_URL") or BASE_RPC_FALLBACK
    chain_id=None; block=None; errors=[]
    try:
        chain_id=int(_rpc(rpc_url,"eth_chainId"),16)
        if chain_id==8453: block=int(_rpc(rpc_url,"eth_blockNumber"),16)
        else: errors.append("RPC chain ID mismatch")
    except Exception as exc: errors.append("rpc:"+type(exc).__name__)
    contracts=[
        ("morpho-blue",MORPHO_BLUE_BASE,"Morpho Blue core"),
        ("blue-bundles-v1",MORPHO_BLUE_BUNDLES_BASE,"Morpho Blue Bundles V1")
    ]
    results=[]
    for key,address,label in contracts:
        code=None; status="unverified"
        if chain_id==8453:
            try:
                code=_rpc(rpc_url,"eth_getCode",[address,"latest"])
                status="verified_code" if code and code!="0x" else "no_code"
            except Exception as exc:
                status="rpc_error"; errors.append(key+":"+type(exc).__name__)
        payload={"status":status,"chain_id":chain_id,"block_number":block,"address":address,
            "bytecode_bytes":max(0,(len(code)-2)//2) if isinstance(code,str) and code.startswith("0x") else None,
            "bytecode_sha256":hashlib.sha256(code.encode()).hexdigest() if isinstance(code,str) and code not in ("0x","") else None,
            "official_registry":MORPHO_ADDRESSES_SOURCE,"bundles_docs":MORPHO_BUNDLES_DOCS,
            "capability_boundary":"Morpho Bundles are protocol-specific, user-position-scoped entrypoints. They are not a general-purpose arbitrary DEX call composer or generic flashloan executor."}
        _record(store,run_id,"morpho-base-contracts","base",key,"Morpho",status,payload,address)
        results.append({"contract":key,"address":address,"status":status,"bytecode_bytes":payload["bytecode_bytes"]})
    summary={"ok":chain_id==8453 and all(x["status"]=="verified_code" for x in results),"chain_id":chain_id,
        "block_number":block,"contracts":results,"errors":errors,
        "execution_assessment":"Current Bundles are verified as deployed contracts only if bytecode checks pass. Their documented entrypoints are specific lending/vault position operations; they do not recreate deprecated arbitrary DEX composition. No transaction execution or wallet signing is performed."}
    store.artifact(run_id,"morpho_base_readiness","morpho-base-readiness.json",json.dumps(summary,sort_keys=True,default=str))
    return summary


def collect_morpho_polygon_readiness(store, run_id):
    chain_id=None; block=None; code=None; errors=[]; rpc_source=None
    try:
        w3,rpc_source=connect_polygon_web3(timeout=15,require_code=(MORPHO_BLUE_POLYGON,))
        chain_id=int(w3.eth.chain_id)
        block=int(w3.eth.block_number)
        code=w3.eth.get_code(MORPHO_BLUE_POLYGON).hex()
    except Exception as exc:
        errors.append("rpc:"+type(exc).__name__)
    code_ok=isinstance(code,str) and code not in ("0x","0x0","")
    payload={
        "status":"verified_code" if code_ok else "no_code_or_unavailable",
        "chain_id":chain_id,"block_number":block,"address":MORPHO_BLUE_POLYGON,
        "rpc_source":"configured" if rpc_source == os.getenv("POLYGON_RPC_URL","").strip() else "public_fallback",
        "bytecode_bytes":max(0,(len(code)-2)//2) if code_ok else None,
        "bytecode_sha256":hashlib.sha256(bytes.fromhex(code[2:])).hexdigest() if code_ok else None,
        "official_registry":MORPHO_ADDRESSES_SOURCE,
        "source_docs":"https://docs.morpho.org/developers/contracts/blue/",
        "execution_boundary":"Core bytecode verification only; does not prove market coverage, borrower discovery, liquidation eligibility, route profitability, or executor readiness."
    }
    _record(store,run_id,"morpho-polygon-contracts","polygon","morpho-blue-core","Morpho Blue",
        "verified" if code_ok else "unverified",payload,MORPHO_BLUE_POLYGON)
    summary={"ok":chain_id==137 and code_ok,"chain_id":chain_id,"block_number":block,
        "contracts":[{"contract":"morpho-blue-core","address":MORPHO_BLUE_POLYGON,
            "status":"verified_code" if code_ok else "unverified","bytecode_bytes":payload["bytecode_bytes"]}],
        "errors":errors}
    store.artifact(run_id,"morpho_polygon_readiness","morpho-polygon-readiness.json",
        json.dumps(summary,sort_keys=True,default=str))
    return summary


def collect_morpho_polygon_markets(store, run_id):
    base="https://api.morpho.org"
    summary={"ok":False,"chain_id":137,"markets_observed":0,"errors":[],
        "api":"Morpho public Read API (no key)","graphql_used":False,
        "trade_candidate_enabled":False,"positions_enumerated":False,
        "position_coverage":"market-wide positions are not available from the public Read API"}
    try:
        limit=max(1,min(30,int(os.getenv("MORPHO_POLYGON_MARKET_LIMIT","10"))))
        markets=[]; cursor=None; pages=0
        while pages<5 and len(markets)<1000:
            params={"chain_id":137,"limit":1000}
            if cursor: params["cursor"]=cursor
            response=_http_json(base+"/v0/blue/markets?"+urllib.parse.urlencode(params),timeout=25)
            page_markets,cursor=_morpho_market_list_page(response)
            markets.extend(page_markets)
            pages+=1
            if not cursor: break
        summary.update({"market_list_total":len(markets),"pages_read":pages,"limit":limit})
        markets=[m for m in markets if m.get("market_id")]
        markets.sort(key=lambda m: (
            _safe_float(m.get("total_borrow_assets")) or 0,
            _safe_float(m.get("total_supply_assets")) or 0
        ),reverse=True)
        selected=markets[:limit]
        token_cache={}
        rpc_url=os.getenv("POLYGON_RPC_URL") or POLYGON_RPC_FALLBACK
        current_block=None
        try:
            if int(_rpc(rpc_url,"eth_chainId"),16)==137:
                current_block=int(_rpc(rpc_url,"eth_blockNumber"),16)
        except Exception:
            pass
        rows=[]
        for market in selected:
            market_id=str(market["market_id"])
            selector="137:"+market_id
            try:
                state=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/state",timeout=18))
                liquidity=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/liquidity",timeout=18))
                apy=_morpho_data(_http_json(base+"/v0/blue/markets/"+selector+"/apy-averages",timeout=18))
                def token_context(address):
                    if not address: return {},{}
                    key=str(address).lower()
                    if key not in token_cache:
                        try:
                            td=_morpho_data(_http_json(base+"/v0/tokens/137:"+str(address),timeout=15))
                            pd=_morpho_data(_http_json(base+"/v0/tokens/137:"+str(address)+"/price",timeout=15))
                            token_cache[key]=(td if isinstance(td,dict) else {},pd if isinstance(pd,dict) else {})
                        except Exception:
                            token_cache[key]=({}, {})
                    return token_cache[key]
                loan_token=market.get("loan_token")
                collateral_token=market.get("collateral_token")
                loan_meta,loan_price=token_context(loan_token)
                collateral_meta,collateral_price=token_context(collateral_token)
                metrics=_morpho_market_metrics(state,liquidity,apy,loan_meta,loan_price)
                lltv=_safe_float(market.get("lltv_wad"))
                if lltv is not None: lltv/=1e18
                fee=_safe_float(state.get("fee_wad")) if isinstance(state,dict) else None
                if fee is not None: fee/=1e18
                indexed_blocks=[]
                for obj in (state,liquidity,apy):
                    if isinstance(obj,dict) and obj.get("last_indexed_block") is not None:
                        try: indexed_blocks.append(int(obj["last_indexed_block"]))
                        except (TypeError,ValueError): pass
                indexed_block=min(indexed_blocks) if indexed_blocks else None
                indexer_lag=max(0,current_block-indexed_block) if current_block is not None and indexed_block is not None else None
                loan_verified=loan_meta.get("verified") if isinstance(loan_meta,dict) else None
                collateral_verified=collateral_meta.get("verified") if isinstance(collateral_meta,dict) else None
                flags=_morpho_market_flags(metrics,indexer_lag,loan_verified,collateral_verified)
                payload={"chain_id":137,"market_id":market_id,"loan_token":loan_token,
                    "collateral_token":collateral_token,"oracle_address":market.get("oracle_address"),
                    "irm_address":market.get("irm_address"),"lltv_fraction":lltv,"fee_fraction":fee,
                    "last_accrual_timestamp":state.get("last_accrual_timestamp") if isinstance(state,dict) else None,
                    "current_polygon_block":current_block,"last_indexed_block":indexed_block,
                    "indexer_block_lag":indexer_lag,
                    "collateral_token_metadata":{"symbol":collateral_meta.get("symbol"),
                        "decimals":collateral_meta.get("decimals"),"verified":collateral_verified,
                        "price_usd":_safe_float(collateral_price.get("price")) if isinstance(collateral_price,dict) else None},
                    "loan_token_verified":loan_verified,"market_flags":flags,
                    "research_classification":"flagged_no_trade_candidate" if flags else "research_watch_only",
                    "execution_readiness":"blocked_no_market_wide_borrower_index",
                    "market_config":market,"state_raw":state,"liquidity_raw":liquidity,"apy_averages_raw":apy,
                    **metrics,
                    "apy_semantics":"Morpho APY values are realized historical averages; 24h/7d windows are fractions and exclude Merkl rewards.",
                    "position_coverage":"market-wide positions are private-API-only; no borrower list inferred from market totals",
                    "reward_included":False,"source_docs":"https://docs.morpho.org/api/"}
                _record(store,run_id,"morpho-blue-market","polygon",market_id,"Morpho Blue",
                    "flagged" if flags else "observed",payload,MORPHO_BLUE_POLYGON,
                    metrics.get("total_supply_usd_estimate"),metrics.get("supply_apy_24h_fraction"))
                rows.append({"market_id":market_id,"loan_token":metrics.get("loan_token_symbol"),
                    "collateral_token":collateral_meta.get("symbol"),
                    "supply_usd":metrics.get("total_supply_usd_estimate"),
                    "borrow_usd":metrics.get("total_borrow_usd_estimate"),
                    "liquidity_usd":metrics.get("market_liquidity_usd_estimate"),
                    "utilization":metrics.get("utilization_fraction"),
                    "supply_apy_24h":metrics.get("supply_apy_24h_fraction"),"flags":flags})
            except Exception as exc:
                summary["errors"].append(market_id+":"+type(exc).__name__+":"+redact_secrets(exc)[:180])
        summary["markets_observed"]=len(rows)
        summary["flagged_markets"]=sum(1 for row in rows if row["flags"])
        summary["research_watch_markets"]=len(rows)-summary["flagged_markets"]
        summary["markets"]=rows
        summary["ok"]=bool(rows)
    except Exception as exc:
        summary["errors"].append(type(exc).__name__+":"+redact_secrets(exc)[:400])
    store.artifact(run_id,"morpho_polygon_markets","morpho-polygon-markets.json",
        json.dumps(summary,sort_keys=True,default=str))
    return summary


def _campaign_evidence(campaign, chain_id, opportunity_id):
    campaign=campaign if isinstance(campaign,dict) else {}
    params=campaign.get("params") or {}
    distribution=params.get("distributionMethodParameters") or {}
    settings=distribution.get("distributionSettings") or {}
    reward_token=campaign.get("rewardToken") or {}
    reward_token=reward_token if isinstance(reward_token,dict) else {}
    daily=campaign.get("dailyRewardsBreakdown") or []
    start=campaign.get("startTimestamp") or campaign.get("startDate")
    end=campaign.get("endTimestamp") or campaign.get("endDate")
    duration=params.get("duration")
    if duration is None and isinstance(start,(int,float)) and isinstance(end,(int,float)):
        duration=max(0,int(end)-int(start))
    reward_decimals=reward_token.get("decimals") or params.get("decimalsRewardToken")
    budget_raw=campaign.get("amount") or campaign.get("budget")
    budget_units=None
    try:
        if reward_decimals is not None and budget_raw is not None:
            budget_units=float(Decimal(str(budget_raw))/(Decimal(10)**int(reward_decimals)))
    except Exception:
        budget_units=None
    method=str(distribution.get("distributionMethod") or "")
    apr_raw=_safe_float(settings.get("apr"))
    reward_price=_safe_float(reward_token.get("price"))
    budget_usd=(budget_units*reward_price) if budget_units is not None and reward_price is not None else None
    daily_values=[]
    for item in daily if isinstance(daily,list) else []:
        if isinstance(item,dict):
            average_units=_safe_float(item.get("avg"))
            daily_values.append({"average":item.get("avg"),"min":item.get("min"),"max":item.get("max"),
                "average_reward_token_units":average_units,
                "average_reward_usd_estimate":average_units*reward_price if average_units is not None and reward_price is not None else None,
                "value":item.get("value"),"amount_raw":item.get("amount"),"timestamp":item.get("timestamp"),
                "token":item.get("token")})
    return {"chain_id":chain_id,"opportunity_id":str(opportunity_id),
        "campaign_id":campaign.get("id") or campaign.get("campaignId") or campaign.get("identifier"),
        "onchain_campaign_id":campaign.get("campaignId"),
        "campaign_type":campaign.get("type") or campaign.get("campaignType"),
        "distribution_type":campaign.get("distributionType"),
        "reward_token_address":reward_token.get("address") or campaign.get("reward_token"),
        "reward_token_symbol":reward_token.get("symbol") or params.get("symbolRewardToken"),
        "reward_token_type":reward_token.get("type"),
        "reward_token_chain_id":reward_token.get("chainId"),
        "reward_token_decimals":reward_decimals,
        "reward_token_price_usd":reward_price,
        "reward_token_market_price_available":reward_price is not None,
        "reward_token_is_points":str(reward_token.get("type") or "").upper()=="POINT",
        "reward_delivery_cross_chain":bool(reward_token.get("chainId") and campaign.get("computeChainId") and int(reward_token.get("chainId"))!=int(campaign.get("computeChainId"))),
        "budget_raw":budget_raw,"budget_token_units":budget_units,"budget_usd_estimate":budget_usd,
        "budget_valuation_basis":"raw campaign amount scaled by reward-token decimals and multiplied by current provider token price; indicative budget valuation, not expected earnings or claimable value",
        "target_token_address":params.get("targetToken") or campaign.get("targetToken"),
        "target_token_symbol":params.get("symbolTargetToken"),
        "target_token_decimals":params.get("decimalsTargetToken"),
        "start_timestamp":start,"end_timestamp":end,"duration_seconds":duration,
        "compute_chain_id":campaign.get("computeChainId"),
        "distribution_chain_id":campaign.get("distributionChainId"),
        "distribution_chain_name":(campaign.get("distributionChain") or {}).get("name") if isinstance(campaign.get("distributionChain"),dict) else None,
        "distribution_method":method,"configured_apr_raw":apr_raw,
        "configured_apr_percent":apr_raw*100 if method.upper()=="MAX_APR" and apr_raw is not None else None,
        "configured_apr_units":"fraction converted to percent only for MAX_APR; other methods retain provider-native raw value",
        "whitelist_count":len(params.get("whitelist") or []),
        "blacklist_count":len(params.get("blacklist") or []),
        "hooks_count":len(params.get("hooks") or []),
        "hidden":campaign.get("hidden"),"is_private":campaign.get("isPrivate"),
        "daily_rewards_breakdown":daily_values,
        "eligibility_parameters":{k:params.get(k) for k in ("whitelist","blacklist","hooks","forwarders","computeScoreParameters","targetToken")},
        "raw":campaign}

def collect_merkl_rewards(store, run_id):
    summary={"ok":True,"source":"Merkl API v4","chains":{},"opportunities":0,"campaigns":0,"errors":[]}
    for chain_id,chain in ((8453,"base"),(137,"polygon")):
        chain_rows=[]; pages_read=0; campaign_count=0
        for page in range(1,4):
            url=MERKL_API+"/opportunities?"+urllib.parse.urlencode({"chainId":chain_id,"status":"LIVE","campaigns":"true","items":100,"page":page})
            try:
                response=_http_json(url,timeout=25)
                items=response if isinstance(response,list) else response.get("data") or response.get("opportunities") or []
                if not isinstance(items,list): raise ValueError("Merkl response has no opportunity list")
                pages_read+=1
                for item in items:
                    if not isinstance(item,dict): continue
                    if item.get("chainId") is not None and int(item.get("chainId"))!=chain_id: continue
                    campaigns=item.get("campaigns") or []
                    campaign_list=campaigns if isinstance(campaigns,list) else []
                    campaign_count+=len(campaign_list)
                    identifier=item.get("id") or item.get("identifier") or item.get("explorerAddress") or str(len(chain_rows))
                    for campaign_index,campaign in enumerate(campaign_list):
                        campaign_payload=_campaign_evidence(campaign,chain_id,identifier)
                        campaign_id=campaign_payload.get("campaign_id") or (str(identifier)+"-"+str(campaign_index))
                        _record(store,run_id,"merkl-campaign",chain,str(campaign_id),"Merkl campaign","live",campaign_payload,
                            campaign_payload.get("reward_token_address"))
                    apr=_safe_float(item.get("apr") or item.get("aprRecord",{}).get("value") if isinstance(item.get("aprRecord"),dict) else item.get("apr"))
                    tvl=_safe_float(item.get("tvl") or item.get("tvlUsd") or item.get("tvlUSD"))
                    protocol_obj=item.get("protocol") or {}
                    payload={"status":"live_opportunity","chain_id":chain_id,"identifier":item.get("identifier"),
                        "explorer_address":item.get("explorerAddress"),"name":item.get("name"),"protocol":protocol_obj,
                        "main_protocol_id":item.get("mainProtocolId") or (protocol_obj.get("id") if isinstance(protocol_obj,dict) else None),
                        "type":item.get("type"),"apr":apr,"tvl_usd":tvl,
                        "reported_total_apr_raw":_safe_float(item.get("totalApr")),
                        "reported_total_apy_raw":_safe_float(item.get("totalApy")),
                        "native_apr_raw":_safe_float(item.get("nativeApr")),
                        "native_apr_record":item.get("nativeAprRecord"),
                        "underlying_tokens":item.get("tokens") or [],
                        "reward_tokens":item.get("rewards") or item.get("rewardTokens") or [],
                        "campaigns":campaign_list,"campaign_count":len(campaign_list),
                        "apr_semantics":"Provider-reported raw APR field; do not convert to a percentage or annualized yield without confirming API units.",
                        "raw":item,"analysis":{"reward_apr_is_not_net_yield":True,"capital_costs_exit_liquidity_and_reward_token_realization_not_yet_deducted":True,
                            "campaign_level_terms_persisted_separately":True,"claimability_requires_a_wallet_context":True}}
                    _record(store,run_id,"merkl-opportunity",chain,str(identifier),"Merkl rewards","live",payload,item.get("explorerAddress"),tvl,apr,apr)
                    chain_rows.append({"id":str(identifier),"campaigns":payload["campaign_count"],"apr":apr,"tvl_usd":tvl})
                if len(items)<100: break
            except Exception as exc:
                summary["errors"].append(chain+":page"+str(page)+":"+type(exc).__name__)
                break
        summary["chains"][chain]={"pages_read":pages_read,"opportunities":len(chain_rows),"campaigns":campaign_count,"leads":chain_rows[:15]}
        summary["opportunities"]+=len(chain_rows); summary["campaigns"]+=campaign_count
    summary["ok"]=summary["opportunities"]>0 or not summary["errors"]
    summary["interpretation"]="Live campaign discovery only. APR values are provider-reported reward rates, not realised or net returns. Opportunity eligibility, reward-token liquidity, claimability, dilution, capital costs, and exit costs require independent validation."
    store.artifact(run_id,"merkl_rewards_summary","merkl-rewards.json",json.dumps(summary,sort_keys=True,default=str))
    return summary

def collect_solver_readiness(store, run_id):
    summary={"ok":True,"chains":{},"method":"five sequential eth_blockNumber probes per configured RPC; p50/p95 are RPC round-trip latency only"}
    for chain,chain_id,env,fallback in (("base",8453,"BASE_RPC_URL",BASE_RPC_FALLBACK),("polygon",137,"POLYGON_RPC_URL",POLYGON_RPC_FALLBACK)):
        url=os.getenv(env) or fallback
        samples=[]; blocks=[]; errors=[]; actual_chain=None
        try: actual_chain=int(_rpc(url,"eth_chainId"),16)
        except Exception as exc: errors.append("chain_id:"+type(exc).__name__)
        if actual_chain==chain_id:
            for _ in range(5):
                started=time.perf_counter()
                try:
                    block=int(_rpc(url,"eth_blockNumber"),16)
                    samples.append((time.perf_counter()-started)*1000); blocks.append(block)
                except Exception as exc: errors.append(type(exc).__name__)
        else:
            errors.append("chain_id_mismatch_or_unavailable")
        payload={"expected_chain_id":chain_id,"actual_chain_id":actual_chain,"endpoint_host":_host(url),
            "endpoint_class":"configured_private_or_provider_rpc" if os.getenv(env) else "public_fallback",
            "samples":len(samples),"latency_ms_samples":[round(x,2) for x in samples],
            "latency_p50_ms":round(statistics.median(samples),2) if samples else None,
            "latency_p95_ms":round(_p95(samples),2) if samples else None,
            "latest_block":max(blocks) if blocks else None,"block_spread":(max(blocks)-min(blocks)) if blocks else None,
            "errors":errors,"solver_assessment":"not_solver_ready" if not os.getenv(env) or not samples else "rpc_latency_baseline_only",
            "limitations":"This is RPC responsiveness, not order-flow, websocket, private relay, inclusion, simulation throughput or end-to-end solver latency."}
        _record(store,run_id,"solver-latency",chain,"rpc-latency-baseline","Infrastructure readiness","measured" if samples else "unavailable",payload)
        summary["chains"][chain]=payload
    summary["interpretation"]="No solver participation is enabled. Latency is measured as a baseline only; public RPC fallback cannot qualify infrastructure for competitive solver work."
    store.artifact(run_id,"solver_readiness_summary","solver-readiness.json",json.dumps(summary,sort_keys=True,default=str))
    return summary

def collect_advanced_research(store, run_id, include_base_markets=False):
    # KRATOS is intentionally Polygon-only: no Base, cross-chain 0x or multi-chain solver scans.
    results={"scope":{"chain":"polygon","chain_id":137,"cross_chain":False,"cross_dex":False},
             "base_markets":{"ok":True,"skipped":True,"reason":"Removed from KRATOS execution scope"},
             "cross_chain_0x":{"ok":True,"skipped":True,"reason":"Removed from KRATOS execution scope"},
             "multi_chain_solver":{"ok":True,"skipped":True,"reason":"Removed from KRATOS execution scope"}}
    sources=[("morpho_polygon_readiness",collect_morpho_polygon_readiness)]
    for name,fn in sources:
        try:
            results[name]=fn(store,run_id)
        except Exception as exc:
            results[name]={"ok":False,"error_class":type(exc).__name__,"error":redact_secrets(exc)[:600]}
    results["ok"]=all(isinstance(v,dict) and (v.get("ok",False) or v.get("skipped",False)) for k,v in results.items() if k!="scope")
    store.artifact(run_id,"advanced_research_summary","advanced-research.json",json.dumps(results,sort_keys=True,default=str))
    return results
