"""Guarded Aave V3 Polygon liquidation planner and optional exact-plan executor."""
from __future__ import annotations
import json, math, os, time
from decimal import Decimal, ROUND_CEILING
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from wallet_keys import resolve_polygon_execution_key
from private_tx import private_submission_status, send_private_raw_transaction

CHAIN_ID=137
POOL=Web3.to_checksum_address("0x794a61358D6845594F94dc1DB02A252b5b4814aD")
DATA_PROVIDER=Web3.to_checksum_address("0x243Aa95cAC2a25651eda86e80bEe66114413c43b")
ORACLE=Web3.to_checksum_address("0xb023e699F5A33916Ea823A16485e259257cA8Bd1")
QUOTER=Web3.to_checksum_address("0x61fFE014bA17989E743c5F6cB21bF9697530B21e")
EXECUTOR_ABI=[
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"paused","stateMutability":"view","inputs":[],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedAsset","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"executeLiquidation","stateMutability":"nonpayable",
  "inputs":[{"name":"plan","type":"tuple","components":[
   {"name":"collateralAsset","type":"address"},{"name":"debtAsset","type":"address"},
   {"name":"borrower","type":"address"},{"name":"debtToCover","type":"uint256"},
   {"name":"uniswapFee","type":"uint24"},{"name":"amountOutMinimum","type":"uint256"},
   {"name":"minProfit","type":"uint256"},{"name":"deadline","type":"uint256"}]}],"outputs":[{"type":"uint256"}]},
 {"type":"event","name":"LiquidationExecuted","anonymous":False,"inputs":[
  {"indexed":True,"name":"borrower","type":"address"},{"indexed":True,"name":"debtAsset","type":"address"},
  {"indexed":True,"name":"collateralAsset","type":"address"},{"indexed":False,"name":"debtBorrowed","type":"uint256"},
  {"indexed":False,"name":"flashLoanPremium","type":"uint256"},{"indexed":False,"name":"collateralReceived","type":"uint256"},
  {"indexed":False,"name":"debtAssetSwapOutput","type":"uint256"},{"indexed":False,"name":"realisedProfit","type":"uint256"}]}
]
POOL_ABI=[
 {"type":"function","name":"getUserAccountData","stateMutability":"view","inputs":[{"type":"address"}],
  "outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"}]},
 {"type":"function","name":"FLASHLOAN_PREMIUM_TOTAL","stateMutability":"view","inputs":[],"outputs":[{"type":"uint128"}]}
]
ORACLE_ABI=[{"type":"function","name":"getAssetPrice","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]}]
TOKEN_ABI=[
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]}
]
QUOTER_ABI=[{"type":"function","name":"quoteExactInputSingle","stateMutability":"nonpayable",
 "inputs":[{"name":"params","type":"tuple","components":[{"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"},
 {"name":"amountIn","type":"uint256"},{"name":"fee","type":"uint24"},{"name":"sqrtPriceLimitX96","type":"uint160"}]}],
 "outputs":[{"type":"uint256"},{"type":"uint160"},{"type":"uint32"},{"type":"uint256"}]}]
DDL="""
CREATE TABLE IF NOT EXISTS aave_liquidation_attempts (
 attempt_id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
 borrower_address text NOT NULL, debt_asset text NOT NULL, collateral_asset text NOT NULL,
 status text NOT NULL, tx_hash text UNIQUE, block_number bigint, gas_used numeric(78,0),
 gas_cost_wei numeric(78,0), realised_profit_token numeric(78,0), net_profit_usd numeric,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
"""

def _enabled():
    return os.getenv("KRATOS_AAVE_EXECUTION_ENABLED","false").strip().lower() in ("1","true","yes","on")

def _executor_address(store):
    value=os.getenv("KRATOS_AAVE_EXECUTOR_ADDRESS")
    if value: return Web3.to_checksum_address(value)
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT contract_address FROM contract_deployments WHERE contract_key='aave' AND chain_id=137 AND status='verified' ORDER BY deployed_at DESC LIMIT 1")
        row=cur.fetchone()
    return Web3.to_checksum_address(row[0]) if row else None

def aave_execution_readiness(store):
    missing=[]
    address=_executor_address(store)
    key,source=resolve_polygon_execution_key()
    if not address: missing.append("verified Aave executor deployment")
    if not key: missing.append("Polygon execution signing key")
    if not os.getenv("POLYGON_RPC_URL"): missing.append("Polygon RPC")
    if not _enabled(): missing.append("KRATOS_AAVE_EXECUTION_ENABLED is off")
    private_status=private_submission_status()
    if not private_status["ok"]: missing.append("Polygon private transaction submission: "+private_status["reason"])
    return {"ok":not missing,"enabled":_enabled(),"executor_address":address,"signer_key_source":source,
            "missing":missing,"broadcast":False}

def execute_aave_candidates(store,limit=2):
    with store.connect() as conn: conn.execute(DDL)
    readiness=aave_execution_readiness(store)
    if _enabled() and not private_submission_status()["ok"]:
        return {"ok":True,"enabled":True,"broadcast":False,"readiness":readiness,"attempted":0}
    address=readiness.get("executor_address")
    if not address or not os.getenv("POLYGON_RPC_URL"):
        return {"ok":True,"enabled":_enabled(),"broadcast":False,"readiness":readiness,"attempted":0}
    key,key_source=resolve_polygon_execution_key()
    if not key:
        return {"ok":True,"enabled":_enabled(),"broadcast":False,"readiness":readiness,"attempted":0}
    w3=Web3(Web3.HTTPProvider(os.getenv("POLYGON_RPC_URL"),request_kwargs={"timeout":20}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
    if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID:
        return {"ok":False,"error":"Polygon RPC unavailable or wrong chain","broadcast":False}
    account=w3.eth.account.from_key(key)
    executor=w3.eth.contract(address=address,abi=EXECUTOR_ABI)
    if not w3.eth.get_code(address):
        return {"ok":False,"error":"Aave executor has no runtime bytecode","broadcast":False}
    owner=Web3.to_checksum_address(executor.functions.owner().call())
    if owner.lower()!=account.address.lower():
        return {"ok":True,"broadcast":False,"reason":"signer does not match executor owner","owner":owner,"signer":account.address}
    if executor.functions.paused().call():
        return {"ok":True,"broadcast":False,"reason":"Aave executor is paused"}
    pool=w3.eth.contract(address=POOL,abi=POOL_ABI)
    oracle=w3.eth.contract(address=ORACLE,abi=ORACLE_ABI)
    quoter=w3.eth.contract(address=QUOTER,abi=QUOTER_ABI)
    try:
        import requests
        response=requests.get("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=12)
        response.raise_for_status()
        pol_usd=Decimal(str(response.json()["coins"]["coingecko:polygon-ecosystem-token"]["price"]))
    except Exception:
        return {"ok":True,"broadcast":False,"reason":"current POL/USD price unavailable"}
    gas_cap=int(os.getenv("MORPHO_MAX_GAS_PRICE_WEI","100000000000"))
    max_gas_usd=Decimal(os.getenv("MORPHO_MAX_GAS_USD","1.5"))
    min_net_usd=Decimal(os.getenv("MORPHO_MIN_NET_PROFIT_USD","5"))
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT borrower_address,debt_asset,collateral_asset,debt_to_cover,evidence,observed_at
          FROM aave_liquidation_candidates WHERE status='indicative_positive'
          AND observed_at>now()-interval '3 minutes' AND estimated_net_profit_usd >= %s
          ORDER BY estimated_net_profit_usd DESC LIMIT %s""",(str(min_net_usd),max(1,min(10,int(limit)))))
        candidates=cur.fetchall()
    attempted=0; outcomes=[]
    for borrower,debt_asset,collateral_asset,debt_cover,evidence,observed_at in candidates:
        try:
            evidence=evidence if isinstance(evidence,dict) else json.loads(evidence)
            borrower=Web3.to_checksum_address(borrower); debt=Web3.to_checksum_address(debt_asset); collateral=Web3.to_checksum_address(collateral_asset)
            block=int(w3.eth.block_number)
            account_data=pool.functions.getUserAccountData(borrower).call(block_identifier=block)
            health=int(account_data[5])
            if health>=10**18: outcomes.append({"borrower":borrower,"status":"stale_healthy"}); continue
            if not executor.functions.allowedAsset(debt).call() or not executor.functions.allowedAsset(collateral).call():
                outcomes.append({"borrower":borrower,"status":"blocked_asset_not_allowlisted"}); continue
            debt_token=w3.eth.contract(address=debt,abi=TOKEN_ABI)
            debt_decimals=int(debt_token.functions.decimals().call(block_identifier=block))
            debt_price=int(oracle.functions.getAssetPrice(debt).call(block_identifier=block))
            if debt_price<=0: continue
            debt_amount=int(debt_cover)
            collateral_amount=int(evidence["collateral_estimate"])
            fee=int(evidence["uniswap_fee"])
            quote=quoter.functions.quoteExactInputSingle((collateral,debt,collateral_amount,fee,0)).call(block_identifier=block)
            quoted=int(quote[0])
            if quoted<=0: continue
            premium_bps=int(pool.functions.FLASHLOAN_PREMIUM_TOTAL().call(block_identifier=block))
            premium=debt_amount*premium_bps//10_000
            gas_price=int(w3.eth.gas_price)
            if gas_price>gas_cap:
                outcomes.append({"borrower":borrower,"status":"blocked_gas_price","gas_price_wei":gas_price}); continue
            # First pass obtains an execution-specific gas estimate; minProfit is then raised
            # to cover the $5 required net return plus the actual gas estimate.
            provisional=int((min_net_usd*Decimal(10**debt_decimals)*Decimal(10**8)/Decimal(debt_price)).to_integral_value(rounding=ROUND_CEILING))
            deadline=int(w3.eth.get_block(block)["timestamp"])+90
            plan=(collateral,debt,borrower,debt_amount,fee,quoted*9900//10000,provisional,deadline)
            fn=executor.functions.executeLiquidation(plan)
            gas_estimate=int(fn.estimate_gas({"from":account.address}))
            gas_limit=math.ceil(gas_estimate*1.20)
            gas_cost_wei=gas_limit*gas_price
            gas_cost_usd=Decimal(gas_cost_wei)/Decimal(10**18)*pol_usd
            if gas_cost_usd>max_gas_usd:
                outcomes.append({"borrower":borrower,"status":"blocked_gas_cost","gas_cost_usd":str(gas_cost_usd)}); continue
            min_profit=int(((min_net_usd+gas_cost_usd)*Decimal(10**debt_decimals)*Decimal(10**8)/Decimal(debt_price)).to_integral_value(rounding=ROUND_CEILING))
            plan=(collateral,debt,borrower,debt_amount,fee,quoted*9900//10000,min_profit,deadline)
            fn=executor.functions.executeLiquidation(plan)
            fn.call({"from":account.address,"gas":gas_limit})
            gross_token=quoted-debt_amount-premium
            gross_usd=Decimal(gross_token)/Decimal(10**debt_decimals)*Decimal(debt_price)/Decimal(10**8)
            net_estimate=gross_usd-gas_cost_usd
            if net_estimate<min_net_usd:
                outcomes.append({"borrower":borrower,"status":"blocked_net_profit","net_profit_usd":str(net_estimate)}); continue
            item={"borrower":borrower,"status":"simulated","health_factor":health,"block":block,
              "debt_asset":debt,"collateral_asset":collateral,"debt_to_cover":debt_amount,
              "quoted_output":quoted,"flash_premium_bps":premium_bps,"gas_estimate":gas_estimate,
              "gas_cost_usd":str(gas_cost_usd),"net_profit_estimate_usd":str(net_estimate),
              "execution_enabled":_enabled(),"broadcast":False}
            if _enabled():
                required_native=gas_limit*gas_price
                wallet_native=int(w3.eth.get_balance(account.address))
                if wallet_native<required_native:
                    outcomes.append({"borrower":borrower,"status":"blocked_wallet_gas_balance",
                        "required_gas_wei":str(required_native),"wallet_balance_wei":str(wallet_native)})
                    continue
                tx=fn.build_transaction({"from":account.address,"nonce":w3.eth.get_transaction_count(account.address),
                    "chainId":CHAIN_ID,"gas":gas_limit,"gasPrice":gas_price})
                signed=w3.eth.account.sign_transaction(tx,key)
                tx_hash=send_private_raw_transaction(signed.raw_transaction)
                receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=180)
                if int(receipt.status)!=1: raise RuntimeError("Aave liquidation receipt reverted")
                confirmation_deadline=time.monotonic()+180
                while int(w3.eth.block_number)<int(receipt.blockNumber)+2 and time.monotonic()<confirmation_deadline:
                    time.sleep(2)
                if int(w3.eth.block_number)<int(receipt.blockNumber)+2:
                    raise RuntimeError("Aave liquidation receipt did not reach three confirmations before timeout")
                events=executor.events.LiquidationExecuted().process_receipt(receipt)
                if len(events)!=1: raise RuntimeError("Missing or ambiguous Aave liquidation event")
                realised=int(events[0]["args"]["realisedProfit"])
                actual_gas=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
                actual_gas_usd=Decimal(actual_gas)/Decimal(10**18)*pol_usd
                realised_usd=Decimal(realised)/Decimal(10**debt_decimals)*Decimal(debt_price)/Decimal(10**8)
                net_realised=realised_usd-actual_gas_usd
                item.update({"status":"confirmed_profitable" if net_realised>0 else "confirmed_unprofitable",
                  "broadcast":True,"tx_hash":tx_hash.hex(),"block_number":int(receipt.blockNumber),
                  "gas_used":int(receipt.gasUsed),"gas_cost_wei":str(actual_gas),
                  "realised_profit_token":str(realised),"net_profit_usd":str(net_realised)})
                with store.connect() as conn:
                    conn.execute("""INSERT INTO aave_liquidation_attempts
                      (borrower_address,debt_asset,collateral_asset,status,tx_hash,block_number,gas_used,
                       gas_cost_wei,realised_profit_token,net_profit_usd,evidence)
                      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(tx_hash) DO NOTHING""",
                      (borrower,debt,collateral,item["status"],item["tx_hash"],item["block_number"],item["gas_used"],
                       str(actual_gas),str(realised),str(net_realised),json.dumps(item,default=str)))
            outcomes.append(item); attempted+=1
        except Exception as exc:
            outcomes.append({"borrower":str(borrower),"status":"blocked_or_failed","error":type(exc).__name__+": "+str(exc)[:250]})
    return {"ok":True,"enabled":_enabled(),"broadcast":any(x.get("broadcast") for x in outcomes),
            "attempted":attempted,"outcomes":outcomes,"readiness":readiness}
