"""Guarded Polygon Morpho Blue liquidation execution.

The scanner is never an execution authority: each candidate is re-read on-chain,
re-sized, quoted, gas-budgeted, eth_call simulated and only then signed/broadcast.
All live submission is fail-closed behind KRATOS_MORPHO_EXECUTION_ENABLED.
"""
from __future__ import annotations
import json, os, threading, time
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from typing import Any
import requests
from web3 import Web3
from wallet_keys import resolve_polygon_execution_key
from private_tx import private_submission_status, send_private_raw_transaction
from web3.middleware import ExtraDataToPOAMiddleware

CHAIN_ID = 137
MORPHO = Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67")
QUOTER_V2 = Web3.to_checksum_address("0x61fFE014bA17989E743c5F6cB21bF9697530B21e")
WMATIC = Web3.to_checksum_address("0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270")
SWAP_ROUTER = Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
ERC20_ABI = [
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"name":"account","type":"address"}],"outputs":[{"type":"uint256"}]},
]
QUOTER_ABI = [{"type":"function","name":"quoteExactInputSingle","stateMutability":"nonpayable",
 "inputs":[{"name":"params","type":"tuple","components":[
  {"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"},
  {"name":"amountIn","type":"uint256"},{"name":"fee","type":"uint24"},
  {"name":"sqrtPriceLimitX96","type":"uint160"}]}],
 "outputs":[{"name":"amountOut","type":"uint256"},{"name":"sqrtPriceX96After","type":"uint160"},
  {"name":"initializedTicksCrossed","type":"uint32"},{"name":"gasEstimate","type":"uint256"}]}]
MARKET_COMPONENTS = [
 {"name":"loanToken","type":"address"},{"name":"collateralToken","type":"address"},
 {"name":"oracle","type":"address"},{"name":"irm","type":"address"},{"name":"lltv","type":"uint256"}]
PLAN_COMPONENTS = [
 {"name":"market","type":"tuple","components":MARKET_COMPONENTS},
 {"name":"borrower","type":"address"},{"name":"repaidShares","type":"uint256"},
 {"name":"flashLoanAmount","type":"uint256"},{"name":"amountOutMinimum","type":"uint256"},
 {"name":"minProfit","type":"uint256"},{"name":"uniswapFee","type":"uint24"},
 {"name":"deadline","type":"uint256"}]
EXECUTOR_ABI = [
 {"type":"function","name":"executeLiquidation","stateMutability":"nonpayable",
  "inputs":[{"name":"plan","type":"tuple","components":PLAN_COMPONENTS}],"outputs":[]},
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"paused","stateMutability":"view","inputs":[],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedAsset","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"morpho","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"swapRouter","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"setAssetAllowed","stateMutability":"nonpayable","inputs":[{"name":"asset","type":"address"},{"name":"allowed","type":"bool"}],"outputs":[]},
 {"type":"event","name":"LiquidationExecuted","anonymous":False,"inputs":[
  {"indexed":True,"name":"marketId","type":"bytes32"},{"indexed":True,"name":"borrower","type":"address"},
  {"indexed":True,"name":"loanToken","type":"address"},{"indexed":False,"name":"collateralToken","type":"address"},
  {"indexed":False,"name":"flashLoanAmount","type":"uint256"},{"indexed":False,"name":"assetsRepaid","type":"uint256"},
  {"indexed":False,"name":"collateralSeized","type":"uint256"},{"indexed":False,"name":"swapOutput","type":"uint256"},
  {"indexed":False,"name":"netProfit","type":"uint256"}]}]
ORACLE_ABI = [{"type":"function","name":"price","stateMutability":"view","inputs":[],"outputs":[{"name":"","type":"uint256"}]}]
MORPHO_ABI = [
 {"type":"function","name":"market","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"}],
  "outputs":[{"name":"totalSupplyAssets","type":"uint128"},{"name":"totalSupplyShares","type":"uint128"},
   {"name":"totalBorrowAssets","type":"uint128"},{"name":"totalBorrowShares","type":"uint128"},
   {"name":"lastUpdate","type":"uint128"},{"name":"fee","type":"uint128"}]},
 {"type":"function","name":"idToMarketParams","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"}],
  "outputs":[{"name":"loanToken","type":"address"},{"name":"collateralToken","type":"address"},
   {"name":"oracle","type":"address"},{"name":"irm","type":"address"},{"name":"lltv","type":"uint256"}]},
 {"type":"function","name":"position","stateMutability":"view","inputs":[{"name":"id","type":"bytes32"},{"name":"user","type":"address"}],
  "outputs":[{"name":"supplyShares","type":"uint256"},{"name":"borrowShares","type":"uint128"},{"name":"collateral","type":"uint128"}]},
]
# Reuse the same interest-rate ABI as the discovery worker.
IRM_ABI = [{"type":"function","name":"borrowRateView","stateMutability":"view","inputs":[
 {"name":"marketParams","type":"tuple","components":MARKET_COMPONENTS},
 {"name":"market","type":"tuple","components":[
  {"name":"totalSupplyAssets","type":"uint128"},{"name":"totalSupplyShares","type":"uint128"},
  {"name":"totalBorrowAssets","type":"uint128"},{"name":"totalBorrowShares","type":"uint128"},
  {"name":"lastUpdate","type":"uint128"},{"name":"fee","type":"uint128"}]}],
 "outputs":[{"name":"","type":"uint256"}]}]
_NONCE_LOCK = threading.Lock()

def _truth(name: str) -> bool:
 return os.getenv(name,"false").strip().lower() in ("1","true","yes","on")

def liquidation_incentive_factor_wad(lltv_wad: int) -> int:
 denominator = (3*int(lltv_wad))//10 + 7*10**17
 return min(115*10**16,10**36//denominator)

def shares_to_assets_up(shares: int, total_assets: int, total_shares: int) -> int:
 if total_shares <= 0: raise ValueError("total shares must be positive")
 return (int(shares)*int(total_assets)+int(total_shares)-1)//int(total_shares)

def seized_assets_for_repay(repay_assets: int, lif_wad: int, oracle_price: int) -> int:
 if oracle_price <= 0: raise ValueError("oracle price must be positive")
 return (int(repay_assets)*int(lif_wad)//10**18)*10**36//int(oracle_price)

def flash_loan_amount_with_buffer(repay_assets: int, buffer_bps: int = 10) -> int:
 if repay_assets <= 0 or not 1 <= int(buffer_bps) <= 50:
  raise ValueError("repay amount must be positive and flash buffer must be 1-50 bps")
 return int(repay_assets) + max(2, int(repay_assets)*int(buffer_bps)//10000)

def _price_usd(address: str) -> Decimal:
 address = address.lower()
 url = "https://coins.llama.fi/prices/current/polygon:" + address
 r = requests.get(url, timeout=(4,10), headers={"User-Agent":"KRATOS/1.0"})
 r.raise_for_status()
 coin = r.json().get("coins",{}).get("polygon:"+address,{})
 p = coin.get("price")
 timestamp = int(coin.get("timestamp",0))
 if p is None or Decimal(str(p))<=0 or timestamp < int(time.time())-600:
  raise RuntimeError("USD price unavailable or stale for token "+address)
 return Decimal(str(p))

def _best_quote(quoter, token_in: str, token_out: str, amount: int):
 best = None
 for fee in (100,500,3000,10000):
  try:
   result = quoter.functions.quoteExactInputSingle(
    (token_in,token_out,int(amount),fee,0)).call()
   candidate=(int(result[0]),fee,int(result[3]))
   if candidate[0] > 0 and (best is None or candidate[0] > best[0]): best=candidate
  except Exception:
   continue
 if best is None: raise RuntimeError("No executable one-hop Uniswap V3 quote")
 return best

def _accrued_market(w3,morpho,market_id,params):
 state=morpho.functions.market(market_id).call()
 elapsed=max(0,int(w3.eth.get_block("latest").timestamp)-int(state[4]))
 rate=0
 if elapsed and params[3].lower()!="0x0000000000000000000000000000000000000000":
  irm=w3.eth.contract(address=Web3.to_checksum_address(params[3]),abi=IRM_ABI)
  rate=int(irm.functions.borrowRateView(params,state).call())
 x=rate*elapsed
 compounded=x+(x*x)//(2*10**18)+(x*x*x)//(6*10**36)
 # Morpho's wTaylorCompounded third term is x^3/6 (not x^2*x/(3)).
 accrued=int(state[2]) + int(state[2])*compounded//10**18
 return state,accrued

def _token_decimals(w3,address):
 return int(w3.eth.contract(address=address,abi=ERC20_ABI).functions.decimals().call())

def _candidate_status(store, market_id: str, borrower: str, status: str) -> None:
 with store.connect() as conn:
  conn.execute("UPDATE morpho_liquidation_candidates SET status=%s,observed_at=now() WHERE market_id=%s AND borrower_address=%s",
               (status,market_id,borrower))

def _execute_one(store,w3,account,executor,quoter,morpho,market_id,borrower,position):
 market_bytes=bytes.fromhex(market_id[2:])
 params=tuple(morpho.functions.idToMarketParams(market_bytes).call())
 state,borrow_assets=_accrued_market(w3,morpho,market_bytes,params)
 borrow_shares=int(position[1]); collateral=int(position[2])
 if borrow_shares<=0 or collateral<=0 or int(state[3])<=0:
  _candidate_status(store,market_id,borrower,"no_debt")
  return {"status":"skip","reason":"empty position"}
 # Recheck exact current health from fresh on-chain state; API candidates are not authority.
 oracle=w3.eth.contract(address=Web3.to_checksum_address(params[2]),abi=ORACLE_ABI)
 oracle_price=int(oracle.functions.price().call())
 current_debt=shares_to_assets_up(borrow_shares,borrow_assets,int(state[3]))
 current_max_borrow=(collateral*oracle_price//10**36)*int(params[4])//10**18
 if current_max_borrow>=current_debt:
  _candidate_status(store,market_id,borrower,"healthy")
  return {"status":"skip","reason":"position is healthy at current on-chain state"}
 # Start with a bounded 20% share liquidation; do not round to zero.
 bps=max(100,min(5000,int(os.getenv("MORPHO_REPAY_BPS","2000"))))
 repay_shares=max(1,borrow_shares*bps//10000)
 repay_shares=min(repay_shares,borrow_shares)
 repay_assets=shares_to_assets_up(repay_shares,borrow_assets,int(state[3]))
 if repay_assets<=0: return {"status":"skip","reason":"zero repay"}
 lltv=int(params[4])
 # Morpho Blue liquidation incentive: min(1.15, 1/(0.3*LLTV+0.7)).
 lif=liquidation_incentive_factor_wad(lltv)
 seized=seized_assets_for_repay(repay_assets,lif,oracle_price)
 if seized<=0 or seized>collateral: return {"status":"skip","reason":"computed seizure outside borrower collateral"}
 debt=Web3.to_checksum_address(params[0]); coll=Web3.to_checksum_address(params[1])
 debt_decimals=_token_decimals(w3,debt)
 coll_decimals=_token_decimals(w3,coll)
 min_profit_usd=Decimal(os.getenv("MORPHO_MIN_NET_PROFIT_USD","5"))
 if min_profit_usd<=0: return {"status":"skip","reason":"minimum net profit must be positive"}
 debt_usd=_price_usd(debt)
 native_usd=_price_usd(WMATIC)
 min_profit_token=int(((min_profit_usd/debt_usd)*(Decimal(10)**debt_decimals)).to_integral_value(rounding=ROUND_CEILING))
 collateral_quote,swap_fee,_=_best_quote(quoter,coll,debt,seized)
 slippage_bps=max(10,min(500,int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS","100"))))
 amount_out_min=collateral_quote*(10000-slippage_bps)//10000
 # Flash principal must cover Morpho's rounded-up repayment amount.
 flash_buffer_bps=max(1,min(50,int(os.getenv("MORPHO_FLASH_BUFFER_BPS","10"))))
 flash_amount=flash_loan_amount_with_buffer(repay_assets,flash_buffer_bps)
 deadline=int(w3.eth.get_block("latest").timestamp)+90
 # Gas conversion: native POL is 1:1 with WMATIC units; quote to debt token.
 provisional={
  "market":params,"borrower":Web3.to_checksum_address(borrower),"repaidShares":repay_shares,
  "flashLoanAmount":flash_amount,"amountOutMinimum":amount_out_min,"minProfit":1,
  "uniswapFee":swap_fee,"deadline":deadline}
 gas_price=int(w3.eth.gas_price)
 max_gas_price=int(os.getenv("MORPHO_MAX_GAS_PRICE_WEI","0"))
 if max_gas_price<=0 or gas_price>max_gas_price: return {"status":"skip","reason":"Polygon gas price exceeds configured cap"}
 if executor.functions.owner().call().lower()!=account.address.lower():
  return {"status":"skip","reason":"signer is not executor owner"}
 if executor.functions.paused().call():
  return {"status":"skip","reason":"executor is paused"}
 if not executor.functions.allowedAsset(debt).call() or not executor.functions.allowedAsset(coll).call():
  return {"status":"skip","reason":"loan/collateral token is not owner-allowlisted"}
 if executor.functions.morpho().call().lower()!=MORPHO.lower():
  raise RuntimeError("Executor Morpho address mismatch")
 tx={"from":account.address,"nonce":w3.eth.get_transaction_count(account.address,"pending"),
     "chainId":CHAIN_ID,"gasPrice":gas_price}
 call=executor.functions.executeLiquidation(provisional)
 try:
  estimated=int(call.estimate_gas(tx))
 except Exception as exc:
  return {"status":"skip","reason":"gas estimation failed: "+type(exc).__name__}
 gas_limit=estimated+estimated//5
 max_gas_units=int(os.getenv("MORPHO_MAX_GAS_UNITS","900000"))
 if gas_limit>max_gas_units: return {"status":"skip","reason":"gas estimate exceeds configured cap"}
 gas_cost_native=gas_limit*gas_price
 if w3.eth.get_balance(account.address) < gas_cost_native*2:
  return {"status":"skip","reason":"insufficient POL balance for capped gas plus safety buffer"}
 if debt.lower()==WMATIC.lower():
  gas_cost_debt=gas_cost_native
 else:
  gas_cost_debt,_,_=_best_quote(quoter,WMATIC,debt,gas_cost_native)
 gas_cost_usd=(Decimal(gas_cost_native)/Decimal(10**18))*native_usd
 if gas_cost_usd > Decimal(os.getenv("MORPHO_MAX_GAS_USD","2")):
  return {"status":"skip","reason":"estimated gas cost exceeds USD cap","gas_cost_usd":str(gas_cost_usd)}
 gas_reserve_debt=gas_cost_debt*125//100
 required_profit=gas_reserve_debt+min_profit_token
 provisional["minProfit"]=required_profit
 call=executor.functions.executeLiquidation(provisional)
 tx.update({"gas":gas_limit})
 try:
  # Exact eth_call simulation with final calldata, sender, nonce and gas budget.
  call.call(tx)
 except Exception as exc:
  return {"status":"skip","reason":"final eth_call simulation reverted: "+type(exc).__name__}
 # Do not submit unless the dedicated Morpho flag is explicitly enabled.
 if not _truth("KRATOS_MORPHO_EXECUTION_ENABLED"):
  return {"status":"simulated","estimated_net_profit_floor_usd":str(min_profit_usd),
          "gas_limit":gas_limit,"gas_price_wei":gas_price,"repay_shares":repay_shares,
          "repay_assets":repay_assets,"quoted_output":collateral_quote,"fee":swap_fee}
 signing_key,_key_source=resolve_polygon_execution_key()
 if not signing_key: raise RuntimeError("No valid Polygon key found in supported secret variables")
 raw=bytes.fromhex(signing_key.removeprefix("0x"))
 with _NONCE_LOCK:
  tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
  signed=w3.eth.account.sign_transaction(call.build_transaction(tx),private_key=raw)
  tx_hash=send_private_raw_transaction(signed.raw_transaction)
 tx_hex=tx_hash.hex()
 if not tx_hex.startswith("0x"): tx_hex="0x"+tx_hex
 receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
 if int(receipt.status)!=1:
  with store.connect() as conn:
   conn.execute("""INSERT INTO morpho_liquidation_attempts
    (market_id,borrower_address,status,tx_hash,block_number,gas_used,gas_cost_wei,contract_address,
     repay_shares,repay_assets,flash_loan_amount,evidence)
    VALUES(%s,%s,'reverted',%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
    (market_id,borrower,tx_hex,int(receipt.blockNumber),int(receipt.gasUsed),
     str(int(receipt.gasUsed)*int(receipt.effectiveGasPrice)),executor.address,
     str(repay_shares),str(repay_assets),str(flash_amount),json.dumps({"gas_price_wei":gas_price})))
  _candidate_status(store,market_id,borrower,"execution_reverted")
  return {"status":"reverted","tx_hash":tx_hex}
 confirmations=max(1,min(12,int(os.getenv("MORPHO_RECEIPT_CONFIRMATIONS","3"))))
 confirm_deadline=time.time()+180
 while w3.eth.block_number < int(receipt.blockNumber)+confirmations-1:
  if time.time()>confirm_deadline: raise TimeoutError("Transaction receipt did not reach confirmation threshold")
  time.sleep(2)
 canonical=w3.eth.get_transaction_receipt(tx_hash)
 if canonical is None or canonical.blockHash!=receipt.blockHash:
  raise RuntimeError("Liquidation receipt was reorganized before confirmation")
 receipt=canonical
 events=executor.events.LiquidationExecuted().process_receipt(receipt)
 gas_wei=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
 if not events:
  with store.connect() as conn:
   conn.execute("""INSERT INTO morpho_liquidation_attempts
    (market_id,borrower_address,status,tx_hash,block_number,gas_used,gas_cost_wei,contract_address,
     repay_shares,repay_assets,flash_loan_amount,evidence)
    VALUES(%s,%s,'confirmed_unverified',%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
    ON CONFLICT(tx_hash) DO NOTHING""",
    (market_id,borrower,tx_hex,int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),
     executor.address,str(repay_shares),str(repay_assets),str(flash_amount),
     json.dumps({"reason":"missing LiquidationExecuted event"})))
  return {"status":"confirmed_unverified","tx_hash":tx_hex,"counts_toward_ten":False}
 event_args=events[0]["args"]
 gross=int(event_args["netProfit"])
 actual_repaid=int(event_args["assetsRepaid"])
 actual_seized=int(event_args["collateralSeized"])
 actual_swap_output=int(event_args["swapOutput"])
 try:
  debt_usd=_price_usd(debt)
  native_usd=_price_usd(WMATIC)
  price_basis="post_receipt"
 except Exception:
  # Preserve a complete audit if the price service has a transient outage after mining.
  price_basis="pretrade_fallback"
 gas_usd=Decimal(gas_wei)/Decimal(10**18)*native_usd
 gross_usd=Decimal(gross)/Decimal(10**debt_decimals)*debt_usd
 net_usd=gross_usd-gas_usd
 with store.connect() as conn:
  conn.execute("""INSERT INTO morpho_liquidation_attempts
   (market_id,borrower_address,status,tx_hash,block_number,gas_used,gas_cost_wei,gross_profit_token,net_profit_usd,
    contract_address,repay_shares,repay_assets,flash_loan_amount,assets_repaid,collateral_seized,swap_output,evidence)
   VALUES(%s,%s,'confirmed',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(tx_hash) DO NOTHING""",
   (market_id,borrower,tx_hex,int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),str(gross),str(net_usd),
    executor.address,str(repay_shares),str(repay_assets),str(flash_amount),
    str(actual_repaid),str(actual_seized),str(actual_swap_output),
    json.dumps({"gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),"debt_token":debt,
     "collateral_token":coll,"debt_token_decimals":debt_decimals,"collateral_token_decimals":coll_decimals,
     "native_price_usd":str(native_usd),"debt_price_usd":str(debt_usd),"price_basis":price_basis,
     "uniswap_fee_tier":swap_fee,"quoted_output":str(collateral_quote),"amount_out_minimum":str(amount_out_min),
     "flash_buffer_bps":flash_buffer_bps,
     "gas_price_wei":str(int(receipt.effectiveGasPrice)),"slippage_bps":slippage_bps})))
 _candidate_status(store,market_id,borrower,"executed")
 return {"status":"confirmed","tx_hash":tx_hex,"block_number":int(receipt.blockNumber),
  "gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),"realized_net_profit_usd":str(net_usd),
  "counts_toward_ten":net_usd>0}

def execute_morpho_candidates(store, limit=5):
 if not _truth("KRATOS_MORPHO_EXECUTION_ENABLED"):
  return {"ok":True,"enabled":False,"broadcast":False,"reason":"dedicated Morpho execution flag is off"}
 readiness=morpho_execution_readiness(store)
 if not readiness.get("ok"):
  return {"ok":False,"enabled":True,"broadcast":False,"reason":"execution readiness failed","missing":readiness.get("missing",[])}
 rpc=os.getenv("POLYGON_RPC_URL"); key,_key_source=resolve_polygon_execution_key()
 address=os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS")
 if not rpc or not key or not address: raise RuntimeError("Missing Polygon RPC, signer, or deployed Morpho executor")
 w3=Web3(Web3.HTTPProvider(rpc,request_kwargs={"timeout":15}))
 w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
 if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID: raise RuntimeError("Polygon RPC/chain check failed")
 account=w3.eth.account.from_key(key)
 executor_address=Web3.to_checksum_address(address)
 if not w3.eth.get_code(executor_address): raise RuntimeError("Morpho executor has no runtime bytecode")
 executor=w3.eth.contract(address=executor_address,abi=EXECUTOR_ABI)
 morpho=w3.eth.contract(address=MORPHO,abi=MORPHO_ABI)
 quoter=w3.eth.contract(address=QUOTER_V2,abi=QUOTER_ABI)
 with store.connect() as conn:
  with conn.cursor() as cur:
   cur.execute("""SELECT c.market_id,c.borrower_address
    FROM morpho_liquidation_candidates c
    JOIN morpho_market_allowlist m ON m.market_id=c.market_id AND m.enabled=true
    WHERE c.status='unhealthy_candidate'
    AND NOT EXISTS (SELECT 1 FROM morpho_liquidation_attempts a
      WHERE a.market_id=c.market_id AND a.borrower_address=c.borrower_address
      AND a.created_at>now()-interval '5 minutes')
    ORDER BY c.observed_at DESC LIMIT %s""",(int(limit),))
   rows=cur.fetchall()
 results=[]
 for market_id,borrower in rows:
  try:
   mid=bytes.fromhex(str(market_id)[2:])
   position=morpho.functions.position(mid,Web3.to_checksum_address(borrower)).call()
   if int(position[1])<=0: continue
   results.append(_execute_one(store,w3,account,executor,quoter,morpho,str(market_id),
                               borrower,position))
  except Exception as exc:
   results.append({"status":"error","market_id":str(market_id),"borrower":str(borrower),
                   "error":type(exc).__name__,"message":str(exc)[:300]})
 return {"ok":True,"enabled":True,"broadcast":any(x.get("status") in ("confirmed","reverted") for x in results),
         "processed":len(results),"results":results}


def morpho_execution_readiness(store) -> dict[str, Any]:
 missing=[]
 rpc=os.getenv("POLYGON_RPC_URL")
 key,_key_source=resolve_polygon_execution_key()
 address=os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS")
 if not _truth("KRATOS_MORPHO_EXECUTION_ENABLED"): missing.append("dedicated Morpho execution flag is disabled")
 if not rpc: missing.append("Polygon RPC URL")
 private_status=private_submission_status()
 if not private_status["ok"]: missing.append("Polygon private transaction submission: "+private_status["reason"])
 if not key: missing.append("Polygon signer key")
 if not address: missing.append("deployed Morpho executor address")
 if not os.getenv("MORPHO_MAX_GAS_PRICE_WEI"): missing.append("explicit maximum gas price")
 if not os.getenv("MORPHO_MAX_GAS_UNITS"): missing.append("explicit maximum gas units")
 if not os.getenv("MORPHO_MAX_GAS_USD"): missing.append("explicit maximum gas USD")
 if not os.getenv("MORPHO_MIN_NET_PROFIT_USD"): missing.append("explicit minimum net profit USD")
 if not os.getenv("MORPHO_MAX_SLIPPAGE_BPS"): missing.append("explicit maximum slippage")
 if not os.getenv("MORPHO_REPAY_BPS"): missing.append("explicit repayment fraction")
 if not os.getenv("MORPHO_FLASH_BUFFER_BPS"): missing.append("explicit flash-loan interest buffer")
 for key in ("MORPHO_MAX_GAS_PRICE_WEI","MORPHO_MAX_GAS_UNITS"):
  try:
   if int(os.getenv(key,"0"))<=0: missing.append("positive "+key)
  except ValueError:
   missing.append("numeric "+key)
 for key in ("MORPHO_MAX_GAS_USD","MORPHO_MIN_NET_PROFIT_USD"):
  try:
   if Decimal(os.getenv(key,"0"))<=0: missing.append("positive "+key)
  except InvalidOperation:
   missing.append("numeric "+key)
 try:
  if not 10<=int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS","0"))<=500: missing.append("slippage must be 10-500 bps")
  if not 100<=int(os.getenv("MORPHO_REPAY_BPS","0"))<=5000: missing.append("repay fraction must be 100-5000 bps")
  if not 1<=int(os.getenv("MORPHO_FLASH_BUFFER_BPS","0"))<=50: missing.append("flash-loan buffer must be 1-50 bps")
 except ValueError:
  missing.append("numeric slippage/repay configuration")
 result={"ok":False,"chain_id":CHAIN_ID,"enabled":_truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
         "broadcast_enabled":False,"missing":missing}
 if rpc and key and address:
  try:
   w3=Web3(Web3.HTTPProvider(rpc,request_kwargs={"timeout":10}))
   w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
   if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID: raise RuntimeError("Polygon RPC/chain mismatch")
   account=w3.eth.account.from_key(key)
   code=w3.eth.get_code(Web3.to_checksum_address(address))
   if not code: raise RuntimeError("Executor has no runtime bytecode")
   code_hash=Web3.keccak(code).hex()
   with store.connect() as conn, conn.cursor() as cur:
    cur.execute("""SELECT owner_address,bytecode_hash,status,transaction_hash
     FROM contract_deployments WHERE contract_key='morpho' AND chain_id=137
     AND lower(contract_address)=lower(%s) ORDER BY deployed_at DESC LIMIT 1""",(address,))
    registry=cur.fetchone()
   if not registry: missing.append("verified Morpho deployment registry record")
   elif registry[2]!="verified" or registry[1].lower().removeprefix("0x")!=code_hash.lower().removeprefix("0x"):
    missing.append("deployment registry status or bytecode hash mismatch")
   quoter_code=w3.eth.get_code(QUOTER_V2)
   if not quoter_code: raise RuntimeError("Uniswap V3 QuoterV2 has no Polygon bytecode")
   executor=w3.eth.contract(address=Web3.to_checksum_address(address),abi=EXECUTOR_ABI)
   morpho_contract=w3.eth.contract(address=MORPHO,abi=MORPHO_ABI)
   owner=executor.functions.owner().call()
   morpho=executor.functions.morpho().call()
   router=executor.functions.swapRouter().call()
   paused=executor.functions.paused().call()
   if registry and registry[0].lower()!=owner.lower(): missing.append("deployment registry owner mismatch")
   if registry and registry[3]:
    try:
     deploy_receipt=w3.eth.get_transaction_receipt(registry[3])
     if int(deploy_receipt.status)!=1 or (deploy_receipt.contractAddress and deploy_receipt.contractAddress.lower()!=address.lower()):
      missing.append("deployment transaction receipt verification failed")
    except Exception:
     missing.append("deployment transaction receipt unavailable")
   else:
    missing.append("deployment transaction hash missing from registry")
   result.update({"executor":Web3.to_checksum_address(address),"signer":account.address,
    "owner":owner,"owner_matches_signer":owner.lower()==account.address.lower(),
    "deployment_registry_verified":bool(registry and registry[2]=="verified" and registry[1].lower().removeprefix("0x")==code_hash.lower().removeprefix("0x")),
    "morpho_matches":morpho.lower()==MORPHO.lower(),"router_matches":router.lower()==SWAP_ROUTER.lower(),
    "paused":bool(paused),"bytecode_bytes":len(code),"quoter_bytecode_bytes":len(quoter_code),
    "polygon_balance_wei":str(w3.eth.get_balance(account.address))})
   for label,ok in (("executor owner mismatch",owner.lower()==account.address.lower()),
                    ("executor Morpho address mismatch",morpho.lower()==MORPHO.lower()),
                    ("executor Uniswap router mismatch",router.lower()==SWAP_ROUTER.lower()),
                    ("executor paused",not paused),
                    ("signer has no POL",w3.eth.get_balance(account.address)>0)):
    if not ok: missing.append(label)
  except Exception as exc:
   missing.append("on-chain readiness check failed: "+type(exc).__name__)
 try:
  with store.connect() as conn, conn.cursor() as cur:
   cur.execute("SELECT count(*) FROM morpho_market_allowlist WHERE enabled=true")
   approved_markets=int(cur.fetchone()[0])
  result["approved_markets"]=approved_markets
  if approved_markets<=0: missing.append("no explicitly approved Morpho markets")
  elif rpc and address and "morpho_contract" in locals() and "executor" in locals():
   with store.connect() as conn, conn.cursor() as cur:
    cur.execute("SELECT market_id FROM morpho_market_allowlist WHERE enabled=true")
    approved_ids=[row[0] for row in cur.fetchall()]
   for market_id in approved_ids:
    try:
     market_params=morpho_contract.functions.idToMarketParams(bytes.fromhex(market_id[2:])).call()
     if not executor.functions.allowedAsset(market_params[0]).call() or not executor.functions.allowedAsset(market_params[1]).call():
      missing.append("market token assets not allowlisted: "+market_id)
    except Exception:
     missing.append("approved market is invalid or unreadable: "+market_id)
 except Exception:
  missing.append("Morpho market allowlist unavailable")
 result["missing"]=missing
 result["ok"]=not missing
 result["broadcast_enabled"]=bool(result["ok"] and _truth("KRATOS_MORPHO_EXECUTION_ENABLED"))
 return result


def configure_morpho_allowlist(store, assets: list[str], allowed: bool = True) -> dict[str, Any]:
 if not assets or len(assets)>50: raise ValueError("Provide 1 to 50 explicit token addresses")
 rpc=os.getenv("POLYGON_RPC_URL"); key,_key_source=resolve_polygon_execution_key()
 address=os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS")
 if not rpc or not key or not address: raise RuntimeError("Missing Polygon RPC, signer or executor")
 w3=Web3(Web3.HTTPProvider(rpc,request_kwargs={"timeout":15}))
 if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID: raise RuntimeError("Polygon RPC/chain check failed")
 account=w3.eth.account.from_key(key)
 executor=w3.eth.contract(address=Web3.to_checksum_address(address),abi=EXECUTOR_ABI)
 if executor.functions.owner().call().lower()!=account.address.lower(): raise RuntimeError("Signer is not executor owner")
 results=[]
 for raw in assets:
  token=Web3.to_checksum_address(raw)
  if not w3.eth.get_code(token): raise ValueError("Allowlist token has no Polygon bytecode: "+token)
  w3.eth.contract(address=token,abi=ERC20_ABI).functions.decimals().call()
  if bool(executor.functions.allowedAsset(token).call())==bool(allowed):
   results.append({"asset":token,"status":"already_allowed" if allowed else "already_revoked"}); continue
  fn=executor.functions.setAssetAllowed(token,bool(allowed))
  admin_gas_price=int(w3.eth.gas_price)
  admin_gas_cap=int(os.getenv("MORPHO_MAX_GAS_PRICE_WEI","0"))
  if admin_gas_cap<=0 or admin_gas_price>admin_gas_cap:
   raise RuntimeError("Allowlist transaction blocked by Polygon gas-price cap")
  tx={"from":account.address,"chainId":CHAIN_ID,
      "nonce":w3.eth.get_transaction_count(account.address,"pending"),
      "gasPrice":admin_gas_price}
  gas=int(fn.estimate_gas(tx))*6//5
  cap=int(os.getenv("MORPHO_ADMIN_MAX_GAS_UNITS","150000"))
  if gas>cap: raise RuntimeError("Allowlist transaction exceeds gas cap")
  tx["gas"]=gas
  fn.call(tx)
  if w3.eth.get_balance(account.address)<gas*admin_gas_price*2:
   raise RuntimeError("Insufficient POL for allowlist transaction safety buffer")
  with _NONCE_LOCK:
   tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
   signed=w3.eth.account.sign_transaction(fn.build_transaction(tx),private_key=key)
   tx_hash=w3.eth.send_raw_transaction(signed.raw_transaction)
  receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
  if int(receipt.status)!=1: raise RuntimeError("Allowlist transaction reverted for "+token)
  txid=tx_hash.hex()
  if not txid.startswith("0x"): txid="0x"+txid
  results.append({"asset":token,"status":"allowed" if allowed else "revoked","tx_hash":txid,"block_number":int(receipt.blockNumber)})
  with store.connect() as conn:
   conn.execute("""CREATE TABLE IF NOT EXISTS morpho_executor_admin_events
    (event_id bigserial PRIMARY KEY,created_at timestamptz DEFAULT now(),action text NOT NULL,
     asset_address text NOT NULL,tx_hash text UNIQUE,block_number bigint,evidence jsonb NOT NULL DEFAULT '{}'::jsonb)""")
   conn.execute("""INSERT INTO morpho_executor_admin_events(action,asset_address,tx_hash,block_number,evidence)
    VALUES(%s,%s,%s,%s,%s::jsonb) ON CONFLICT(tx_hash) DO NOTHING""",
    ("allow_asset" if allowed else "revoke_asset",token,txid,int(receipt.blockNumber),
     json.dumps({"executor":address,"owner":account.address})))
 return {"ok":True,"executor":address,"owner":account.address,"allowed":bool(allowed),"results":results}


def morpho_profit_milestone(store) -> dict[str, Any]:
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("SELECT count(*) FROM morpho_liquidation_attempts WHERE status='confirmed' AND net_profit_usd>0")
  count=int(cur.fetchone()[0])
 return {"profitable_confirmed_transactions":count,"target":10,"discord_unlocked":count>=10}

def update_morpho_market_allowlist(store, market_ids: list[str], enabled: bool = True) -> dict[str, Any]:
 if not market_ids or len(market_ids)>100: raise ValueError("Provide 1 to 100 market IDs")
 normalized=[]
 for raw in market_ids:
  value=str(raw).lower()
  if not value.startswith("0x") or len(value)!=66:
   raise ValueError("Invalid Morpho market ID: "+value[:80])
  try: bytes.fromhex(value[2:])
  except ValueError: raise ValueError("Invalid Morpho market ID encoding")
  normalized.append(value)
 with store.connect() as conn:
  for market_id in normalized:
   conn.execute("""INSERT INTO morpho_market_allowlist(market_id,approved_at,approved_by,enabled)
    VALUES(%s,now(),'operator',%s) ON CONFLICT(market_id) DO UPDATE SET
    enabled=EXCLUDED.enabled,approved_at=now()""",(market_id,bool(enabled)))
 return {"ok":True,"enabled":bool(enabled),"market_ids":normalized}

def list_morpho_market_allowlist(store) -> list[dict[str, Any]]:
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("SELECT market_id,approved_at,approved_by,enabled FROM morpho_market_allowlist ORDER BY approved_at DESC")
  return [{"market_id":r[0],"approved_at":r[1],"approved_by":r[2],"enabled":r[3]} for r in cur.fetchall()]
