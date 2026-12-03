"""Public Polygon DEX market discovery. Screened pools are leads, never profit claims."""
from __future__ import annotations
import hashlib, json, math, os, re, urllib.request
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
            "screening":{"thresholds":{"tvl_usd":min_tvl,"volume_24h_usd":min_volume,
              "transactions_24h":min_transactions},"checks":checks,
              "candidate_is_not_profitability_claim":True}}})
    return rows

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
    persisted=store.protocol_observations(run_id,rows) if rows else 0
    summary={"ok":bool(snapshots) and not (errors and not rows),"chain_key":"polygon",
      "source":"GeckoTerminal public API","endpoints":snapshots,"pools_observed":len(rows),
      "screened_candidates":sum(1 for row in rows if row["status"]=="candidate"),
      "thresholds":{"min_tvl_usd":min_tvl,"min_volume_24h_usd":min_volume,"min_transactions_24h":min_tx},
      "persisted":persisted,"errors":errors,
      "interpretation":"A candidate passed market-activity thresholds only. No route quote, executable size, slippage, gas, MEV or net profit has been established."}
    store.artifact(run_id,"market_discovery_summary","polygon-market-discovery.json",
                   json.dumps(summary,sort_keys=True))
    return summary
