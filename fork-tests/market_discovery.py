"""Public Polygon DEX market discovery. Screened pools are leads, never profit claims."""
from __future__ import annotations
import hashlib, json, math, os, re, urllib.request
from collectors import CHAINS, rpc
from datetime import datetime, timezone

BASE = "https://api.geckoterminal.com/api/v2/networks/polygon_pos"

def _get(url: str, timeout: int = 30):
    req=urllib.request.Request(url,headers={"Accept":"application/json;version=20230203","User-Agent":"KRATOS-research/1.0"})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

def _number(value):
    try:
        n=float(value)
        return n if math.isfinite(n) and n>=0 else None
    except (TypeError,ValueError):
        return None

def normalize_pools(payload, endpoint, min_tvl, min_volume, min_transactions):
    data=payload.get("data") if isinstance(payload,dict) else None
    if not isinstance(data,list):
        raise ValueError("GeckoTerminal response did not contain data[]")
    rows=[]
    for item in data:
        if not isinstance(item,dict): continue
        attrs=item.get("attributes") or {}
        address=attrs.get("address")
        if not isinstance(address,str) or not re.fullmatch(r"0x[a-fA-F0-9]{40}",address): continue
        reserve=_number(attrs.get("reserve_in_usd"))
        volume_obj=attrs.get("volume_usd") or {}
        volume=_number(volume_obj.get("h24")) if isinstance(volume_obj,dict) else None
        tx_obj=attrs.get("transactions") or {}
        tx24=(tx_obj.get("h24") or {}) if isinstance(tx_obj,dict) else {}
        buys=_number(tx24.get("buys")) if isinstance(tx24,dict) else None
        sells=_number(tx24.get("sells")) if isinstance(tx24,dict) else None
        total=(buys or 0)+(sells or 0)
        relationships=item.get("relationships") or {}
        base_id=((relationships.get("base_token") or {}).get("data") or {}).get("id") if isinstance(relationships,dict) else None
        quote_id=((relationships.get("quote_token") or {}).get("data") or {}).get("id") if isinstance(relationships,dict) else None
        def resource_address(value):
            match=re.search(r"(0x[a-fA-F0-9]{40})$",value) if isinstance(value,str) else None
            return match.group(1) if match else None
        dex=((relationships.get("dex") or {}).get("data") or {}).get("id") if isinstance(relationships,dict) else None
        checks={"liquidity":reserve is not None and reserve>=min_tvl,
                "volume":volume is not None and volume>=min_volume,
                "activity":total>=min_transactions}
        rows.append({"source":"geckoterminal","chain_key":"polygon","protocol":str(dex or "unknown-dex"),
          "product_id":address.lower(),"contract_address":address,
          "status":"candidate" if all(checks.values()) else "observed","tvl_usd":reserve,
          "payload":{"pool_name":attrs.get("name"),"pool_address":address,"dex_id":dex,
            "reserve_in_usd":reserve,"volume_usd_24h":volume,
            "transactions_24h":{"buys":buys,"sells":sells,"total":total},
            "price_change_percentage":attrs.get("price_change_percentage"),
            "base_token_price_usd":attrs.get("base_token_price_usd"),
            "quote_token_price_usd":attrs.get("quote_token_price_usd"),
            "pool_created_at":attrs.get("pool_created_at"),"fdv_usd":attrs.get("fdv_usd"),
            "market_cap_usd":attrs.get("market_cap_usd"),"source_endpoint":endpoint,
            "base_token_address":resource_address(base_id),"quote_token_address":resource_address(quote_id),
            "screening":{"thresholds":{"tvl_usd":min_tvl,"volume_24h_usd":min_volume,
              "transactions_24h":min_transactions},"checks":checks,
              "candidate_is_not_profitability_claim":True}}})
    return rows


def verify_pool_contracts(rows):
    """Check Polygon chain identity and pool bytecode for a bounded candidate set."""
    rpc_url=os.getenv(CHAINS["polygon"][0])
    candidates=sorted([r for r in rows if r.get("status")=="candidate"],
                     key=lambda r:r.get("tvl_usd") or 0,reverse=True)
    limit=max(1,int(os.getenv("POOL_MAX_CONTRACT_VERIFICATIONS","12")))
    selected={r["product_id"] for r in candidates[:limit]}
    if not rpc_url:
        for row in candidates:
            row["payload"]["contract_verification"]={"status":"unavailable","reason":"POLYGON_RPC_URL not configured"}
        return {"checked":0,"verified":0,"failed":0,"unavailable":len(candidates)}
    try:
        chain_id=int(rpc(rpc_url,"eth_chainId"),16)
    except Exception as exc:
        for row in candidates:
            row["payload"]["contract_verification"]={"status":"unavailable","reason":str(exc)[:160]}
        return {"checked":0,"verified":0,"failed":0,"unavailable":len(candidates)}
    if chain_id!=137:
        for row in candidates:
            row["payload"]["contract_verification"]={"status":"failed","reason":"Wrong RPC chain id","actual_chain_id":chain_id}
        return {"checked":0,"verified":0,"failed":len(candidates),"unavailable":0}
    verified=failed=0
    for row in candidates:
        if row["product_id"] not in selected:
            row["payload"]["contract_verification"]={"status":"pending","reason":"Bounded verification budget"}
            continue
        try:
            code=rpc(rpc_url,"eth_getCode",[row["contract_address"],"latest"])
            valid=isinstance(code,str) and code.startswith("0x") and len(code)>2
            if valid:
                digest=hashlib.sha256(bytes.fromhex(code[2:])).hexdigest()
                row["payload"]["contract_verification"]={"status":"verified","chain_id":137,"code_sha256":digest}
                verified+=1
            else:
                row["payload"]["contract_verification"]={"status":"failed","chain_id":137,"reason":"No bytecode at pool address"}
                failed+=1
        except Exception as exc:
            row["payload"]["contract_verification"]={"status":"unavailable","chain_id":137,"reason":type(exc).__name__+": "+str(exc)[:160]}
    return {"checked":len(selected),"verified":verified,"failed":failed,"unavailable":len(selected)-verified-failed}


def corroborate_with_dexscreener(rows):
    """Cross-check pool identity and market metrics against an independent public API."""
    by_address={}; errors=[]; addresses=[r["product_id"] for r in rows]
    for start in range(0,len(addresses),30):
        url="https://api.dexscreener.com/latest/dex/pairs/polygon/"+",".join(addresses[start:start+30])
        try:
            payload=_get(url)
            for pair in ((payload.get("pairs") or []) if isinstance(payload,dict) else []):
                if isinstance(pair,dict) and pair.get("pairAddress"):
                    by_address[str(pair["pairAddress"]).lower()]=pair
        except Exception as exc: errors.append(type(exc).__name__+": "+str(exc)[:180])
    matched=corroborated=0
    for row in rows:
        pair=by_address.get(row["product_id"])
        if not pair:
            row["payload"]["cross_source"]={"source":"dexscreener","matched":False,"corroborated":False}
            continue
        matched+=1
        liquidity=_number((pair.get("liquidity") or {}).get("usd"))
        volume=_number((pair.get("volume") or {}).get("h24"))
        gt_liquidity=row.get("tvl_usd")
        difference=(abs(liquidity-gt_liquidity)/max(liquidity,gt_liquidity)) if liquidity and gt_liquidity else None
        confirmed=bool(liquidity and volume is not None and (difference is None or difference<=0.50))
        if confirmed: corroborated+=1
        row["payload"]["cross_source"]={"source":"dexscreener","matched":True,"corroborated":confirmed,
          "liquidity_usd":liquidity,"volume_24h_usd":volume,"price_usd":pair.get("priceUsd"),
          "dex_id":pair.get("dexId"),"liquidity_relative_difference":difference,"pair_url":pair.get("url")}
    return {"matched":matched,"corroborated":corroborated,"errors":errors}


def collect_market_discovery(store, run_id, chain_key="polygon"):
    if chain_key!="polygon":
        return {"ok":True,"skipped":True,"reason":"GeckoTerminal adapter is currently Polygon-specific"}
    min_tvl=float(os.getenv("POOL_MIN_TVL_USD","50000"))
    min_volume=float(os.getenv("POOL_MIN_VOLUME_24H_USD","100000"))
    min_tx=int(os.getenv("POOL_MIN_TRANSACTIONS_24H","100"))
    endpoints=[BASE+"/trending_pools?page=1&duration=24h&include=base_token,quote_token,dex",BASE+"/pools?page=1&sort=h24_volume_usd_desc&include=base_token,quote_token,dex",BASE+"/new_pools?page=1&include=base_token,quote_token,dex"]
    all_rows=[]; snapshots=[]; errors=[]
    for endpoint in endpoints:
        try:
            payload=_get(endpoint)
            body=json.dumps(payload,sort_keys=True,separators=(",",":"))
            label="trending" if "trending_pools" in endpoint else "new" if "new_pools" in endpoint else "top"
            store.artifact(run_id,"source_snapshot","geckoterminal-"+label+"-polygon.json",body)
            rows=normalize_pools(payload,endpoint,min_tvl,min_volume,min_tx)
            snapshots.append({"endpoint":endpoint,"pools":len(rows),
              "sha256":hashlib.sha256(body.encode()).hexdigest()})
            all_rows.extend(rows)
        except Exception as exc:
            errors.append(endpoint+" :: "+type(exc).__name__+": "+str(exc)[:250])
    unique={}
    for row in all_rows:
        key=row["product_id"]; prior=unique.get(key)
        if prior is None or (row["status"]=="candidate" and prior["status"]!="candidate"):
            unique[key]=row
    rows=list(unique.values())
    verification=verify_pool_contracts(rows) if rows else {"checked":0,"verified":0,"failed":0,"unavailable":0}
    cross_source=corroborate_with_dexscreener(rows) if rows else {"matched":0,"corroborated":0,"errors":[]}
    errors.extend(cross_source["errors"])
    persisted=store.protocol_observations(run_id,rows) if rows else 0
    summary={"ok":bool(snapshots) and not (errors and not rows),"chain_key":"polygon",
      "source":"GeckoTerminal public API","endpoints":snapshots,"pools_observed":len(rows),
      "screened_candidates":sum(1 for row in rows if row["status"]=="candidate"),
      "contract_verification":verification,"dexscreener":cross_source,
      "thresholds":{"min_tvl_usd":min_tvl,"min_volume_24h_usd":min_volume,"min_transactions_24h":min_tx},
      "persisted":persisted,"errors":errors,
      "interpretation":"A candidate passed market-activity thresholds only. No route quote, executable size, slippage, gas, MEV or net profit has been established."}
    store.artifact(run_id,"market_discovery_summary","polygon-market-discovery.json",
                   json.dumps(summary,sort_keys=True))
    return summary
