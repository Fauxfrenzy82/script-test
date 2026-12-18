"""Guarded Morpho Blue flash-loan DEX-cycle execution planner for Polygon."""
from __future__ import annotations
import json, math, os, time
from decimal import Decimal, ROUND_CEILING
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from wallet_keys import resolve_polygon_execution_key
from private_tx import private_submission_status, send_private_raw_transaction

CHAIN_ID=137
MORPHO=Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67")
QUOTER=Web3.to_checksum_address("0x61fFE014bA17989E743c5F6cB21bF9697530B21e")
UNISWAP_V3_ROUTER=Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
V2_ROUTERS={
 "quickswap":"0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff",
 "quickswap-v2":"0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff",
 "quickswap_v2":"0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff",
 "sushi":"0x1b02dA8Cb0d097eB8D57A175b88c7D8b47997506",
 "sushiswap":"0x1b02dA8Cb0d097eB8D57A175b88c7D8b47997506",
}
TOKEN_ABI=[
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]}
]
POOL_ABI=[
 {"type":"function","name":"token0","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"token1","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"getReserves","stateMutability":"view","inputs":[],"outputs":[{"type":"uint112"},{"type":"uint112"},{"type":"uint32"}]}
]
QUOTER_ABI=[{"type":"function","name":"quoteExactInputSingle","stateMutability":"nonpayable",
 "inputs":[{"name":"params","type":"tuple","components":[{"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"},
 {"name":"amountIn","type":"uint256"},{"name":"fee","type":"uint24"},{"name":"sqrtPriceLimitX96","type":"uint160"}]}],
 "outputs":[{"type":"uint256"},{"type":"uint160"},{"type":"uint32"},{"type":"uint256"}]}]
EXECUTOR_ABI=[
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"paused","stateMutability":"view","inputs":[],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedToken","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedRouterVenue","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"executeArbitrage","stateMutability":"nonpayable",
  "inputs":[{"name":"plan","type":"tuple","components":[
   {"name":"flashAsset","type":"address"},{"name":"flashAmount","type":"uint256"},{"name":"minProfit","type":"uint256"},
   {"name":"deadline","type":"uint256"},{"name":"hops","type":"tuple[]","components":[
    {"name":"router","type":"address"},{"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"},
    {"name":"venue","type":"uint8"},{"name":"fee","type":"uint24"},{"name":"amountOutMinimum","type":"uint256"}]}]}],"outputs":[]},
 {"type":"event","name":"ArbitrageExecuted","anonymous":False,"inputs":[
  {"indexed":True,"name":"asset","type":"address"},{"indexed":False,"name":"flashAmount","type":"uint256"},
  {"indexed":False,"name":"amountOut","type":"uint256"},{"indexed":False,"name":"realisedProfit","type":"uint256"},
  {"indexed":False,"name":"hops","type":"uint256"},{"indexed":False,"name":"planHash","type":"bytes32"}]}
]
DDL="""
CREATE TABLE IF NOT EXISTS morpho_arbitrage_attempts (
 attempt_id bigserial PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now(),
 opportunity_id text NOT NULL,asset text NOT NULL,flash_amount numeric(78,0) NOT NULL,
 status text NOT NULL,tx_hash text UNIQUE,block_number bigint,gas_used numeric(78,0),
 gas_cost_wei numeric(78,0),realised_profit_token numeric(78,0),net_profit_usd numeric,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
"""

def _enabled():
    return os.getenv("KRATOS_ARBITRAGE_EXECUTION_ENABLED","false").strip().lower() in ("1","true","yes","on")

def _executor_address(store):
    value=os.getenv("KRATOS_MORPHO_ARBITRAGE_EXECUTOR_ADDRESS")
    if value:return Web3.to_checksum_address(value)
    with store.connect() as conn,conn.cursor() as cur:
        cur.execute("SELECT contract_address FROM contract_deployments WHERE contract_key='morpho_arbitrage' AND chain_id=137 AND status='verified' ORDER BY deployed_at DESC LIMIT 1")
        row=cur.fetchone()
    return Web3.to_checksum_address(row[0]) if row else None

def arbitrage_execution_readiness(store):
    address=_executor_address(store);key,source=resolve_polygon_execution_key();missing=[]
    if not address:missing.append("verified Morpho arbitrage executor deployment")
    if not key:missing.append("Polygon execution signing key")
    if not os.getenv("POLYGON_RPC_URL"):missing.append("Polygon RPC")
    if not _enabled():missing.append("KRATOS_ARBITRAGE_EXECUTION_ENABLED is off")
    private_status=private_submission_status()
    if not private_status["ok"]:missing.append("Polygon private transaction submission: "+private_status["reason"])
    return {"ok":not missing,"enabled":_enabled(),"executor_address":address,"signer_key_source":source,
            "missing":missing,"broadcast":False}

def _router(dex,quote_type):
    name=str(dex or "").lower()
    if quote_type=="constant_product_v2":
        address=V2_ROUTERS.get(name)
        return (Web3.to_checksum_address(address),0) if address else (None,None)
    if quote_type=="uniswap_v3_quoter_v2" and ("uniswap" in name):
        return UNISWAP_V3_ROUTER,1
    return None,None

def _quote(w3,pool_address,quote_type,token_in,token_out,amount,fee_bps,block,quoter):
    if quote_type=="constant_product_v2":
        pool=w3.eth.contract(address=Web3.to_checksum_address(pool_address),abi=POOL_ABI)
        token0=Web3.to_checksum_address(pool.functions.token0().call(block_identifier=block))
        token1=Web3.to_checksum_address(pool.functions.token1().call(block_identifier=block))
        r0,r1,_=pool.functions.getReserves().call(block_identifier=block)
        fee=int(fee_bps)
        if token_in.lower()==token0.lower():rin,rout=int(r0),int(r1)
        elif token_in.lower()==token1.lower():rin,rout=int(r1),int(r0)
        else:raise ValueError("pool token mismatch")
        amount_fee=amount*(10000-fee);den=rin*10000+amount_fee
        return amount_fee*rout//den,0
    if quote_type=="uniswap_v3_quoter_v2":
        fee=int(Decimal(str(fee_bps))*100)
        result=quoter.functions.quoteExactInputSingle((token_in,token_out,amount,fee,0)).call(block_identifier=block)
        return int(result[0]),int(result[3])
    raise ValueError("scanner route uses an executor-unsupported AMM adapter")

def execute_arbitrage_candidates(store,limit=2):
    with store.connect() as conn:conn.execute(DDL)
    readiness=arbitrage_execution_readiness(store)
    if _enabled() and not private_submission_status()["ok"]:
        return {"ok":True,"enabled":True,"broadcast":False,"readiness":readiness,"attempted":0}
    address=readiness.get("executor_address")
    if not address or not os.getenv("POLYGON_RPC_URL"):
        return {"ok":True,"enabled":_enabled(),"broadcast":False,"readiness":readiness,"attempted":0}
    key,key_source=resolve_polygon_execution_key()
    if not key:return {"ok":True,"enabled":_enabled(),"broadcast":False,"readiness":readiness,"attempted":0}
    w3=Web3(Web3.HTTPProvider(os.getenv("POLYGON_RPC_URL"),request_kwargs={"timeout":20}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
    if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID:return {"ok":False,"error":"Polygon RPC unavailable or wrong chain","broadcast":False}
    account=w3.eth.account.from_key(key)
    executor=w3.eth.contract(address=address,abi=EXECUTOR_ABI)
    if not w3.eth.get_code(address):return {"ok":False,"error":"Morpho arbitrage executor has no bytecode","broadcast":False}
    owner=Web3.to_checksum_address(executor.functions.owner().call())
    if owner.lower()!=account.address.lower():return {"ok":True,"broadcast":False,"reason":"signer does not match arbitrage executor owner"}
    if executor.functions.paused().call():return {"ok":True,"broadcast":False,"reason":"arbitrage executor is paused"}
    quoter=w3.eth.contract(address=QUOTER,abi=QUOTER_ABI)
    try:
        import requests
        res=requests.get("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=12)
        res.raise_for_status();pol_usd=Decimal(str(res.json()["coins"]["coingecko:polygon-ecosystem-token"]["price"]))
    except Exception:return {"ok":True,"broadcast":False,"reason":"current POL/USD price unavailable"}
    gas_cap=int(os.getenv("MORPHO_MAX_GAS_PRICE_WEI","100000000000"))
    max_gas_usd=Decimal(os.getenv("MORPHO_MAX_GAS_USD","1.5"))
    min_net_usd=Decimal(os.getenv("MORPHO_MIN_NET_PROFIT_USD","5"))
    with store.connect() as conn,conn.cursor() as cur:
        cur.execute("""SELECT product_id,payload,observed_at FROM protocol_observations
          WHERE source='cycle-arbitrage' AND chain_key='polygon' AND status='indicative_positive'
          AND observed_at>now()-interval '3 minutes'
          AND (payload->>'net_profit_estimate_usd')::numeric >= %s
          ORDER BY (payload->>'net_profit_estimate_usd')::numeric DESC LIMIT %s""",(str(min_net_usd),max(1,min(10,int(limit)))))
        candidates=cur.fetchall()
    outcomes=[];attempted=0
    for opportunity_id,payload,observed_at in candidates:
        try:
            payload=payload if isinstance(payload,dict) else json.loads(payload)
            token_checks=payload.get("token_security") or []
            if not payload.get("token_screen_pass") or not token_checks or any(x.get("status")!="screen_pass" for x in token_checks):
                outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_token_screen"});continue
            hops_raw=payload.get("route") or []
            if len(hops_raw)<2 or len(hops_raw)>4:continue
            start=Web3.to_checksum_address(payload["start_token"])
            amount=int(payload["amount_in_base_units"])
            start_price=Decimal(str(payload["start_token_price_usd"]))
            start_token=w3.eth.contract(address=start,abi=TOKEN_ABI)
            decimals=int(start_token.functions.decimals().call())
            morpho_balance=int(start_token.functions.balanceOf(MORPHO).call())
            if morpho_balance<amount:
                outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_morpho_liquidity","available":str(morpho_balance)});continue
            block=int(w3.eth.block_number);gas_price=int(w3.eth.gas_price)
            if gas_price>gas_cap:
                outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_gas_price","gas_price_wei":gas_price});continue
            route=[];current=start;amount_out=amount
            for item in hops_raw:
                target=Web3.to_checksum_address(item["token_out"])
                pool=Web3.to_checksum_address(item["pool"])
                quote_type=item["type"];dex=item["dex"]
                router,venue=_router(dex,quote_type)
                if not router:raise ValueError("unsupported router mapping for "+str(dex)+"/"+str(quote_type))
                if not executor.functions.allowedToken(current).call() or not executor.functions.allowedToken(target).call():
                    raise ValueError("route token is not allowlisted")
                if int(executor.functions.allowedRouterVenue(router).call())!=venue+1:
                    raise ValueError("route router/venue is not allowlisted")
                fee_bps=item.get("fee_bps")
                quoted,quote_gas=_quote(w3,pool,quote_type,current,target,amount_out,fee_bps,block,quoter)
                if quoted<=0:raise ValueError("fresh route quote is zero")
                fee=int(Decimal(str(fee_bps))*100) if venue==1 else 0
                route.append((router,current,target,venue,fee,max(1,quoted*9900//10000)))
                amount_out=quoted;current=target
            if current.lower()!=start.lower():raise ValueError("route is not a closed cycle")
            gas_limit_guess=21_000+len(route)*220_000
            gas_cost_usd=Decimal(gas_limit_guess*gas_price)/Decimal(10**18)*pol_usd
            if gas_cost_usd>max_gas_usd:
                outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_gas_cost","gas_cost_usd":str(gas_cost_usd)});continue
            provisional=int(((min_net_usd+gas_cost_usd)*Decimal(10**decimals)/start_price).to_integral_value(rounding=ROUND_CEILING))
            deadline=int(time.time())+90
            plan=(start,amount,provisional,deadline,route)
            fn=executor.functions.executeArbitrage(plan)
            gas_estimate=int(fn.estimate_gas({"from":account.address}))
            gas_limit=math.ceil(gas_estimate*1.20)
            gas_cost_usd=Decimal(gas_limit*gas_price)/Decimal(10**18)*pol_usd
            if gas_cost_usd>max_gas_usd:outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_gas_cost","gas_cost_usd":str(gas_cost_usd)});continue
            minimum_profit=int(((min_net_usd+gas_cost_usd)*Decimal(10**decimals)/start_price).to_integral_value(rounding=ROUND_CEILING))
            plan=(start,amount,minimum_profit,deadline,route);fn=executor.functions.executeArbitrage(plan)
            fn.call({"from":account.address,"gas":gas_limit})
            gross_usd=Decimal(amount_out-amount)/Decimal(10**decimals)*start_price
            net_usd=gross_usd-gas_cost_usd
            if net_usd<min_net_usd:
                outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_net_profit","net_profit_usd":str(net_usd)});continue
            item={"opportunity_id":opportunity_id,"status":"simulated","block":block,"asset":start,
              "flash_amount":str(amount),"quoted_output":str(amount_out),"gross_profit_usd":str(gross_usd),
              "gas_cost_usd":str(gas_cost_usd),"net_profit_estimate_usd":str(net_usd),
              "hops":len(route),"execution_enabled":_enabled(),"broadcast":False}
            if _enabled():
                required=gas_limit*gas_price;wallet=int(w3.eth.get_balance(account.address))
                if wallet<required:
                    outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_wallet_gas_balance",
                      "required_gas_wei":str(required),"wallet_balance_wei":str(wallet)});continue
                tx=fn.build_transaction({"from":account.address,"nonce":w3.eth.get_transaction_count(account.address),
                  "chainId":CHAIN_ID,"gas":gas_limit,"gasPrice":gas_price})
                signed=w3.eth.account.sign_transaction(tx,key);tx_hash=send_private_raw_transaction(signed.raw_transaction)
                receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=180)
                if int(receipt.status)!=1:raise RuntimeError("arbitrage receipt reverted")
                until=time.monotonic()+180
                while int(w3.eth.block_number)<int(receipt.blockNumber)+2 and time.monotonic()<until:time.sleep(2)
                if int(w3.eth.block_number)<int(receipt.blockNumber)+2:raise RuntimeError("arbitrage receipt confirmation timeout")
                events=executor.events.ArbitrageExecuted().process_receipt(receipt)
                if len(events)!=1:raise RuntimeError("missing or ambiguous arbitrage event")
                realised=int(events[0]["args"]["realisedProfit"])
                actual_gas=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
                actual_gas_usd=Decimal(actual_gas)/Decimal(10**18)*pol_usd
                realised_usd=Decimal(realised)/Decimal(10**decimals)*start_price
                net_realised=realised_usd-actual_gas_usd
                item.update({"status":"confirmed_profitable" if net_realised>0 else "confirmed_unprofitable",
                  "broadcast":True,"tx_hash":tx_hash.hex(),"block_number":int(receipt.blockNumber),
                  "gas_used":int(receipt.gasUsed),"gas_cost_wei":str(actual_gas),
                  "realised_profit_token":str(realised),"net_profit_usd":str(net_realised)})
                with store.connect() as conn:
                    conn.execute("""INSERT INTO morpho_arbitrage_attempts
                      (opportunity_id,asset,flash_amount,status,tx_hash,block_number,gas_used,gas_cost_wei,
                       realised_profit_token,net_profit_usd,evidence)
                      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                      ON CONFLICT(tx_hash) DO NOTHING""",
                      (opportunity_id,start,str(amount),item["status"],item["tx_hash"],item["block_number"],
                       item["gas_used"],str(actual_gas),str(realised),str(net_realised),json.dumps(item,default=str)))
            outcomes.append(item);attempted+=1
        except Exception as exc:
            outcomes.append({"opportunity_id":opportunity_id,"status":"blocked_or_failed",
              "error":type(exc).__name__+": "+str(exc)[:250]})
    return {"ok":True,"enabled":_enabled(),"broadcast":any(x.get("broadcast") for x in outcomes),
      "attempted":attempted,"outcomes":outcomes,"readiness":readiness}

