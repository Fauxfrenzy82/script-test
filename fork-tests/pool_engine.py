"""Pool-specific Polygon quote and cross-pool micro-arbitrage research.

Read-only eth_call only. No signer, approvals, private keys, or transaction submission.
"""
from __future__ import annotations
import json, math, os, time, urllib.request
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from collectors import rpc

CHAIN_ID = 137
PUBLIC_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon-rpc.com",
)
UNISWAP_V3_QUOTER_V2 = "0x61fFE014bA17989E743c5F6cB21bF9697530B21e"
V2_FEE_NUMERATOR = 997
V2_FEE_DENOMINATOR = 1000
V2_GAS_PER_SWAP = 165000
V3_GAS_PER_SWAP = 235000
QUOTE_SIZES_USD = (Decimal("0.50"), Decimal("1"), Decimal("2"), Decimal("5"), Decimal("10"), Decimal("20"), Decimal("50"))
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"

def _hex_int(value):
    return int(value, 16) if isinstance(value, str) and value.startswith("0x") else int(value)

def _word(value):
    return value.lower().removeprefix("0x").rjust(64, "0")

def _address_word(address):
    if not isinstance(address, str) or len(address) != 42 or not address.startswith("0x"):
        raise ValueError("invalid EVM address")
    return _word(address)

def _call(url, to, data, block="latest"):
    return rpc(url, "eth_call", [{"to": to, "data": data}, block])

def _decode_address(result):
    raw = result.removeprefix("0x")
    if len(raw) < 64: raise ValueError("short address response")
    return "0x" + raw[-40:]

def _decode_words(result):
    raw = result.removeprefix("0x")
    if len(raw) < 64: raise ValueError("short ABI response")
    return [int(raw[i:i+64], 16) for i in range(0, len(raw)-63, 64)]

def _token_decimals(url, token, cache):
    if token not in cache:
        raw = _call(url, token, "0x313ce567")
        decimals = _hex_int(raw)
        if not 0 <= decimals <= 36: raise ValueError("token decimals outside supported range")
        cache[token] = decimals
    return cache[token]

def _v2_state(url, pool):
    token0 = _decode_address(_call(url, pool, "0x0dfe1681"))
    token1 = _decode_address(_call(url, pool, "0xd21220a7"))
    reserves = _decode_words(_call(url, pool, "0x0902f1ac"))
    if len(reserves) < 2 or reserves[0] <= 0 or reserves[1] <= 0:
        raise ValueError("V2 pool has empty reserves")
    return {"kind":"v2","token0":token0,"token1":token1,"reserve0":reserves[0],"reserve1":reserves[1],
            "gas_units":V2_GAS_PER_SWAP,"fee_bps":30}

def _v3_state(url, pool):
    token0 = _decode_address(_call(url, pool, "0x0dfe1681"))
    token1 = _decode_address(_call(url, pool, "0xd21220a7"))
    fee = _hex_int(_call(url, pool, "0xddca3f43"))
    if not 0 < fee < 1000000: raise ValueError("invalid V3 pool fee")
    return {"kind":"uniswap-v3","token0":token0,"token1":token1,"fee":fee,
            "gas_units":V3_GAS_PER_SWAP,"fee_bps":fee/100}

def _v2_amount_out(state, token_in, amount_in):
    if token_in.lower() == state["token0"].lower():
        reserve_in, reserve_out = state["reserve0"], state["reserve1"]
    elif token_in.lower() == state["token1"].lower():
        reserve_in, reserve_out = state["reserve1"], state["reserve0"]
    else: raise ValueError("input token is not in pool")
    amount_with_fee = amount_in * V2_FEE_NUMERATOR
    return (amount_with_fee * reserve_out) // (reserve_in * V2_FEE_DENOMINATOR + amount_with_fee)

def _v3_amount_out(url, pool, state, token_in, token_out, amount_in):
    selector = "0xc6a5026a"  # quoteExactInputSingle((address,address,uint256,uint24,uint160))
    tuple_data = _address_word(token_in) + _address_word(token_out) + _word(amount_in) + _word(state["fee"]) + _word(0)
    result = _call(url, UNISWAP_V3_QUOTER_V2, selector + tuple_data)
    words = _decode_words(result)
    if not words or words[0] <= 0: raise ValueError("V3 quoter returned no output")
    return words[0]

def _quote(url, pool, state, token_in, token_out, amount_in):
    if amount_in <= 0: return 0
    if state["kind"] == "v2": return _v2_amount_out(state, token_in, amount_in)
    return _v3_amount_out(url, pool, state, token_in, token_out, amount_in)

def _public_rpc():
    configured = os.getenv("POLYGON_RPC_URL")
    urls = ([configured] if configured else []) + list(PUBLIC_RPCS)
    errors=[]
    for url in dict.fromkeys(x for x in urls if x):
        try:
            chain_id = _hex_int(rpc(url,"eth_chainId"))
            if chain_id == CHAIN_ID: return url, errors
            errors.append("chain_id_mismatch")
        except Exception as exc:
            errors.append(type(exc).__name__)
    return None, errors

def _native_price_usd():
    url = "https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token"
    req=urllib.request.Request(url,headers={"Accept":"application/json","User-Agent":"KRATOS-research/2.0"})
    with urllib.request.urlopen(req,timeout=15) as response:
        payload=json.loads(response.read().decode())
    coin=(payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}
    price=Decimal(str(coin.get("price") or 0))
    if price <= 0: raise ValueError("POL/USD price unavailable")
    return price, coin.get("timestamp")

def _load_candidates(store):
    with store.connect() as conn:
        rows=conn.execute("""SELECT DISTINCT ON (p.product_id)
            p.product_id,p.protocol,p.tvl_usd,p.payload,p.observed_at
          FROM protocol_observations p
          WHERE p.source='geckoterminal' AND p.chain_key='polygon' AND p.status='candidate'
            AND p.run_id=(SELECT run_id FROM protocol_observations
              WHERE source='geckoterminal' AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1)
          ORDER BY p.product_id,p.observed_at DESC""").fetchall()
    out=[]
    for product_id,protocol,tvl,payload,observed_at in rows:
        if not isinstance(payload,dict):
            try: payload=json.loads(payload)
            except Exception: continue
        if payload.get("contract_verification",{}).get("status")!="verified": continue
        if not payload.get("cross_source",{}).get("corroborated"): continue
        base=payload.get("base_token_address"); quote=payload.get("quote_token_address")
        base_price=payload.get("base_token_price_usd"); quote_price=payload.get("quote_token_price_usd")
        if not base or not quote or not base_price or not quote_price: continue
        out.append({"pool":product_id,"protocol":protocol,"tvl":tvl,"payload":payload,
                    "base":base,"quote":quote,"base_price":Decimal(str(base_price)),
                    "quote_price":Decimal(str(quote_price)),"observed_at":observed_at})
    return sorted(out,key=lambda x: float(x.get("tvl") or 0),reverse=True)[:max(2,int(os.getenv("POOL_ENGINE_MAX_POOLS","12")))]

def _state_for(url, candidate):
    protocol=(candidate.get("protocol") or "").lower()
    # Only known standard V2 pools and Uniswap V3 pools are enabled. Algebra is intentionally
    # excluded until its deployed Quoter ABI is verified against Polygon bytecode.
    if "uniswap" in protocol and "v3" in protocol:
        return _v3_state(url,candidate["pool"])
    if "quickswap" in protocol and ("v2" in protocol or protocol == "quickswap"):
        return _v2_state(url,candidate["pool"])
    return None

def _usd_amount_to_raw(usd, price, decimals):
    return int((usd / price) * (Decimal(10) ** decimals))

def _raw_to_decimal(raw, decimals):
    return Decimal(raw) / (Decimal(10) ** decimals)

def _gas_cost_usd(gas_units, gas_price_wei, pol_price):
    return (Decimal(gas_units) * Decimal(gas_price_wei) / Decimal(10**18)) * pol_price

def _safe_float(value):
    try:
        result=float(value)
        return result if math.isfinite(result) else None
    except (TypeError,ValueError,InvalidOperation):
        return None

def collect_pool_opportunities(store, run_id, chain_key="polygon"):
    """Quote each supported pool on-chain and compare two-pool round trips at micro sizes."""
    if chain_key != "polygon":
        return {"ok":True,"skipped":True,"reason":"pool quote adapters currently support Polygon"}
    url, rpc_errors = _public_rpc()
    if not url:
        result={"ok":False,"reason":"no public Polygon RPC endpoint passed chain-id validation","rpc_errors":rpc_errors}
        store.artifact(run_id,"pool_engine_summary","polygon-pool-engine.json",json.dumps(result))
        return result
    try:
        pol_price, pol_price_ts = _native_price_usd()
        gas_price = _hex_int(rpc(url,"eth_gasPrice"))
        candidates=_load_candidates(store)
        if not candidates:
            result={"ok":True,"pools_loaded":0,"quotes":0,"opportunities":0,
                    "reason":"No pool passed code verification and independent market corroboration"}
            store.artifact(run_id,"pool_engine_summary","polygon-pool-engine.json",json.dumps(result))
            return result
        decimals={}
        states={}; state_errors=[]
        for item in candidates:
            try:
                state=_state_for(url,item)
                if not state: continue
                # Confirm on-chain token identity agrees with GeckoTerminal's token relationship.
                if {state["token0"].lower(),state["token1"].lower()} != {item["base"].lower(),item["quote"].lower()}:
                    raise ValueError("on-chain pool token identity differs from discovery source")
                state["decimals0"]=_token_decimals(url,state["token0"],decimals)
                state["decimals1"]=_token_decimals(url,state["token1"],decimals)
                item["state"]=state
                states[item["pool"].lower()]=item
            except Exception as exc:
                state_errors.append({"pool":item["pool"],"error":type(exc).__name__+": "+str(exc)[:160]})
        pool_rows=[]
        # Pool-specific quote ladder. The quote result is a real eth_call at latest state.
        for item in states.values():
            state=item["state"]
            for direction in ((item["base"],item["quote"],item["base_price"],item["quote_price"]),
                              (item["quote"],item["base"],item["quote_price"],item["base_price"])):
                token_in,token_out,price_in,price_out=direction
                in_dec=decimals[token_in]; out_dec=decimals[token_out]
                for size in QUOTE_SIZES_USD:
                    raw_in=_usd_amount_to_raw(size,price_in,in_dec)
                    if raw_in <= 0: continue
                    try:
                        raw_out=_quote(url,item["pool"],state,token_in,token_out,raw_in)
                        out_amount=_raw_to_decimal(raw_out,out_dec)
                        out_usd=out_amount*price_out
                        impact_bps=((size-out_usd)/size)*Decimal(10000)
                        pool_rows.append({"source":"pool-quote","chain_key":"polygon","protocol":item["protocol"],
                          "product_id":item["pool"].lower(),"contract_address":item["pool"],"status":"quoted",
                          "tvl_usd":item["tvl"],"payload":{"adapter":state["kind"],"token_in":token_in,
                          "token_out":token_out,"input_usd":str(size),"input_raw":str(raw_in),
                          "output_raw":str(raw_out),"output_amount":str(out_amount),"output_usd_reference":str(out_usd),
                          "price_impact_bps_reference":str(impact_bps),"fee_bps":state.get("fee_bps"),
                          "gas_units_estimate":state["gas_units"],"quote_block":"latest",
                          "source":"on-chain eth_call","not_a_profit_claim":True}})
                    except Exception as exc:
                        pool_rows.append({"source":"pool-quote","chain_key":"polygon","protocol":item["protocol"],
                          "product_id":item["pool"].lower(),"contract_address":item["pool"],"status":"quote_error",
                          "payload":{"adapter":state["kind"],"token_in":token_in,"token_out":token_out,
                          "input_usd":str(size),"error":type(exc).__name__+": "+str(exc)[:180]}})
        # Cross-pool round trips: buy the quote asset on one pool, sell it back on another.
        opportunity_rows=[]
        pairs={}
        for item in states.values():
            key=tuple(sorted((item["base"].lower(),item["quote"].lower())))
            pairs.setdefault(key,[]).append(item)
        for group in pairs.values():
            if len(group)<2: continue
            for buy in group:
                for sell in group:
                    if buy["pool"]==sell["pool"]: continue
                    for size in QUOTE_SIZES_USD:
                        base=buy["base"]; quote=buy["quote"]
                        base_dec=decimals[base]; quote_dec=decimals[quote]
                        raw_in=_usd_amount_to_raw(size,buy["base_price"],base_dec)
                        if raw_in<=0: continue
                        try:
                            raw_quote=_quote(url,buy["pool"],buy["state"],base,quote,raw_in)
                            raw_back=_quote(url,sell["pool"],sell["state"],quote,base,raw_quote)
                            final_base=_raw_to_decimal(raw_back,base_dec)
                            input_base=_raw_to_decimal(raw_in,base_dec)
                            gross=(final_base-input_base)*buy["base_price"]
                            gas_units=buy["state"]["gas_units"]+sell["state"]["gas_units"]
                            gas_usd=_gas_cost_usd(gas_units,gas_price,pol_price)
                            # Add 25% gas headroom for intrinsic/outer execution and a 5 bps MEV haircut.
                            buffered_gas=gas_usd*Decimal("1.25")
                            mev_buffer=size*Decimal("0.0005")
                            net=gross-buffered_gas-mev_buffer
                            if gross <= 0: continue
                            status="net_positive_estimate" if net>0 else "gross_spread_erased_by_costs"
                            opportunity_rows.append({"source":"pool-arbitrage","chain_key":"polygon",
                              "protocol":str(buy["protocol"])+" → "+str(sell["protocol"]),
                              "product_id":buy["pool"].lower()+":"+sell["pool"].lower(),"status":status,
                              "tvl_usd":min(Decimal(str(buy["tvl"] or 0)),Decimal(str(sell["tvl"] or 0))),
                              "payload":{"route":"two-pool round trip","buy_pool":buy["pool"],"sell_pool":sell["pool"],
                              "token_in":base,"intermediate_token":quote,"input_usd":str(size),
                              "gross_spread_usd":str(gross),"estimated_gas_usd":str(gas_usd),
                              "gas_buffered_usd":str(buffered_gas),"mev_buffer_usd":str(mev_buffer),
                              "net_estimate_usd":str(net),"gas_price_wei":str(gas_price),
                              "native_token_price_usd":str(pol_price),"native_price_timestamp":pol_price_ts,
                              "gas_units_estimate":gas_units,"quote_source":"pool-specific eth_call",
                              "simulation_required":True,"atomic_execution_required":True,
                              "execution_status":"research_only_no_transaction_built",
                              "not_a_profit_guarantee":True}})
                        except Exception as exc:
                            state_errors.append({"route":buy["pool"]+":"+sell["pool"],
                                                 "error":type(exc).__name__+": "+str(exc)[:160]})
        persisted=store.protocol_observations(run_id,pool_rows+opportunity_rows)
        positives=sum(1 for x in opportunity_rows if x["status"]=="net_positive_estimate")
        result={"ok":True,"chain_key":"polygon","rpc_host":url.split("/")[2],"pools_loaded":len(candidates),
          "supported_pools":len(states),"unsupported_pools":len(candidates)-len(states),
          "pool_quotes":len(pool_rows),"pool_quote_errors":sum(1 for x in pool_rows if x["status"]!="quoted"),
          "cross_pool_routes":len(opportunity_rows),"net_positive_estimates":positives,
          "persisted":persisted,"trade_sizes_usd":[str(x) for x in QUOTE_SIZES_USD],
          "gas_price_wei":str(gas_price),"pol_usd":str(pol_price),"state_errors":state_errors[:30],
          "limitations":["Only QuickSwap V2 and Uniswap V3 adapters are enabled.",
            "Cross-pool route is an indicative two-swap round trip, not atomic execution calldata.",
            "Gas is conservatively estimated; no fork simulation, MEV auction, or execution has occurred.",
            "Pool prices are quoted with eth_call; reference USD prices value output only.",
            "No wallet key, signer, approval, or transaction submission is used."]}
        store.artifact(run_id,"pool_engine_summary","polygon-pool-engine.json",json.dumps(result,sort_keys=True,default=str))
        return result
    except Exception as exc:
        result={"ok":False,"error":type(exc).__name__+": "+str(exc)[:400]}
        store.artifact(run_id,"pool_engine_error","polygon-pool-engine-error.json",json.dumps(result))
        return result
