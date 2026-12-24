"""Public Polygon DEX market discovery. Screened pools are leads, never profit claims."""
from __future__ import annotations
import hashlib, json, math, os, re, urllib.request, urllib.error
from urllib.parse import urlencode
from decimal import Decimal
from collectors import CHAINS, rpc
from datetime import datetime, timezone

BASE = "https://api.geckoterminal.com/api/v2/networks/polygon_pos"

_RPC_VALIDATED=set()
_RPC_FAILOVERS=[]

PUBLIC_POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://polygon-rpc.com",
    "https://polygon.llamarpc.com",
    "https://rpc.ankr.com/polygon",
)

def _polygon_rpc_url():
    configured=os.getenv(CHAINS["polygon"][0])
    if configured:
        return configured
    for url in PUBLIC_POLYGON_RPCS:
        try:
            if int(rpc(url,"eth_chainId"),16)==137:
                _RPC_VALIDATED.add(url)
                return url
        except Exception:
            continue
    return None


def _polygon_rpc_call(method, params=None, preferred=None):
    configured=os.getenv(CHAINS["polygon"][0])
    candidates=[]
    for url in ([preferred] if preferred else [])+([configured] if configured else [])+list(PUBLIC_POLYGON_RPCS):
        if url and url not in candidates:
            candidates.append(url)
    errors=[]
    for url in candidates:
        try:
            if url in PUBLIC_POLYGON_RPCS and url not in _RPC_VALIDATED:
                chain=int(rpc(url,"eth_chainId"),16)
                if chain!=137:
                    errors.append(url+":chain_id_mismatch")
                    continue
                _RPC_VALIDATED.add(url)
            result=rpc(url,method,params)
            if preferred and url!=preferred:
                _RPC_FAILOVERS.append(url)
            return result
        except Exception as exc:
            errors.append(url+": "+type(exc).__name__)
    raise RuntimeError("All Polygon RPC endpoints failed for "+method+": "+", ".join(errors[-5:]))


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
    rpc_url=_polygon_rpc_url()
    low_tvl=float(os.getenv("OPPORTUNITY_MIN_POOL_TVL_USD","500"))
    low_volume=float(os.getenv("OPPORTUNITY_MIN_POOL_VOLUME_24H_USD","250"))
    low_tx=int(os.getenv("OPPORTUNITY_MIN_POOL_TRANSACTIONS_24H","10"))
    def low_capital_eligible(row):
        payload=row.get("payload") or {}
        tx=payload.get("transactions_24h") or {}
        activity=tx.get("total")
        if activity is None:
            activity=(tx.get("buys") or 0)+(tx.get("sells") or 0)
        return (float(row.get("tvl_usd") or 0)>=low_tvl
            and float(payload.get("volume_usd_24h") or 0)>=low_volume
            and float(activity or 0)>=low_tx)
    def verification_rank(row):
        payload=row.get("payload") or {}
        changes=(payload.get("cross_source") or {}).get("price_change_pct") or payload.get("price_change_percentage") or {}
        moves=[]
        for window in ("m5","h1","h6","h24"):
            try:
                moves.append(abs(float(changes.get(window) or 0)))
            except (TypeError,ValueError):
                pass
        volatility=max(moves) if moves else -1.0
        # Verify the most active/volatile small pools first; descending TVL was
        # starving the low-liquidity pool universe before on-chain quoting.
        liquidity=float(row.get("tvl_usd") or 0)
        return (volatility,-liquidity)
    candidates=sorted([r for r in rows if r.get("status")=="candidate" or low_capital_eligible(r)],
                     key=verification_rank,reverse=True)
    limit=max(1,int(os.getenv("POOL_MAX_CONTRACT_VERIFICATIONS","200")))
    selected={r["product_id"] for r in candidates[:limit]}
    if not rpc_url:
        for row in candidates:
            row["payload"]["contract_verification"]={"status":"unavailable","reason":"POLYGON_RPC_URL not configured"}
        return {"checked":0,"verified":0,"failed":0,"unavailable":len(candidates)}
    try:
        chain_id=int(_polygon_rpc_call("eth_chainId",preferred=rpc_url),16)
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
            code=_polygon_rpc_call("eth_getCode",[row["contract_address"],"latest"],preferred=rpc_url)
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
        tx24=((pair.get("txns") or {}).get("h24") or {})
        buys=_number(tx24.get("buys")) if isinstance(tx24,dict) else None
        sells=_number(tx24.get("sells")) if isinstance(tx24,dict) else None
        gt_liquidity=_number(row.get("tvl_usd"))
        difference=(abs(liquidity-gt_liquidity)/max(liquidity,gt_liquidity)) if liquidity and gt_liquidity else None
        confirmed=bool(liquidity and volume is not None and (difference is None or difference<=0.50))
        if confirmed: corroborated+=1
        payload=row["payload"]
        base=payload.get("base_token_address"); quote=payload.get("quote_token_address")
        dex_base=str((pair.get("baseToken") or {}).get("address") or "").lower()
        dex_quote=str((pair.get("quoteToken") or {}).get("address") or "").lower()
        dex_price=_number(pair.get("priceUsd")); dex_native=_number(pair.get("priceNative"))
        cross_base_price=cross_quote_price=None
        if dex_price and dex_native and dex_native>0:
            if dex_base==base and dex_quote==quote:
                cross_base_price=dex_price
                cross_quote_price=dex_price/dex_native
            elif dex_base==quote and dex_quote==base:
                cross_quote_price=dex_price
                cross_base_price=dex_price/dex_native
        row["payload"]["cross_source"]={"source":"dexscreener","matched":True,"corroborated":confirmed,
          "liquidity_usd":liquidity,"volume_24h_usd":volume,"price_usd":cross_base_price,
          "quote_price_usd":cross_quote_price,"dex_price_usd":dex_price,"price_native":pair.get("priceNative"),
          "base_token_address":base,"quote_token_address":quote,
          "transactions_24h":{"buys":buys,"sells":sells},"dex_id":pair.get("dexId"),
          "price_change_pct":pair.get("priceChange") or {},
          "liquidity_relative_difference":difference,"pair_url":pair.get("url")}
        if cross_base_price:
            payload["base_token_price_usd"]=payload.get("base_token_price_usd") or cross_base_price
        if cross_quote_price:
            payload["quote_token_price_usd"]=payload.get("quote_token_price_usd") or cross_quote_price
    return {"matched":matched,"corroborated":corroborated,"errors":errors}



def collect_market_quotes(store, run_id, chain_key="polygon"):
    """Obtain bounded, cached LI.FI reference quotes for verified Polygon pool pairs."""
    if chain_key!="polygon":
        return {"ok":True,"skipped":True,"reason":"LI.FI quote adapter currently targets Polygon"}
    limit=min(10,max(1,int(os.getenv("POOL_QUOTE_MAX_CANDIDATES","10"))))
    ttl_hours=max(2,int(os.getenv("LIFI_QUOTE_TTL_HOURS","6")))
    notional=Decimal(os.getenv("POOL_QUOTE_NOTIONAL_USD","0.5"))
    rpc_url=_polygon_rpc_url()
    if not rpc_url:
        return {"ok":False,"reason":"POLYGON_RPC_URL is not configured","attempted":0}
    with store.connect() as conn:
        recent={row[0] for row in conn.execute(
            "SELECT DISTINCT product_id FROM protocol_observations WHERE source='lifi-quote' AND chain_key='polygon' AND (payload->'route_quote'->>'notional_target_usd')::numeric=%s AND payload->'route_quote'->>'quote_model_version'='v2-independent-token-prices' AND ((status IN ('quoted','no_route') AND observed_at>now()-(%s * interval '1 hour')) OR (status IN ('error','skipped_price_or_quote') AND observed_at>now()-interval '15 minutes'))",
            (notional,ttl_hours)).fetchall()}
        candidates=conn.execute("""SELECT product_id,payload,tvl_usd FROM protocol_observations
          WHERE source IN ('geckoterminal','dexscreener','dexpaprika') AND chain_key='polygon'
            AND run_id=(SELECT run_id FROM protocol_observations WHERE source IN ('geckoterminal','dexscreener','dexpaprika')
                        AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1)
            AND status IN ('candidate','observed')
          ORDER BY tvl_usd DESC NULLS LAST""").fetchall()
    decimals_cache={}
    def token_decimals(address):
        if address not in decimals_cache:
            raw=_polygon_rpc_call("eth_call",[{"to":address,"data":"0x313ce567"},"latest"],preferred=rpc_url)
            value=int(raw,16)
            if value<0 or value>36: raise ValueError("ERC20 decimals outside supported range")
            decimals_cache[address]=value
        return decimals_cache[address]
    headers={"Accept":"application/json","User-Agent":"KRATOS-research/1.0"}
    api_key=os.getenv("LIFI_API_KEY")
    if api_key: headers["x-lifi-api-key"]=api_key
    out=[]; errors=[]; attempted=0; rate_limited=False; skipped=0
    for product_id,payload,tvl in candidates:
        if product_id in recent: continue
        if len(out)>=limit: break
        payload=payload if isinstance(payload,dict) else json.loads(payload)
        if payload.get("contract_verification",{}).get("status")!="verified": continue
        if not payload.get("cross_source",{}).get("corroborated"): continue
        base=payload.get("base_token_address"); quote=payload.get("quote_token_address")
        base_price=_number(payload.get("base_token_price_usd"))
        quote_price=_number(payload.get("quote_token_price_usd"))
        cross=payload.get("cross_source") or {}
        cross_base_price=_number(cross.get("price_usd"))
        cross_quote_price=_number(cross.get("quote_price_usd"))
        result={"pool_address":product_id,"notional_target_usd":float(notional),
                "quote_model_version":"v2-independent-token-prices","provider":"LI.FI"}
        try:
            if not cross_base_price or not cross_quote_price:
                raise ValueError("Missing independently corroborated USD prices for both tokens")
            if base_price:
                divergence=abs(base_price-cross_base_price)/max(base_price,cross_base_price)
                if divergence>0.15:
                    raise ValueError("Base token USD price diverges from DexScreener by more than 15%")
            if quote_price:
                divergence=abs(quote_price-cross_quote_price)/max(quote_price,cross_quote_price)
                if divergence>0.15:
                    raise ValueError("Quote token USD price diverges from DexScreener by more than 15%")
            base_price=cross_base_price
            quote_price=cross_quote_price
            if not base or not quote or not base_price or not quote_price:
                raise ValueError("Missing token addresses or independently corroborated USD prices")
            base_decimals=token_decimals(base); quote_decimals=token_decimals(quote)
            raw_amount=int((notional/Decimal(str(base_price)))*(Decimal(10)**base_decimals))
            if raw_amount<=0: raise ValueError("Calculated input amount is zero")
            params={"fromChain":137,"toChain":137,"fromToken":base,"toToken":quote,
                    "fromAmount":str(raw_amount),"fromAddress":"0x000000000000000000000000000000000000dEaD",
                    "slippage":"0.005","skipSimulation":"true"}
            url="https://li.quest/v1/quote?"+urlencode(params)
            req=urllib.request.Request(url,headers=headers)
            attempted+=1
            with urllib.request.urlopen(req,timeout=25) as response:
                quote_data=json.loads(response.read().decode("utf-8"))
            estimate=quote_data.get("estimate") or {}
            to_amount=int(estimate.get("toAmount") or 0)
            min_amount=int(estimate.get("toAmountMin") or 0)
            gas_costs=estimate.get("gasCosts") or []
            fee_costs=estimate.get("feeCosts") or []
            gas_usd=sum(float(x.get("amountUSD") or 0) for x in gas_costs if isinstance(x,dict))
            fee_usd=sum(float(x.get("amountUSD") or 0) for x in fee_costs if isinstance(x,dict))
            input_amount=Decimal(raw_amount)/(Decimal(10)**base_decimals)
            output_amount=Decimal(to_amount)/(Decimal(10)**quote_decimals)
            input_usd=float(input_amount*Decimal(str(base_price)))
            output_usd=float(output_amount*Decimal(str(quote_price)))
            reference_delta=output_usd-input_usd-gas_usd-fee_usd
            result.update({"status":"quoted","tool":quote_data.get("tool"),
              "from_token":base,"to_token":quote,"from_decimals":base_decimals,"to_decimals":quote_decimals,
              "from_amount":str(raw_amount),"to_amount":str(to_amount),"to_amount_min":str(min_amount),
              "input_usd":input_usd,"output_usd_at_reference_price":output_usd,
              "gas_cost_usd":gas_usd,"fee_cost_usd":fee_usd,
              "reference_value_delta_after_costs_usd":reference_delta,
              "reference_value_delta_after_costs_pct":(reference_delta/input_usd*100) if input_usd else None,
              "price_reference":"DexScreener corroborated token USD prices",
              "price_impact":estimate.get("priceImpact"),"execution_duration_seconds":estimate.get("executionDuration"),
              "quote_id":quote_data.get("id"),"route_steps":[{"tool":s.get("tool"),"action":s.get("action",{}).get("description")}
                for s in (quote_data.get("includedSteps") or []) if isinstance(s,dict)],
              "transaction_request_available":bool(quote_data.get("transactionRequest")),
              "note":"Aggregator reference quote for this token pair; not a quote isolated to the observed pool and not an arbitrage profit estimate."})
        except urllib.error.HTTPError as exc:
            result.update({"status":"no_route" if exc.code in (400,404,422) else "error",
                           "http_status":exc.code,"error":type(exc).__name__+": "+str(exc)[:220]})
            if result["status"]=="error":
                errors.append(product_id+": "+result["error"])
                if exc.code==429:
                    rate_limited=True
        except ValueError as exc:
            result.update({"status":"skipped_price_or_quote","reason":str(exc)[:220]})
            skipped+=1
        except Exception as exc:
            result.update({"status":"error","error":type(exc).__name__+": "+str(exc)[:220]})
            errors.append(product_id+": "+result["error"])
        out.append({"source":"lifi-quote","chain_key":"polygon","protocol":result.get("tool") or "lifi-aggregator",
          "product_id":product_id,"status":result["status"],"payload":{"route_quote":result}})
        if rate_limited:
            break
    persisted=store.protocol_observations(run_id,out) if out else 0
    summary={"ok":True,"provider":"LI.FI public quote API","attempted":attempted,
      "persisted":persisted,"quoted":sum(1 for x in out if x["status"]=="quoted"),
      "no_route":sum(1 for x in out if x["status"]=="no_route"),"skipped_price_or_quote":skipped,"errors":errors,"skipped_fresh":len(recent),"max_quotes_per_run":limit,
      "cache_ttl_hours":ttl_hours,"notional_target_usd":float(notional),"rate_limited":rate_limited,
      "interpretation":"Quotes are executable-route references for token pairs, not pool-isolated prices, transaction simulations, or profit claims."}
    store.artifact(run_id,"market_quote_summary","polygon-market-quotes.json",json.dumps(summary,sort_keys=True))
    return summary



def _dexscreener_fallback(store, run_id, min_tvl, min_volume, min_tx):
    """Refresh previously discovered pool addresses when GeckoTerminal is rate-limited."""
    with store.connect() as conn:
        previous=conn.execute("""SELECT product_id,protocol,status,tvl_usd,payload FROM protocol_observations
          WHERE source='geckoterminal' AND chain_key='polygon'
            AND run_id=(SELECT run_id FROM protocol_observations WHERE source='geckoterminal'
                        AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1)""").fetchall()
    rows=[]
    for product_id,protocol,status,tvl,payload in previous:
        payload=payload if isinstance(payload,dict) else json.loads(payload)
        rows.append({"source":"dexscreener","chain_key":"polygon","protocol":protocol,
          "product_id":product_id,"contract_address":product_id,"status":status,"tvl_usd":tvl,"payload":payload})
    if not rows:
        return {"ok":False,"fallback_used":False,"pools_observed":0,"screened_candidates":0,
                "persisted":0,"errors":["No prior pool addresses available for DexScreener fallback"]}
    cross=corroborate_with_dexscreener(rows)
    refreshed=[]
    for row in rows:
        market=row["payload"].get("cross_source") or {}
        if not market.get("matched"): continue
        liquidity=market.get("liquidity_usd"); volume=market.get("volume_24h_usd")
        tx=market.get("transactions_24h") or {}
        buys=tx.get("buys") or 0; sells=tx.get("sells") or 0; total=buys+sells
        checks={"liquidity":liquidity is not None and liquidity>=min_tvl,
                "volume":volume is not None and volume>=min_volume,"activity":total>=min_tx}
        row["tvl_usd"]=liquidity
        row["protocol"]=str(market.get("dex_id") or row["protocol"])
        row["status"]="candidate" if all(checks.values()) else "observed"
        row["payload"].update({"reserve_in_usd":liquidity,"volume_usd_24h":volume,
          "transactions_24h":{"buys":buys,"sells":sells,"total":total},
          "source_endpoint":"DexScreener fallback","source_fallback":"dexscreener",
          "screening":{"thresholds":{"tvl_usd":min_tvl,"volume_24h_usd":min_volume,"transactions_24h":min_tx},
            "checks":checks,"candidate_is_not_profitability_claim":True}})
        refreshed.append(row)
    verification=verify_pool_contracts(refreshed) if refreshed else {"checked":0,"verified":0,"failed":0,"unavailable":0}
    persisted=store.protocol_observations(run_id,refreshed) if refreshed else 0
    return {"ok":bool(refreshed),"fallback_used":True,"source":"DexScreener public API",
      "pools_observed":len(refreshed),"screened_candidates":sum(1 for x in refreshed if x["status"]=="candidate"),
      "contract_verification":verification,"dexscreener":cross,"persisted":persisted,"errors":cross["errors"],
      "interpretation":"Fallback refresh of previously discovered pool addresses; not a complete new-pool discovery pass."}



def _token_info(value):
    if isinstance(value, str):
        address=value
        return {"address":address.lower() if re.fullmatch(r"0x[a-fA-F0-9]{40}",address) else None}
    if not isinstance(value,dict):
        return {"address":None}
    address=value.get("id") or value.get("address") or value.get("token_address")
    if isinstance(address,str) and not re.fullmatch(r"0x[a-fA-F0-9]{40}",address):
        match=re.search(r"(0x[a-fA-F0-9]{40})$",address)
        address=match.group(1) if match else None
    return {"address":address.lower() if address else None,
            "symbol":value.get("symbol"),"name":value.get("name"),
            "decimals":value.get("decimals"),
            "price_usd":_number(value.get("price_usd") or value.get("priceUsd") or value.get("price"))}


def normalize_dexpaprika_pools(payload, endpoint, min_tvl, min_volume, min_transactions):
    results=payload.get("results") if isinstance(payload,dict) else None
    if not isinstance(results,list):
        raise ValueError("DexPaprika response did not contain results[]")
    rows=[]
    for item in results:
        if not isinstance(item,dict):
            continue
        address=item.get("id") or item.get("pool_address") or item.get("pool_id") or item.get("address")
        if not isinstance(address,str) or not re.fullmatch(r"0x[a-fA-F0-9]{40}",address):
            continue
        tokens=item.get("tokens") or []
        if isinstance(tokens,list) and len(tokens)>=2:
            base_info,quote_info=_token_info(tokens[0]),_token_info(tokens[1])
        else:
            base_info=_token_info(item.get("token_0") or item.get("token0") or item.get("base_token"))
            quote_info=_token_info(item.get("token_1") or item.get("token1") or item.get("quote_token"))
        base,quote=base_info.get("address"),quote_info.get("address")
        if not base or not quote or base==quote:
            continue
        base_symbol=base_info.get("symbol") or item.get("token_0_symbol")
        quote_symbol=quote_info.get("symbol") or item.get("token_1_symbol")
        # DexPaprika's pool-level price_usd is not guaranteed to map to tokens[0].
        # Only accept explicitly token-scoped prices here; DexScreener fills missing values later.
        base_price=base_info.get("price_usd") or _number(item.get("price_0_usd") or item.get("token_0_price_usd"))
        quote_price=quote_info.get("price_usd") or _number(item.get("price_1_usd") or item.get("token_1_price_usd"))
        if (base_price is not None and base_price<=0) or (quote_price is not None and quote_price<=0):
            continue
        liquidity=_number(item.get("liquidity_usd") or item.get("reserve_in_usd") or item.get("tvl_usd"))
        volume=_number(item.get("volume_usd_24h") or item.get("volume_24h_usd"))
        tx=item.get("transactions_24h") or item.get("txns_24h") or {}
        if isinstance(tx,dict):
            buys=_number(tx.get("buys")) or 0
            sells=_number(tx.get("sells")) or 0
            total=_number(tx.get("total")) or (buys+sells)
        else:
            buys=sells=0
            total=_number(tx) or 0
        dex=item.get("dex_id") or item.get("dex_name") or item.get("dex") or "unknown-dex"
        checks={"liquidity":liquidity is not None and liquidity>=min_tvl,
                "volume":volume is not None and volume>=min_volume,
                "activity":total>=min_transactions}
        rows.append({"source":"dexpaprika","chain_key":"polygon","protocol":str(dex),
            "product_id":address.lower(),"contract_address":address.lower(),
            "status":"candidate" if all(checks.values()) else "observed","tvl_usd":liquidity,
            "payload":{"pool_address":address.lower(),"dex_id":str(dex),
                "base_token_address":base,"quote_token_address":quote,
                "base_token_symbol":base_symbol,"quote_token_symbol":quote_symbol,
                "base_token_price_usd":base_price,"quote_token_price_usd":quote_price,
                "reserve_in_usd":liquidity,"volume_usd_24h":volume,
                "transactions_24h":{"buys":buys,"sells":sells,"total":total},
                "pool_created_at":item.get("created_at"),"source_endpoint":endpoint,
                "source_discovery":"DexPaprika public API",
                "screening":{"thresholds":{"tvl_usd":min_tvl,"volume_24h_usd":min_volume,
                    "transactions_24h":min_transactions},"checks":checks,
                    "candidate_is_not_profitability_claim":True}}})
    return rows


def collect_dexpaprika_pools(store, run_id, min_tvl, min_volume, min_transactions):
    endpoint=("https://api.dexpaprika.com/networks/polygon/pools/search?"
        +urlencode({"limit":100,"order_by":"volume_usd_24h","sort":"desc",
                    "liquidity_usd_min":min_tvl,"volume_usd_24h_min":min_volume,
                    "txns_24h_min":min_transactions}))
    try:
        payload=_get(endpoint,timeout=25)
        body=json.dumps(payload,sort_keys=True,separators=(",",":"))
        store.artifact(run_id,"source_snapshot","dexpaprika-polygon-raw.json",body)
        rows=normalize_dexpaprika_pools(payload,endpoint,min_tvl,min_volume,min_transactions)
        raw_count=len(payload.get("results") or [])
        if raw_count and not rows:
            sample=(payload.get("results") or [{}])[0]
            raise ValueError("DexPaprika pools returned but none normalized; first_pool="+json.dumps(sample,sort_keys=True)[:1800])
        return {"ok":True,"source":"DexPaprika public API","pools_observed":len(rows),
                "raw_result_count":raw_count,"has_next_page":bool(payload.get("has_next_page")),
                "persisted_snapshot":True,"body":body,"rows":rows,"errors":[]}
    except Exception as exc:
        return {"ok":False,"source":"DexPaprika public API","pools_observed":0,
                "errors":[type(exc).__name__+": "+str(exc)[:220]],"rows":[]}



def collect_market_discovery(store, run_id, chain_key="polygon"):
    if chain_key!="polygon":
        return {"ok":True,"skipped":True,"reason":"GeckoTerminal adapter is currently Polygon-specific"}
    min_tvl=float(os.getenv("POOL_MIN_TVL_USD","50000"))
    min_volume=float(os.getenv("POOL_MIN_VOLUME_24H_USD","100000"))
    min_tx=int(os.getenv("POOL_MIN_TRANSACTIONS_24H","100"))
    # Two pages broaden the pool universe without turning the public API into a high-rate dependency.
    page_count=max(1,min(5,int(os.getenv("GECKO_TERMINAL_PAGES","2"))))
    disable_gecko=os.getenv("KRATOS_SCALPER_DISABLE_GECKO_TERMINAL","false").strip().lower() in ("1","true","yes","on")
    endpoints=[] if disable_gecko else [BASE+f"/pools?page={page}&sort=h24_volume_usd_desc&include=base_token,quote_token,dex"
               for page in range(1,page_count+1)]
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
    dexp=collect_dexpaprika_pools(store,run_id,
        float(os.getenv("OPPORTUNITY_MIN_POOL_TVL_USD","500")),
        float(os.getenv("OPPORTUNITY_MIN_POOL_VOLUME_24H_USD","250")),
        int(os.getenv("OPPORTUNITY_MIN_POOL_TRANSACTIONS_24H","10")))
    if dexp.get("ok"):
        known={r["product_id"]:r for r in rows}
        for discovered in dexp.get("rows",[]):
            prior=known.get(discovered["product_id"])
            if prior:
                prior["payload"]["dexpaprika_crosscheck"]={
                    "source":"DexPaprika","liquidity_usd":discovered["tvl_usd"],
                    "volume_24h_usd":discovered["payload"].get("volume_usd_24h"),
                    "base_token_price_usd":discovered["payload"].get("base_token_price_usd"),
                    "quote_token_price_usd":discovered["payload"].get("quote_token_price_usd"),
                    "dex_id":discovered["payload"].get("dex_id")}
                prior["payload"]["independent_discovery_sources"]=["GeckoTerminal","DexPaprika"]
            else:
                rows.append(discovered)
                known[discovered["product_id"]]=discovered
    else:
        errors.extend(["DexPaprika: "+e for e in dexp.get("errors",[])])
    if not rows:
        fallback=_dexscreener_fallback(store,run_id,min_tvl,min_volume,min_tx)
        fallback["chain_key"]="polygon"
        fallback["geckoterminal_errors"]=errors
        store.artifact(run_id,"market_discovery_summary","polygon-market-discovery.json",json.dumps(fallback,sort_keys=True))
        if fallback.get("ok"): return fallback
    verification=verify_pool_contracts(rows) if rows else {"checked":0,"verified":0,"failed":0,"unavailable":0}
    cross_source=corroborate_with_dexscreener(rows) if rows else {"matched":0,"corroborated":0,"errors":[]}
    errors.extend(cross_source["errors"])
    persisted=store.protocol_observations(run_id,rows) if rows else 0
    summary={"ok":bool(snapshots or dexp.get("ok")) and not (errors and not rows),"chain_key":"polygon",
      "source":"GeckoTerminal + DexPaprika discovery; DexScreener corroboration",
      "endpoints":snapshots,"dexpaprika":{k:v for k,v in dexp.items() if k not in ("body","rows")},
      "pools_observed":len(rows),
      "screened_candidates":sum(1 for row in rows if row["status"]=="candidate"),
      "low_capital_pool_leads":sum(1 for row in rows if row["payload"].get("contract_verification",{}).get("status")=="verified" and row["status"]!="candidate"),
      "contract_verification":verification,"dexscreener":cross_source,
      "thresholds":{"min_tvl_usd":min_tvl,"min_volume_24h_usd":min_volume,"min_transactions_24h":min_tx},
      "persisted":persisted,"errors":errors,
      "interpretation":"A candidate passed market-activity thresholds only. No route quote, executable size, slippage, gas, MEV or net profit has been established."}
    store.artifact(run_id,"market_discovery_summary","polygon-market-discovery.json",
                   json.dumps(summary,sort_keys=True))
    return summary
