"""Guarded Polygon Morpho Blue liquidation execution.

The scanner is never an execution authority: each candidate is re-read on-chain,
re-sized, quoted, gas-budgeted, eth_call simulated and only then signed/broadcast.
All live submission is fail-closed behind KRATOS_MORPHO_EXECUTION_ENABLED.
"""
from __future__ import annotations
import json, os, socket, subprocess, threading, time
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any
import requests
from web3 import Web3, HTTPProvider
from web3.middleware import ExtraDataToPOAMiddleware
from wallet_keys import resolve_polygon_execution_key
from private_tx import private_submission_status, send_polygon_raw_transaction
from polygon_rpc import connect_polygon_web3, max_gas_price_wei, live_polygon_fee_data
from execution_policy import gas_price_within_cap
from security_utils import redact_secrets
from web3.middleware import ExtraDataToPOAMiddleware

CHAIN_ID = 137
MORPHO = Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67")
QUOTER_V2 = Web3.to_checksum_address("0x61fFE014bA17989E743c5F6cB21bF9697530B21e")
WMATIC = Web3.to_checksum_address("0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270")
SWAP_ROUTER = Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
MULTICALL3 = Web3.to_checksum_address("0xca11bde05977b3631167028862be2a173976ca11")
MULTICALL_ABI = [{"type":"function","name":"aggregate3","stateMutability":"payable","inputs":[
 {"name":"calls","type":"tuple[]","components":[{"name":"target","type":"address"},
  {"name":"allowFailure","type":"bool"},{"name":"callData","type":"bytes"}]}],
 "outputs":[{"name":"returnData","type":"tuple[]","components":[
  {"name":"success","type":"bool"},{"name":"returnData","type":"bytes"}]}]}]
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
  {"name":"initializedTicksCrossed","type":"uint32"},{"name":"gasEstimate","type":"uint256"}]},
 {"type":"function","name":"quoteExactInput","stateMutability":"nonpayable",
  "inputs":[{"name":"path","type":"bytes"},{"name":"amountIn","type":"uint256"}],
  "outputs":[{"name":"amountOut","type":"uint256"},{"name":"sqrtPriceX96AfterList","type":"uint160[]"},
   {"name":"initializedTicksCrossedList","type":"uint32[]"},{"name":"gasEstimate","type":"uint256"}]}]
MARKET_COMPONENTS = [
 {"name":"loanToken","type":"address"},{"name":"collateralToken","type":"address"},
 {"name":"oracle","type":"address"},{"name":"irm","type":"address"},{"name":"lltv","type":"uint256"}]
PLAN_COMPONENTS = [
 {"name":"market","type":"tuple","components":MARKET_COMPONENTS},
 {"name":"borrower","type":"address"},{"name":"repaidShares","type":"uint256"},
 {"name":"flashLoanAmount","type":"uint256"},{"name":"amountOutMinimum","type":"uint256"},
 {"name":"minProfit","type":"uint256"},{"name":"uniswapFee","type":"uint24"},
 {"name":"deadline","type":"uint256"},{"name":"swapPath","type":"bytes"}]
EXECUTOR_ABI = [
 {"type":"function","name":"executeLiquidation","stateMutability":"nonpayable",
  "inputs":[{"name":"plan","type":"tuple","components":PLAN_COMPONENTS}],"outputs":[]},
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"paused","stateMutability":"view","inputs":[],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"setPaused","stateMutability":"nonpayable","inputs":[{"name":"value","type":"bool"}],"outputs":[]},
 {"type":"function","name":"allowedAsset","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedMarket","stateMutability":"view","inputs":[{"name":"marketId","type":"bytes32"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"setMarketAllowed","stateMutability":"nonpayable","inputs":[{"name":"marketId","type":"bytes32"},{"name":"allowed","type":"bool"}],"outputs":[]},
 {"type":"function","name":"morpho","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"swapRouter","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"setAssetAllowed","stateMutability":"nonpayable","inputs":[{"name":"asset","type":"address"},{"name":"allowed","type":"bool"}],"outputs":[]},
 {"type":"event","name":"LiquidationExecuted","anonymous":False,"inputs":[
  {"indexed":True,"name":"marketId","type":"bytes32"},{"indexed":True,"name":"borrower","type":"address"},
  {"indexed":True,"name":"loanToken","type":"address"},{"indexed":False,"name":"collateralToken","type":"address"},
  {"indexed":False,"name":"flashLoanAmount","type":"uint256"},{"indexed":False,"name":"assetsRepaid","type":"uint256"},
  {"indexed":False,"name":"collateralSeized","type":"uint256"},{"indexed":False,"name":"swapOutput","type":"uint256"},
  {"indexed":False,"name":"grossProfit","type":"uint256"}]}]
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

def flash_loan_amount(repay_assets: int) -> int:
 if int(repay_assets) <= 0: raise ValueError("repay amount must be positive")
 # Morpho Blue native flashLoan is fee-free; borrow only the rounded-up repayment amount.
 return int(repay_assets)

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

QUICKSWAP_V2_ROUTER = Web3.to_checksum_address("0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff")
QUICKSWAP_V2_ROUTER_ABI = [
 {"type":"function","name":"getAmountsOut","stateMutability":"view",
  "inputs":[{"name":"amountIn","type":"uint256"},{"name":"path","type":"address[]"}],
  "outputs":[{"name":"amounts","type":"uint256[]"}]},
]

DEFAULT_INTERMEDIATE_TOKENS = (
 "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",  # native USDC
 "0x2791bca1f2de4661ed88a30c99a7a9449aa84174",  # USDC.e
 "0xc2132d05d31c914a87c6611c10748aeb04b58e8f",  # USDT
 "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270",  # WPOL
 "0x7ceb23fd6bc0add59e62ac25578270cff1b9f619",  # WETH
 "0x8f3cf7ad23cd3cadbd9735aff958023239c6a063",  # DAI
)

def _route_intermediates(token_in: str, token_out: str):
 configured=os.getenv("MORPHO_INTERMEDIATE_TOKENS","")
 raw=[x.strip() for x in configured.split(",") if x.strip()] if configured else list(DEFAULT_INTERMEDIATE_TOKENS)
 tokens=[]
 for value in raw:
  try:
   address=Web3.to_checksum_address(value)
   if address.lower() not in (token_in.lower(),token_out.lower()) and address.lower() not in [x.lower() for x in tokens]:
    tokens.append(address)
  except Exception:
   continue
 return tokens[:8]

def _encode_v3_path(tokens, fees):
 path=bytes.fromhex(tokens[0][2:])
 for fee,token in zip(fees,tokens[1:]):
  path+=int(fee).to_bytes(3,"big")+bytes.fromhex(token[2:])
 return path

def _best_route_quote(w3,quoter,token_in: str,token_out: str,amount: int,allow_three_hop: bool=True):
 token_in=Web3.to_checksum_address(token_in); token_out=Web3.to_checksum_address(token_out)
 fee_tiers=(100,500,3000,10000); multi_fee_tiers=(500,3000)
 intermediates=_route_intermediates(token_in,token_out)
 routes=[]
 for fee in fee_tiers:
  routes.append((token_in,token_out,(fee,)))
 for mid in intermediates:
  for fee_a in multi_fee_tiers:
   for fee_b in multi_fee_tiers:
    routes.append((token_in,mid,token_out,(fee_a,fee_b)))
 if allow_three_hop and os.getenv("MORPHO_ROUTE_THREE_HOP_ENABLED","true").strip().lower() in ("1","true","yes","on"):
  raw_three=os.getenv("MORPHO_THREE_HOP_INTERMEDIATES",
   "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359,0x2791bca1f2de4661ed88a30c99a7a9449aa84174,0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270,0x7ceb23fd6bc0add59e62ac25578270cff1b9f619")
  three_tokens=[]
  for value in raw_three.split(","):
   try:
    token=Web3.to_checksum_address(value.strip())
    if token.lower() not in (token_in.lower(),token_out.lower()) and token.lower() not in [x.lower() for x in three_tokens]:
     three_tokens.append(token)
   except Exception:
    continue
  for i,first in enumerate(three_tokens):
   for second in three_tokens[i+1:]:
    for ordered in ((first,second),(second,first)):
     for fee_a in multi_fee_tiers:
      for fee_b in multi_fee_tiers:
       for fee_c in multi_fee_tiers:
        routes.append((token_in,ordered[0],ordered[1],token_out,(fee_a,fee_b,fee_c)))
 if not routes: raise RuntimeError("No candidate Uniswap V3 routes")
 encoded=[]
 for route in routes:
  tokens=route[:-1]; fees=route[-1]
  path=_encode_v3_path(tokens,fees)
  calldata=quoter.functions.quoteExactInput(path,int(amount))._encode_transaction_data()
  encoded.append((path,fees,list(tokens),calldata))
 quotes=[]
 try:
  multicall=w3.eth.contract(address=MULTICALL3,abi=MULTICALL_ABI)
  batch_calls=[(QUOTER_V2,True,item[3]) for item in encoded]
  responses=multicall.functions.aggregate3(batch_calls).call()
  if len(responses)!=len(encoded): raise RuntimeError("Multicall response count mismatch")
  for item,response in zip(encoded,responses):
   success,return_data=response
   if not success: continue
   try:
    decoded=w3.codec.decode(["uint256","uint160[]","uint32[]","uint256"],return_data)
    amount_out=int(decoded[0]); gas_estimate=int(decoded[3])
    if amount_out>0: quotes.append((amount_out,item[0],item[1],gas_estimate,item[2]))
   except Exception:
    continue
 except Exception:
  # A provider may disable Multicall; preserve correctness with individual eth_call fallback.
  for path,fees,tokens,_calldata in encoded:
   try:
    result=quoter.functions.quoteExactInput(path,int(amount)).call()
    amount_out=int(result[0]); gas_estimate=int(result[3])
    if amount_out>0: quotes.append((amount_out,path,fees,gas_estimate,tokens))
   except Exception:
    continue
 if not quotes: raise RuntimeError("No executable one-to-three-hop Uniswap V3 route")
 return max(quotes,key=lambda item:item[0])

def _best_quickswap_v2_route(w3, token_in: str, token_out: str, amount: int, max_hops: int=3):
 """Read-only QuickSwap V2 route discovery. Returns (amount_out,path,gas_estimate,tokens)."""
 token_in=Web3.to_checksum_address(token_in)
 token_out=Web3.to_checksum_address(token_out)
 if token_in.lower()==token_out.lower() or int(amount)<=0:
  raise RuntimeError("invalid QuickSwap V2 route endpoints or amount")
 intermediates=_route_intermediates(token_in,token_out)
 routes=[(token_in,token_out)]
 for mid in intermediates:
  routes.append((token_in,mid,token_out))
 if max_hops>=3:
  for first in intermediates:
   for second in intermediates:
    if first.lower()!=second.lower():
     routes.append((token_in,first,second,token_out))
 # Deduplicate routes while retaining deterministic ordering.
 unique=[]; seen=set()
 for route in routes:
  key=tuple(x.lower() for x in route)
  if key not in seen:
   seen.add(key); unique.append(route)
 router=w3.eth.contract(address=QUICKSWAP_V2_ROUTER,abi=QUICKSWAP_V2_ROUTER_ABI)
 encoded=[]
 for route in unique:
  try:
   data=router.functions.getAmountsOut(int(amount),list(route))._encode_transaction_data()
   encoded.append((route,data))
  except Exception:
   continue
 if not encoded:
  raise RuntimeError("no QuickSwap V2 route candidates")
 quotes=[]
 try:
  multicall=w3.eth.contract(address=MULTICALL3,abi=MULTICALL_ABI)
  calls=[(QUICKSWAP_V2_ROUTER,True,data) for _route,data in encoded]
  responses=multicall.functions.aggregate3(calls).call()
  if len(responses)!=len(encoded):
   raise RuntimeError("QuickSwap V2 multicall response count mismatch")
  for (route,_data),(success,return_data) in zip(encoded,responses):
   if not success: continue
   try:
    amounts=w3.codec.decode(["uint256[]"],return_data)[0]
    if len(amounts)==len(route) and int(amounts[-1])>0:
     quotes.append((int(amounts[-1]),list(route)))
   except Exception:
    continue
 except Exception:
  for route,_data in encoded:
   try:
    amounts=router.functions.getAmountsOut(int(amount),list(route)).call()
    if len(amounts)==len(route) and int(amounts[-1])>0:
     quotes.append((int(amounts[-1]),list(route)))
   except Exception:
    continue
 if not quotes:
  raise RuntimeError("No executable one-to-three-hop QuickSwap V2 route")
 best=max(quotes,key=lambda item:item[0])
 return best[0],b"".join(bytes.fromhex(x[2:]) for x in best[1]),None,best[1]


def _best_quote(w3,quoter, token_in: str, token_out: str, amount: int):
 output,path,fees,gas_estimate,tokens=_best_route_quote(w3,quoter,token_in,token_out,amount)
 return output,(fees[0] if len(fees)==1 else 0),gas_estimate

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

def _execute_one(store,w3,account,executor,quoter,morpho,market_id,borrower,position,repay_bps=None,allow_broadcast=False,planned_route=None,force_exact_simulation=False):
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
 # Test several repayment sizes; the caller chooses the best positive net result.
 bps=max(100,min(10000,int(repay_bps if repay_bps is not None else os.getenv("MORPHO_REPAY_BPS","2000"))))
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
 # Collateral is only used in raw units for seizure and exact-input quoting.
 # ERC-20 decimals() is not required by Morpho or the swap router and some
 # otherwise transferable collateral tokens do not expose it consistently.
 coll_decimals=None
 if debt_decimals < 0 or debt_decimals > 36:
  return {"status":"skip","reason":"loan token decimals outside supported 0..36 range"}
 if not w3.eth.get_code(debt) or not w3.eth.get_code(coll):
  return {"status":"skip","reason":"loan or collateral token has no Polygon bytecode"}
 planned_debt_price=(planned_route or {}).get("debt_token_price_usd") if isinstance(planned_route,dict) else None
 planned_native_price=(planned_route or {}).get("native_price_usd") if isinstance(planned_route,dict) else None
 debt_usd=Decimal(str(planned_debt_price)) if planned_debt_price and Decimal(str(planned_debt_price))>0 else _price_usd(debt)
 native_usd=Decimal(str(planned_native_price)) if planned_native_price and Decimal(str(planned_native_price))>0 else _price_usd(WMATIC)
 price_context_source="planner_snapshot" if planned_debt_price and planned_native_price else "live_defillama"
 if planned_route and planned_route.get("swap_path"):
  raw_path=str(planned_route["swap_path"])
  swap_path=bytes.fromhex(raw_path.removeprefix("0x"))
  raw_tokens=planned_route.get("swap_route_tokens") or planned_route.get("swap_tokens") or []
  swap_tokens=[Web3.to_checksum_address(token) for token in raw_tokens]
  swap_fees=tuple(int(fee) for fee in (planned_route.get("swap_route_fee_tiers") or planned_route.get("swap_fees") or []))
  if len(swap_tokens)<2 or swap_tokens[0].lower()!=coll.lower() or swap_tokens[-1].lower()!=debt.lower():
   raise RuntimeError("planned route endpoints do not match the live market tokens")
  quote_result=quoter.functions.quoteExactInput(swap_path,int(seized)).call()
  collateral_quote=int(quote_result[0]); swap_quote_gas=int(quote_result[3])
 else:
  collateral_quote,swap_path,swap_fees,swap_quote_gas,swap_tokens=_best_route_quote(w3,quoter,coll,debt,seized)
 slippage_bps=max(10,min(500,int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS","100"))))
 amount_out_min=collateral_quote*(10000-slippage_bps)//10000
 # Flash principal must cover Morpho's rounded-up repayment amount.
 flash_amount=flash_loan_amount(repay_assets)
 deadline=int(w3.eth.get_block("latest").timestamp)+90
 provisional={
  "market":params,"borrower":Web3.to_checksum_address(borrower),"repaidShares":repay_shares,
  "flashLoanAmount":flash_amount,"amountOutMinimum":amount_out_min,"minProfit":1,
  "uniswapFee":0,"deadline":deadline,"swapPath":swap_path}
 fee_data=live_polygon_fee_data(w3)
 gas_price=int(fee_data["gas_price_wei"])
 if gas_price<=0: return {"status":"skip","reason":"live Polygon fee quote is missing or invalid"}
 if allow_broadcast and not gas_price_within_cap(gas_price):
  return {"status":"skip","reason":"live Polygon gas price exceeds the 300 Gwei execution ceiling",
          "gas_price_wei":str(gas_price),"gas_price_cap_wei":str(max_gas_price_wei()),
          "broadcast":False}
 if executor.functions.owner().call().lower()!=account.address.lower():
  return {"status":"skip","reason":"signer is not executor owner"}
 if executor.functions.paused().call():
  return {"status":"skip","reason":"executor is paused"}
 missing_route_assets=[token for token in swap_tokens if not executor.functions.allowedAsset(token).call()]
 if missing_route_assets:
  return {"status":"skip","reason":"swap route contains owner-unallowlisted tokens",
          "missing_route_assets":missing_route_assets}
 if executor.functions.morpho().call().lower()!=MORPHO.lower():
  raise RuntimeError("Executor Morpho address mismatch")
 tx={"from":account.address,"nonce":w3.eth.get_transaction_count(account.address,"pending"),
     "chainId":CHAIN_ID}
 tx.update(fee_data["tx_params"])
 call=executor.functions.executeLiquidation(provisional)
 try:
  estimated=int(call.estimate_gas(tx))
 except Exception as exc:
  return {"status":"skip","reason":"gas estimation failed: "+type(exc).__name__}
 gas_limit=estimated+estimated//5
 # Reserve the padded gas limit itself; this is a gas ceiling, not a profit multiplier.
 gas_cost_native=gas_limit*gas_price
 wallet_gas_required=gas_cost_native
 if w3.eth.get_balance(account.address) < wallet_gas_required:
  return {"status":"skip","reason":"insufficient POL balance for the estimated transaction gas"}
 gas_cost_usd=(Decimal(gas_cost_native)/Decimal(10**18))*native_usd
 if debt.lower()==WMATIC.lower():
  gas_cost_debt=gas_cost_native
 else:
  if debt_usd<=0:
   return {"status":"skip","reason":"debt-token USD price unavailable for gas-cost conversion"}
  gas_cost_debt=int((gas_cost_usd/debt_usd*Decimal(10**debt_decimals)).to_integral_value(rounding=ROUND_CEILING))
 gas_cost_path=b""
 # Morpho Blue native flash loans are fee-free. Require only estimated gas coverage
 # plus one debt-token base unit, not an arbitrary USD profit floor or multiplier.
 required_profit=gas_cost_debt+1
 conservative_gross_token=amount_out_min-flash_amount
 conservative_net_token=conservative_gross_token-gas_cost_debt
 if conservative_net_token<=0 and not force_exact_simulation:
  return {"status":"skip","reason":"conservative net profit is not positive after gas",
          "estimated_net_profit_usd":str(Decimal(conservative_net_token)/Decimal(10**debt_decimals)*debt_usd),
          "gas_price_wei":str(gas_price),"gas_limit":gas_limit,
          "gas_cost_native":str(gas_cost_native),"gas_cost_usd":str(gas_cost_usd)}
 estimated_net_profit_usd=Decimal(conservative_net_token)/Decimal(10**debt_decimals)*debt_usd
 # Fork-only exact checks use a one-unit gross-profit guard so the transaction
 # can execute in the disposable chain; net profitability is calculated after
 # measuring gas. Live execution retains the full gas-cost minProfit guard.
 provisional["minProfit"]=1 if force_exact_simulation else required_profit
 call=executor.functions.executeLiquidation(provisional)
 try:
  # Re-estimate after minProfit is inserted: this is the final liquidation calldata.
  final_estimated=int(call.estimate_gas(tx))
 except Exception as exc:
  return {"status":"skip","reason":"final calldata gas estimation failed: "+type(exc).__name__}
 estimated_gas_units=final_estimated
 final_gas_limit=final_estimated+final_estimated//5
 if final_gas_limit!=gas_limit:
  gas_limit=final_gas_limit
  gas_cost_native=gas_limit*gas_price
  gas_cost_usd=(Decimal(gas_cost_native)/Decimal(10**18))*native_usd
  if debt.lower()==WMATIC.lower():
   gas_cost_debt=gas_cost_native
  else:
   if debt_usd<=0:
    return {"status":"skip","reason":"debt-token USD price unavailable for final gas-cost conversion"}
   gas_cost_debt=int((gas_cost_usd/debt_usd*Decimal(10**debt_decimals)).to_integral_value(rounding=ROUND_CEILING))
  gas_cost_path=b""
  if w3.eth.get_balance(account.address)<gas_cost_native:
   return {"status":"skip","reason":"insufficient POL balance for final gas estimate"}
  conservative_net_token=amount_out_min-flash_amount-gas_cost_debt
  if conservative_net_token<=0 and not force_exact_simulation:
   return {"status":"skip","reason":"final gas estimate removes all conservative net profit",
           "estimated_net_profit_usd":str(Decimal(conservative_net_token)/Decimal(10**debt_decimals)*debt_usd),
           "gas_price_wei":str(gas_price),"gas_limit":gas_limit,
           "gas_cost_native":str(gas_cost_native),"gas_cost_usd":str(gas_cost_usd)}
  estimated_net_profit_usd=Decimal(conservative_net_token)/Decimal(10**debt_decimals)*debt_usd
  provisional["minProfit"]=1 if force_exact_simulation else gas_cost_debt+1
  call=executor.functions.executeLiquidation(provisional)
 tx.update({"gas":gas_limit})
 try:
  # Final state simulation with exact calldata, live fee fields and padded gas.
  call.call(tx)
 except Exception as exc:
  return {"status":"skip","reason":"final eth_call simulation reverted: "+type(exc).__name__}
 # Do not submit unless the dedicated Morpho flag is explicitly enabled.
 if not _truth("KRATOS_MORPHO_EXECUTION_ENABLED") or not allow_broadcast:
  repay_principal_cost_usd=Decimal(flash_amount)/Decimal(10**debt_decimals)*debt_usd
  gross_profit_usd=Decimal(amount_out_min-flash_amount)/Decimal(10**debt_decimals)*debt_usd
  all_in_cost_usd=repay_principal_cost_usd+gas_cost_usd
  return {"status":"simulated","repay_bps":bps,"estimated_net_profit_usd":str(estimated_net_profit_usd),
          "gross_profit_usd":str(gross_profit_usd),
          "repay_principal_cost_usd":str(repay_principal_cost_usd),
          "all_in_repay_plus_gas_cost_usd":str(all_in_cost_usd),
          "gas_cost_usd":str(gas_cost_usd),"gas_cost_native":str(gas_cost_native),
          "gas_cost_debt_token":str(gas_cost_debt),
          "gas_cost_conversion_method":"live_POL_USD_to_debt_USD_price_ratio",
          "native_price_usd":str(native_usd),"debt_token_price_usd":str(debt_usd),
          "price_context_source":price_context_source,
          "gas_limit":gas_limit,"estimated_gas_units":estimated_gas_units,
          "gas_cost_uses_padded_limit":True,
          "gas_price_wei":gas_price,"gas_fee_source":fee_data["source"],"gas_fee_sampled_at":fee_data["sampled_at"],
          "gas_price_cap_wei":max_gas_price_wei(),
          "execution_gas_eligible":gas_price_within_cap(gas_price),
          "repay_shares":repay_shares,"repay_assets":repay_assets,
          "flash_loan_amount":flash_amount,"quoted_output":collateral_quote,
          "amount_out_minimum":amount_out_min,"swap_path":"0x"+swap_path.hex(),
          "swap_tokens":swap_tokens,"swap_fees":swap_fees,"swap_quote_gas":swap_quote_gas,
          "gas_conversion_path":"0x"+gas_cost_path.hex() if gas_cost_path else None}
 signing_key,_key_source=resolve_polygon_execution_key()
 if not signing_key: raise RuntimeError("No valid Polygon key found in supported secret variables")
 raw=bytes.fromhex(signing_key.removeprefix("0x"))
 with _NONCE_LOCK:
  tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
  signed=w3.eth.account.sign_transaction(call.build_transaction(tx),private_key=raw)
  tx_hash=send_polygon_raw_transaction(signed.raw_transaction,w3)
 tx_hex=tx_hash.hex()
 if not tx_hex.startswith("0x"): tx_hex="0x"+tx_hex
 pending_evidence={"nonce":tx.get("nonce"),"signer":account.address,"debt_token":debt,
  "debt_token_decimals":debt_decimals,"pretrade_debt_usd":str(debt_usd),
  "pretrade_native_usd":str(native_usd),"gas_price_wei":str(gas_price),"gas_fee_source":fee_data["source"],"gas_fee_sampled_at":fee_data["sampled_at"],
  "gas_limit":gas_limit,"estimated_net_profit_usd":str(estimated_net_profit_usd),
  "repay_bps":bps,"swap_path":"0x"+swap_path.hex(),"swap_tokens":swap_tokens,
  "swap_fees":swap_fees,"submission_policy":private_submission_status()}
 with store.connect() as conn:
  conn.execute("""INSERT INTO morpho_liquidation_attempts
   (market_id,borrower_address,status,tx_hash,contract_address,repay_shares,repay_assets,
    flash_loan_amount,evidence)
   VALUES(%s,%s,'broadcast_pending',%s,%s,%s,%s,%s,%s::jsonb)
   ON CONFLICT(tx_hash) DO NOTHING""",
   (market_id,borrower,tx_hex,executor.address,str(repay_shares),str(repay_assets),
    str(flash_amount),json.dumps(pending_evidence,default=str)))
 receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
 if int(receipt.status)!=1:
  gas_wei=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
  with store.connect() as conn:
   conn.execute("""UPDATE morpho_liquidation_attempts SET status='reverted',block_number=%s,
    gas_used=%s,gas_cost_wei=%s,evidence=evidence || %s::jsonb WHERE tx_hash=%s""",
    (int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),
     json.dumps({"receipt_status":0,"gas_price_wei":gas_price}),tx_hex))
  _candidate_status(store,market_id,borrower,"execution_reverted")
  return {"status":"reverted","tx_hash":tx_hex,"gas_cost_wei":str(gas_wei)}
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
   conn.execute("""UPDATE morpho_liquidation_attempts SET status='confirmed_unverified',
    block_number=%s,gas_used=%s,gas_cost_wei=%s,
    evidence=evidence || %s::jsonb WHERE tx_hash=%s""",
    (int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),
     json.dumps({"reason":"missing LiquidationExecuted event"}),tx_hex))
  return {"status":"confirmed_unverified","tx_hash":tx_hex,"counts_toward_ten":False}
 event_args=events[0]["args"]
 gross=int(event_args["grossProfit"])
 actual_repaid=int(event_args["assetsRepaid"])
 actual_seized=int(event_args["collateralSeized"])
 actual_swap_output=int(event_args["swapOutput"])
 pretrade_debt_usd=debt_usd
 pretrade_native_usd=native_usd
 try:
  post_debt_usd=_price_usd(debt)
  post_native_usd=_price_usd(WMATIC)
  debt_usd,native_usd=post_debt_usd,post_native_usd
  price_basis="post_receipt_consistent_pair"
 except Exception:
  # Never mix a post-trade price for one asset with a pre-trade price for the other.
  debt_usd,native_usd=pretrade_debt_usd,pretrade_native_usd
  price_basis="pretrade_consistent_pair_fallback"
 gas_usd=Decimal(gas_wei)/Decimal(10**18)*native_usd
 gross_usd=Decimal(gross)/Decimal(10**debt_decimals)*debt_usd
 net_usd=gross_usd-gas_usd
 attempt_status="confirmed" if net_usd>0 else "confirmed_unprofitable"
 with store.connect() as conn:
  conn.execute("""UPDATE morpho_liquidation_attempts SET status=%s,block_number=%s,gas_used=%s,
   gas_cost_wei=%s,gross_profit_token=%s,net_profit_usd=%s,assets_repaid=%s,
   collateral_seized=%s,swap_output=%s,evidence=evidence || %s::jsonb WHERE tx_hash=%s""",
   (attempt_status,int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),str(gross),str(net_usd),
    str(actual_repaid),str(actual_seized),str(actual_swap_output),
    json.dumps({"gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),"debt_token":debt,
     "collateral_token":coll,"debt_token_decimals":debt_decimals,"collateral_token_decimals":coll_decimals,
     "native_price_usd":str(native_usd),"debt_price_usd":str(debt_usd),"price_basis":price_basis,
     "swap_route_fee_tiers":swap_fees,"swap_route_tokens":swap_tokens,"swap_path":"0x"+swap_path.hex(),"quoted_output":str(collateral_quote),"amount_out_minimum":str(amount_out_min),
     "flash_loan_buffer":0,"gas_price_wei":str(int(receipt.effectiveGasPrice)),
     "slippage_bps":slippage_bps}),tx_hex))
 _candidate_status(store,market_id,borrower,"executed" if net_usd>0 else "executed_unprofitable")
 final_status=attempt_status
 return {"status":final_status,"tx_hash":tx_hex,"block_number":int(receipt.blockNumber),
  "gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),"realized_net_profit_usd":str(net_usd),
  "counts_toward_ten":net_usd>0}

def reconcile_pending_morpho_attempts(store,w3,limit=25):
 pending=[]
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("""SELECT tx_hash,market_id,borrower_address,contract_address,evidence
   FROM morpho_liquidation_attempts WHERE status='broadcast_pending'
   ORDER BY created_at ASC LIMIT %s""",(max(1,min(100,int(limit))),))
  pending=cur.fetchall()
 reconciled=[]
 confirmations=max(1,min(12,int(os.getenv("MORPHO_RECEIPT_CONFIRMATIONS","3"))))
 for tx_hash,market_id,borrower,contract_address,evidence in pending:
  try:
   receipt=w3.eth.get_transaction_receipt(tx_hash)
  except Exception:
   receipt=None
  if receipt is None:
   try:
    tx=w3.eth.get_transaction(tx_hash)
   except Exception:
    tx=None
   if tx is None and isinstance(evidence,dict):
    signer=evidence.get("signer")
    nonce=evidence.get("nonce")
    if signer and nonce is not None:
     try:
      latest_nonce=int(w3.eth.get_transaction_count(Web3.to_checksum_address(signer),"latest"))
      if latest_nonce>int(nonce):
       with store.connect() as conn:
        conn.execute("""UPDATE morpho_liquidation_attempts SET status='submission_unknown',
         evidence=evidence || %s::jsonb WHERE tx_hash=%s""",
         (json.dumps({"reconciliation":"nonce advanced but transaction/receipt unavailable"}),tx_hash))
       reconciled.append({"tx_hash":str(tx_hash),"status":"submission_unknown"})
     except Exception:
      pass
   continue
  try:
   if int(w3.eth.block_number)<int(receipt.blockNumber)+confirmations-1:
    continue
   canonical=w3.eth.get_transaction_receipt(tx_hash)
   if canonical is None or canonical.blockHash!=receipt.blockHash:
    continue
   receipt=canonical
   gas_wei=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
   if int(receipt.status)!=1:
    with store.connect() as conn:
     conn.execute("""UPDATE morpho_liquidation_attempts SET status='reverted',
      block_number=%s,gas_used=%s,gas_cost_wei=%s,evidence=evidence || %s::jsonb
      WHERE tx_hash=%s""",
      (int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),
       json.dumps({"reconciled":True,"receipt_status":0}),tx_hash))
    _candidate_status(store,market_id,borrower,"execution_reverted")
    reconciled.append({"tx_hash":str(tx_hash),"status":"reverted","gas_cost_wei":str(gas_wei)})
    continue
   executor=w3.eth.contract(address=Web3.to_checksum_address(contract_address),abi=EXECUTOR_ABI)
   events=executor.events.LiquidationExecuted().process_receipt(receipt)
   if len(events)!=1:
    with store.connect() as conn:
     conn.execute("""UPDATE morpho_liquidation_attempts SET status='confirmed_unverified',
      block_number=%s,gas_used=%s,gas_cost_wei=%s,evidence=evidence || %s::jsonb
      WHERE tx_hash=%s""",
      (int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),
       json.dumps({"reconciled":True,"reason":"missing or ambiguous liquidation event"}),tx_hash))
    reconciled.append({"tx_hash":str(tx_hash),"status":"confirmed_unverified"})
    continue
   args=events[0]["args"]
   gross=int(args["grossProfit"])
   actual_repaid=int(args["assetsRepaid"])
   actual_seized=int(args["collateralSeized"])
   actual_output=int(args["swapOutput"])
   evidence=evidence if isinstance(evidence,dict) else {}
   debt=Web3.to_checksum_address(evidence["debt_token"])
   decimals=int(evidence.get("debt_token_decimals",18))
   debt_usd=Decimal(str(evidence.get("pretrade_debt_usd","0")))
   native_usd=Decimal(str(evidence.get("pretrade_native_usd","0")))
   price_basis="pretrade_consistent_pair_fallback"
   try:
    debt_usd=_price_usd(debt)
    native_usd=_price_usd(WMATIC)
    price_basis="post_receipt_consistent_pair"
   except Exception:
    if debt_usd<=0 or native_usd<=0:
     raise RuntimeError("no consistent USD price pair available for receipt reconciliation")
   gas_usd=Decimal(gas_wei)/Decimal(10**18)*native_usd
   gross_usd=Decimal(gross)/Decimal(10**decimals)*debt_usd
   net_usd=gross_usd-gas_usd
   status="confirmed" if net_usd>0 else "confirmed_unprofitable"
   with store.connect() as conn:
    conn.execute("""UPDATE morpho_liquidation_attempts SET status=%s,block_number=%s,
     gas_used=%s,gas_cost_wei=%s,gross_profit_token=%s,net_profit_usd=%s,
     assets_repaid=%s,collateral_seized=%s,swap_output=%s,
     evidence=evidence || %s::jsonb WHERE tx_hash=%s""",
     (status,int(receipt.blockNumber),int(receipt.gasUsed),str(gas_wei),str(gross),str(net_usd),
      str(actual_repaid),str(actual_seized),str(actual_output),
      json.dumps({"reconciled":True,"gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),
       "realized_net_profit_usd":str(net_usd),"price_basis":price_basis}),tx_hash))
   _candidate_status(store,market_id,borrower,"executed" if net_usd>0 else "executed_unprofitable")
   reconciled.append({"tx_hash":str(tx_hash),"status":status,"realized_net_profit_usd":str(net_usd)})
  except Exception as exc:
   reconciled.append({"tx_hash":str(tx_hash),"status":"reconciliation_error","error":type(exc).__name__,
                      "message":redact_secrets(exc)[:200]})
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("SELECT count(*) FROM morpho_liquidation_attempts WHERE status='broadcast_pending'")
  remaining=int(cur.fetchone()[0])
 return {"checked":len(pending),"reconciled":reconciled,"pending_remaining":remaining}


def _start_anvil_polygon_fork(rpc_url: str, block_number: int):
 """Start a disposable Polygon mainnet fork for exact, non-broadcast V2 simulation."""
 if not rpc_url:
  raise RuntimeError("verified Polygon RPC URL unavailable for local fork")
 with socket.socket() as sock:
  sock.bind(("127.0.0.1",0))
  port=int(sock.getsockname()[1])
 command=[
  "anvil","--fork-url",rpc_url,"--fork-block-number",str(int(block_number)),
  "--chain-id",str(CHAIN_ID),"--port",str(port),"--silent",
 ]
 process=subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 local_w3=Web3(HTTPProvider("http://127.0.0.1:"+str(port),request_kwargs={"timeout":20}))
 # Polygon/Bor headers contain the extended POA extraData field.
 local_w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
 deadline=time.time()+45
 while time.time()<deadline:
  if process.poll() is not None:
   raise RuntimeError("Anvil fork process exited before RPC became ready")
  try:
   if local_w3.is_connected() and int(local_w3.eth.chain_id)==CHAIN_ID:
    return process,local_w3
  except Exception:
   pass
  time.sleep(0.5)
 process.terminate()
 try: process.wait(timeout=5)
 except Exception: process.kill()
 raise TimeoutError("Anvil Polygon fork did not become ready")


def _deploy_local_v2_executor(w3, owner: str):
 """Deploy reviewed V2 bytecode inside Anvil only; never sends a mainnet transaction."""
 artifact_path=Path(__file__).resolve().parent/"out"/"KratosMorphoLiquidator.sol"/"KratosMorphoLiquidator.json"
 if not artifact_path.is_file():
  raise RuntimeError("prebuilt Morpho V2 artifact missing from worker image")
 artifact=json.loads(artifact_path.read_text())
 bytecode=(artifact.get("bytecode") or {}).get("object","")
 if not isinstance(bytecode,str) or not bytecode or bytecode in ("0x","0x0"):
  raise RuntimeError("prebuilt Morpho V2 artifact has no deployment bytecode")
 if not bytecode.startswith("0x"): bytecode="0x"+bytecode
 owner=Web3.to_checksum_address(owner)
 for method,args in (
  ("anvil_impersonateAccount",[owner]),
  ("anvil_setBalance",[owner,hex(10**22)]),
 ):
  response=w3.provider.make_request(method,args)
  if response.get("error"):
   raise RuntimeError("Anvil account setup failed: "+method)
 factory=w3.eth.contract(abi=artifact.get("abi",[]),bytecode=bytecode)
 constructor=factory.constructor(MORPHO,SWAP_ROUTER,owner)
 estimate=int(constructor.estimate_gas({"from":owner}))
 tx_hash=constructor.transact({"from":owner,"gas":estimate+estimate//5})
 receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
 if int(receipt.status)!=1 or not receipt.contractAddress:
  raise RuntimeError("local V2 executor deployment reverted")
 executor=w3.eth.contract(address=Web3.to_checksum_address(receipt.contractAddress),abi=artifact.get("abi",[]))
 if executor.functions.owner().call().lower()!=owner.lower():
  raise RuntimeError("local V2 executor owner verification failed")
 if not bool(executor.functions.paused().call()):
  raise RuntimeError("local V2 executor did not start paused")
 return executor,Web3.keccak(w3.eth.get_code(executor.address)).hex()


def _allow_local_market_for_simulation(w3, executor, morpho, market_id: str, owner: str, planned_route=None) -> None:
 """Allow only this candidate's market and the exact route assets inside the disposable fork."""
 market_bytes=bytes.fromhex(str(market_id).removeprefix("0x"))
 params=tuple(morpho.functions.idToMarketParams(market_bytes).call())
 tokens={Web3.to_checksum_address(params[0]),Web3.to_checksum_address(params[1])}
 route_tokens=(planned_route or {}).get("swap_route_tokens") or (planned_route or {}).get("swap_tokens") or []
 for raw in route_tokens:
  try: tokens.add(Web3.to_checksum_address(raw))
  except Exception: continue
 for token in sorted(tokens):
  # setAssetAllowed verifies token bytecode on-chain in the fork; avoid an
  # extra get_code RPC round-trip for every route asset.
  if not executor.functions.allowedAsset(token).call():
   tx_hash=executor.functions.setAssetAllowed(token,True).transact({"from":owner,"gas":120_000})
   receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=30)
   if int(receipt.status)!=1: raise RuntimeError("local asset allowlist setup reverted")
 if not executor.functions.allowedMarket(market_bytes).call():
  tx_hash=executor.functions.setMarketAllowed(market_bytes,True).transact({"from":owner,"gas":300_000})
  receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=30)
  if int(receipt.status)!=1: raise RuntimeError("local market allowlist setup reverted")
 if executor.functions.paused().call():
  tx_hash=executor.functions.setPaused(False).transact({"from":owner,"gas":80_000})
  receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=30)
  if int(receipt.status)!=1: raise RuntimeError("local executor unpause reverted")


def _resolve_executor_address(store):
 # The verified deployment registry is authoritative. This prevents an old
 # Render environment value from shadowing a newly deployed, verified V2.
 address=None
 try:
  with store.connect() as conn, conn.cursor() as cur:
   cur.execute("""SELECT contract_address FROM contract_deployments
    WHERE contract_key='morpho' AND chain_id=137 AND status='verified'
    ORDER BY deployed_at DESC LIMIT 1""")
   row=cur.fetchone()
  address=row[0] if row else None
 except Exception:
  pass
 address=address or store.get_setting("morpho_executor_address") or os.getenv("KRATOS_MORPHO_EXECUTOR_ADDRESS")
 return Web3.to_checksum_address(address) if address else None

def _ensure_morpho_simulation_schema(store) -> None:
 with store.connect() as conn:
  conn.execute("""CREATE TABLE IF NOT EXISTS morpho_liquidation_simulations (
   simulation_id bigserial PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now(),
   market_id text NOT NULL,borrower_address text NOT NULL,repay_bps integer NOT NULL,
   status text NOT NULL,estimated_net_profit_usd numeric,gas_cost_usd numeric,
   gas_price_wei numeric(78,0),gas_limit numeric(78,0),evidence jsonb NOT NULL DEFAULT '{}'::jsonb)""")


def _record_readiness_blocked_simulations(store, readiness: dict[str, Any]) -> int:
 """Persist per-borrower planner evidence even when executor gates prevent eth_call."""
 _ensure_morpho_simulation_schema(store)
 blockers = list(readiness.get("missing") or [])
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("""SELECT p.market_id,p.borrower_address,p.repay_bps,p.gas_price_wei,p.evidence
   FROM morpho_liquidation_plans p
   JOIN morpho_liquidation_candidates c
    ON c.market_id=p.market_id AND c.borrower_address=p.borrower_address
   WHERE c.status='unhealthy_candidate'
    AND p.status='awaiting_exact_transaction_simulation'
    AND p.repay_bps > 0
    AND p.created_at > now()-interval '30 minutes'
    AND NOT EXISTS (
     SELECT 1 FROM morpho_liquidation_simulations s
     WHERE s.market_id=p.market_id AND s.borrower_address=p.borrower_address
      AND s.repay_bps=p.repay_bps AND s.status='blocked_by_readiness'
      AND s.created_at > now()-interval '2 minutes'
    )
   ORDER BY p.created_at DESC""")
  plans = cur.fetchall()
 written = 0
 for market_id, borrower, repay_bps, gas_price_wei, planner_evidence in plans:
  evidence = {
   "simulation_performed": False,
   "status_reason": "Executor readiness gates prevented exact transaction simulation",
   "readiness_missing": blockers,
   "planner_evidence": planner_evidence if isinstance(planner_evidence, dict) else {},
   "execution_enabled": _truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
   "broadcast": False,
  }
  with store.connect() as conn:
   conn.execute("""INSERT INTO morpho_liquidation_simulations
    (market_id,borrower_address,repay_bps,status,estimated_net_profit_usd,
     gas_cost_usd,gas_price_wei,gas_limit,evidence)
    VALUES(%s,%s,%s,'blocked_by_readiness',NULL,NULL,%s,NULL,%s::jsonb)""",
    (str(market_id),str(borrower),int(repay_bps),
     str(gas_price_wei) if gas_price_wei is not None else None,
     json.dumps(evidence,default=str)))
  written += 1
 return written


def _execute_morpho_candidates_impl(store, limit=50):
 enabled=_truth("KRATOS_MORPHO_EXECUTION_ENABLED")
 _ensure_morpho_simulation_schema(store)
 reconciliation={"checked":0,"reconciled":[],"pending_remaining":0}
 try:
  reconcile_w3,_reconcile_rpc=connect_polygon_web3(timeout=10,require_code=(MORPHO,))
  reconciliation=reconcile_pending_morpho_attempts(store,reconcile_w3)
 except Exception as reconcile_exc:
  reconciliation={"error":type(reconcile_exc).__name__,"pending_remaining":0}
  if enabled:
   return {"ok":False,"enabled":True,"broadcast":False,"status":"pending_reconciliation_unavailable",
           "error":redact_secrets(reconcile_exc)[:250]}
 if enabled and reconciliation.get("pending_remaining",0)>0:
  return {"ok":True,"enabled":True,"broadcast":False,"status":"waiting_for_pending_transactions",
          "reconciliation":reconciliation}
 # Simulation and broadcast have different prerequisites. A private
 # submission endpoint is required to broadcast, but it is not required for
 # eth_estimateGas/eth_call. Keep running exact simulations when only the
 # submission path is missing; never let that path silently suppress research.
 readiness=morpho_execution_readiness(
  store,require_execution_enabled=enabled,require_private_submission=enabled
 )
 simulation_readiness=morpho_execution_readiness(
  store,require_execution_enabled=False,require_private_submission=False
 )
 # A local Anvil fork can safely simulate the reviewed V2 contract bytecode
 # while the mainnet executor remains paused and unallowlisted. The 300 Gwei
 # worker ceiling still governs any later live execution.
 # Only identity, registry, RPC and contract wiring are required on mainnet;
 # pause/allowlist and legacy V1 gas-cap checks are applied to the fork's V2.
 simulation_missing=[
  item for item in simulation_readiness.get("missing",[])
  if not any(marker in item.lower() for marker in (
   "executor paused","no explicitly approved morpho markets",
   "not allowlisted","assets not allowlisted","legacy gas-price ceiling"
  ))
 ]
 identity_ok=all(simulation_readiness.get(k) for k in (
  "owner_matches_signer","deployment_registry_verified","morpho_matches","router_matches"
 ))
 if simulation_missing or not identity_ok:
  blocked={**simulation_readiness,"missing":simulation_missing or ["executor identity or deployment registry verification failed"]}
  diagnostics_written = _record_readiness_blocked_simulations(store, blocked)
  return {"ok":not enabled,"enabled":enabled,"broadcast":False,
          "status":"simulation_blocked_by_identity_or_rpc",
          "simulation_missing":blocked.get("missing",[]),
          "execution_missing":readiness.get("missing",[]),
          "diagnostic_rows_persisted":diagnostics_written,
          "diagnostic_status":"blocked; no exact fork simulation performed",
          "reconciliation":reconciliation}
 key,_key_source=resolve_polygon_execution_key()
 address=_resolve_executor_address(store)
 if not key or not address: raise RuntimeError("Missing Polygon signer or deployed Morpho executor")
 base_w3,rpc_source=connect_polygon_web3(timeout=15,require_code=(MORPHO,QUOTER_V2,SWAP_ROUTER,MULTICALL3))
 account=base_w3.eth.account.from_key(key)
 executor_address=Web3.to_checksum_address(address)
 if not base_w3.eth.get_code(executor_address): raise RuntimeError("Morpho executor has no runtime bytecode")
 actual_executor=base_w3.eth.contract(address=executor_address,abi=EXECUTOR_ABI)
 actual_morpho=base_w3.eth.contract(address=MORPHO,abi=MORPHO_ABI)
 actual_quoter=base_w3.eth.contract(address=QUOTER_V2,abi=QUOTER_ABI)
 owner=Web3.to_checksum_address(actual_executor.functions.owner().call())
 fork_block=int(base_w3.eth.block_number)
 fork_rpc_url=rpc_source or getattr(base_w3.provider,"endpoint_uri",None)
 fork_process=None
 with store.connect() as conn:
  conn.execute("""CREATE TABLE IF NOT EXISTS morpho_liquidation_simulations (
   simulation_id bigserial PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now(),
   market_id text NOT NULL,borrower_address text NOT NULL,repay_bps integer NOT NULL,
   status text NOT NULL,estimated_net_profit_usd numeric,gas_cost_usd numeric,
   gas_price_wei numeric(78,0),gas_limit numeric(78,0),evidence jsonb NOT NULL DEFAULT '{}'::jsonb)""")
 with store.connect() as conn:
  with conn.cursor() as cur:
   cur.execute("""WITH ranked AS (
     SELECT p.market_id,p.borrower_address,p.repay_bps,p.evidence,
       p.net_profit_usd AS planned_net_usd,
       COALESCE(NULLIF(p.evidence->>'current_debt_usd','')::numeric,0) AS debt_usd,
       ROW_NUMBER() OVER(PARTITION BY p.market_id,lower(p.borrower_address),p.repay_bps
         ORDER BY p.created_at DESC) AS rn
     FROM morpho_liquidation_plans p
     JOIN morpho_liquidation_candidates c
       ON c.market_id=p.market_id AND lower(c.borrower_address)=lower(p.borrower_address)
     WHERE p.status IN ('awaiting_exact_transaction_simulation','gas_estimate_unavailable','gas_conversion_unavailable','net_unprofitable_estimate')
       AND p.repay_bps>0 AND p.created_at>now()-interval '30 minutes'
       AND COALESCE(p.gross_profit_usd,0)>0
       AND c.status='unhealthy_candidate'
       AND NOT EXISTS (SELECT 1 FROM morpho_liquidation_simulations s
         WHERE s.market_id=p.market_id AND lower(s.borrower_address)=lower(p.borrower_address)
           AND s.repay_bps=p.repay_bps AND s.created_at>=p.created_at)
       AND NOT EXISTS (SELECT 1 FROM morpho_liquidation_attempts a
         WHERE a.market_id=p.market_id AND lower(a.borrower_address)=lower(p.borrower_address)
         AND (a.status='broadcast_pending' OR a.created_at>now()-interval '5 minutes'))
    )
    SELECT market_id,borrower_address,repay_bps,evidence
    FROM ranked WHERE rn=1
    ORDER BY planned_net_usd DESC NULLS LAST,debt_usd DESC,repay_bps DESC LIMIT %s""",(int(limit),))
   rows=cur.fetchall()
 if not rows:
  return {"ok":True,"enabled":enabled,"broadcast":False,
          "status":"no_unsimulated_positive_gross_candidates","processed":0,
          "readiness":readiness,"reconciliation":reconciliation}
 try:
  print(f"[morpho-simulation] starting Anvil fork block={fork_block} plan_variants={len(rows)}",flush=True)
  fork_process,w3=_start_anvil_polygon_fork(fork_rpc_url,fork_block)
  print("[morpho-simulation] Anvil RPC ready; deploying reviewed V2 locally",flush=True)
  executor,local_executor_hash=_deploy_local_v2_executor(w3,owner)
  print(f"[morpho-simulation] local V2 deployed address={executor.address}",flush=True)
  morpho=w3.eth.contract(address=MORPHO,abi=MORPHO_ABI)
  quoter=w3.eth.contract(address=QUOTER_V2,abi=QUOTER_ABI)
 except Exception as fork_exc:
  if fork_process is not None:
   try: fork_process.terminate(); fork_process.wait(timeout=5)
   except Exception:
    try: fork_process.kill()
    except Exception: pass
  for market_id,borrower,planned_bps,_plan_evidence in rows:
   try:
    diagnostic={"simulation_environment":"anvil_polygon_mainnet_fork",
      "simulation_fork_block":fork_block,"error":type(fork_exc).__name__,
      "message":redact_secrets(fork_exc)[:300],"broadcast":False}
    with store.connect() as conn:
     conn.execute("""INSERT INTO morpho_liquidation_simulations
      (market_id,borrower_address,repay_bps,status,evidence)
      VALUES(%s,%s,%s,'local_fork_unavailable',%s::jsonb)""",
      (str(market_id),str(borrower),int(planned_bps),json.dumps(diagnostic,default=str)))
   except Exception:
    pass
  return {"ok":False,"enabled":enabled,"broadcast":False,
          "status":"local_fork_unavailable","error":type(fork_exc).__name__,
          "reason":"Exact fork simulation was not performed; no live transaction was submitted.",
          "readiness":readiness,"reconciliation":reconciliation}
 results=[]
 best=None
 best_context=None
 try:
  for candidate_index,(market_id,borrower,planned_bps,plan_evidence) in enumerate(rows,1):
   print(f"[morpho-simulation] plan variant {candidate_index}/{len(rows)} market={market_id} borrower={borrower} repay_bps={planned_bps}",flush=True)
   try:
    if isinstance(plan_evidence,str):
     plan_evidence=json.loads(plan_evidence)
    mid=bytes.fromhex(str(market_id)[2:])
    _allow_local_market_for_simulation(w3,executor,morpho,str(market_id),owner,plan_evidence)
    position=morpho.functions.position(mid,Web3.to_checksum_address(borrower)).call()
    if int(position[1])<=0:
     results.append({"market_id":str(market_id),"borrower":str(borrower),"status":"position_no_longer_borrowing"})
     continue
    bps=int(planned_bps)
    item=_execute_one(store,w3,account,executor,quoter,morpho,str(market_id),
                      borrower,position,repay_bps=bps,allow_broadcast=False,
                      planned_route=plan_evidence,force_exact_simulation=True)
    item["repay_bps"]=bps
    item["planned_estimated_net_profit_usd"]=plan_evidence.get("estimated_net_profit_usd")
    item["planned_gas_cost_usd"]=plan_evidence.get("gas_cost_usd")
    item["planned_gas_limit_estimate"]=plan_evidence.get("gas_limit_estimate")
    item["simulation_environment"]="anvil_polygon_mainnet_fork"
    item["simulation_fork_block"]=fork_block
    item["simulation_executor_version"]="v2_local_deployment_worker_cap_300_gwei"
    item["simulation_executor_code_hash"]=local_executor_hash
    item["simulation_executor_address"]=executor.address
    item["mainnet_executor_address"]=executor_address
    item["broadcast"]=False
    with store.connect() as conn:
     conn.execute("""INSERT INTO morpho_liquidation_simulations
      (market_id,borrower_address,repay_bps,status,estimated_net_profit_usd,gas_cost_usd,
       gas_price_wei,gas_limit,evidence)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
      (str(market_id),str(borrower),bps,item.get("status"),
       item.get("estimated_net_profit_usd"),item.get("gas_cost_usd"),
       str(item.get("gas_price_wei")) if item.get("gas_price_wei") is not None else None,
       item.get("gas_limit"),json.dumps(item,default=str)))
    results.append({"market_id":str(market_id),"borrower":str(borrower),
                    "status":"profitable_simulation" if item.get("status")=="simulated" and Decimal(str(item.get("estimated_net_profit_usd","0")))>0 else "exact_simulation_not_profitable",
                    "best_size":item,"sizes_tested":1})
    if item.get("status")=="simulated" and Decimal(str(item.get("estimated_net_profit_usd","0")))>0:
     best=item
     best_context=(str(market_id),str(borrower),bps,item)
     print(f"[morpho-simulation] positive exact net found; handing off immediately market={market_id} borrower={borrower} net_usd={item.get('estimated_net_profit_usd')}",flush=True)
     break
   except Exception as exc:
    diagnostic={"simulation_environment":"anvil_polygon_mainnet_fork",
      "simulation_fork_block":fork_block,"error":type(exc).__name__,
      "message":redact_secrets(exc)[:300],"broadcast":False}
    try:
     with store.connect() as conn:
      conn.execute("""INSERT INTO morpho_liquidation_simulations
       (market_id,borrower_address,repay_bps,status,evidence)
       VALUES(%s,%s,%s,'simulation_error',%s::jsonb)""",
       (str(market_id),str(borrower),int(planned_bps),json.dumps(diagnostic,default=str)))
    except Exception:
     pass
    results.append({"status":"error","market_id":str(market_id),"borrower":str(borrower),
                    "error":type(exc).__name__,"message":redact_secrets(exc)[:300]})
 finally:
  if fork_process is not None and fork_process.poll() is None:
   try:
    fork_process.terminate()
    fork_process.wait(timeout=8)
   except Exception:
    try: fork_process.kill()
    except Exception: pass
 if best_context is None:
  return {"ok":True,"enabled":enabled,"broadcast":False,"processed":len(results),
          "profitable_simulations":0,"results":results,"reconciliation":reconciliation,"readiness":readiness}
 if enabled:
  activation_fee_data=live_polygon_fee_data(base_w3)
  activation_gas_price=int(activation_fee_data["gas_price_wei"])
  if not gas_price_within_cap(activation_gas_price):
   return {"ok":True,"enabled":True,"broadcast":False,
           "status":"execution_gas_ceiling_exceeded",
           "reason":"Live Polygon gas exceeds the 300 Gwei ceiling; no allowlist, pause or liquidation transaction was submitted.",
           "gas_price_wei":str(activation_gas_price),
           "gas_price_cap_wei":str(max_gas_price_wei()),
           "best_simulation":best,"processed":len(results),"results":results,
           "readiness":morpho_execution_readiness(store,True,True)}
  market_id,borrower,bps,planned_item=best_context
  admin_actions=[]
  try:
   # Least-privilege activation: only the exact route assets and market that passed
   # the disposable-fork simulation are enabled. No broad market/asset wildcard.
   route_assets=planned_item.get("swap_tokens") or []
   if not route_assets:
    raise RuntimeError("profitable fork simulation did not retain its exact swap-token path")
   admin_actions.append({"action":"allow_route_assets",
                         "result":configure_morpho_allowlist(store,route_assets,True)})
   admin_actions.append({"action":"allow_exact_market",
                         "result":update_morpho_market_allowlist(store,[market_id],True)})
   if actual_executor.functions.paused().call():
    admin_actions.append({"action":"unpause_after_profitable_simulation",
                          "result":set_morpho_executor_paused(store,False)})
   # Charge one-time activation transactions against this first liquidation's
   # expected net, so a positive swap alone cannot trigger a net-negative launch.
   admin_hashes=[]
   for action in admin_actions:
    result=action.get("result") or {}
    for row in result.get("results",[]):
     if row.get("tx_hash"): admin_hashes.append(row["tx_hash"])
    if result.get("transaction_hash"): admin_hashes.append(result["transaction_hash"])
   admin_gas_wei=0
   for tx_hash in admin_hashes:
    try:
     receipt=base_w3.eth.get_transaction_receipt(tx_hash)
     admin_gas_wei += int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
    except Exception:
     pass
   native_usd=Decimal(str(planned_item.get("native_price_usd") or "0"))
   admin_cost_usd=(Decimal(admin_gas_wei)/Decimal(10**18))*native_usd
   net_after_admin=Decimal(str(best.get("estimated_net_profit_usd") or "0"))-admin_cost_usd
   if net_after_admin<=0:
    return {"ok":True,"enabled":True,"broadcast":False,"status":"activation_cost_exceeds_profit",
            "reason":"The exact fork result did not cover the measured one-time on-chain activation gas.",
            "best_simulation":best,"admin_actions":admin_actions,
            "activation_admin_gas_wei":str(admin_gas_wei),
            "activation_admin_cost_usd":str(admin_cost_usd),
            "estimated_net_after_activation_usd":str(net_after_admin),
            "processed":len(results),"results":results,
            "readiness":morpho_execution_readiness(store,True,True)}
   readiness=morpho_execution_readiness(store,require_execution_enabled=True,require_private_submission=True)
   if not readiness.get("ok"):
    return {"ok":True,"enabled":True,"broadcast":False,"status":"simulated_but_broadcast_blocked",
            "reason":"Exact simulation was profitable, but the final mainnet readiness recheck failed.",
            "best_simulation":best,"admin_actions":admin_actions,"processed":len(results),
            "results":results,"readiness":readiness}
   market_bytes=bytes.fromhex(str(market_id)[2:])
   actual_position=actual_morpho.functions.position(market_bytes,Web3.to_checksum_address(borrower)).call()
   final=_execute_one(store,base_w3,account,actual_executor,actual_quoter,actual_morpho,
                      market_id,borrower,actual_position,repay_bps=bps,allow_broadcast=True,
                      planned_route=planned_item)
   if final.get("tx_hash"):
    with store.connect() as conn:
     conn.execute("UPDATE morpho_liquidation_attempts SET evidence=evidence || %s::jsonb WHERE tx_hash=%s",
                  (json.dumps({"activation_admin_gas_wei":str(admin_gas_wei),
                               "activation_admin_cost_usd":str(admin_cost_usd),
                               "activation_admin_tx_hashes":admin_hashes}),final["tx_hash"]))
   final["activation_admin_gas_wei"]=str(admin_gas_wei)
   final["activation_admin_cost_usd"]=str(admin_cost_usd)
   if final.get("realized_net_profit_usd") is not None:
    final["net_after_activation_admin_usd"]=str(Decimal(str(final["realized_net_profit_usd"]))-admin_cost_usd)
   return {"ok":final.get("status") not in ("error","reverted"),"enabled":True,
           "broadcast":final.get("status") in ("confirmed","confirmed_unprofitable","reverted","confirmed_unverified"),
           "best_simulation":best,"execution":final,"admin_actions":admin_actions,
           "processed":len(results),"results":results,
           "simulation_environment":"anvil_polygon_mainnet_fork","simulation_fork_block":fork_block,
           "readiness":readiness}
  except Exception as activation_exc:
   return {"ok":False,"enabled":True,"broadcast":False,"status":"activation_or_execution_error",
           "error":type(activation_exc).__name__,"message":redact_secrets(activation_exc)[:300],
           "best_simulation":best,"admin_actions":admin_actions,"processed":len(results),
           "results":results,"readiness":morpho_execution_readiness(store,True,True)}
 return {"ok":True,"enabled":False,"broadcast":False,"best_simulation":best,
         "processed":len(results),"profitable_simulations":sum(1 for x in results if x.get("status")=="profitable_simulation"),
         "results":results,"reconciliation":reconciliation,"readiness":readiness}
 return {"ok":True,"enabled":False,"broadcast":False,"best_simulation":best,
         "processed":len(results),"profitable_simulations":sum(1 for x in results if x.get("status")=="profitable_simulation"),
         "results":results,"reconciliation":reconciliation,"readiness":readiness}


def morpho_execution_readiness(store,require_execution_enabled=True,require_private_submission=True) -> dict[str, Any]:
 missing=[]
 key,_key_source=resolve_polygon_execution_key()
 address=_resolve_executor_address(store)
 w3=None
 rpc_source=None
 try:
  w3,rpc_source=connect_polygon_web3(timeout=10,require_code=(MORPHO,QUOTER_V2,SWAP_ROUTER,MULTICALL3))
 except Exception as rpc_exc:
  missing.append("verified Polygon RPC unavailable: "+type(rpc_exc).__name__)
 if require_execution_enabled and not _truth("KRATOS_MORPHO_EXECUTION_ENABLED"):
  missing.append("dedicated Morpho execution flag is disabled")
 private_status=private_submission_status()
 if require_private_submission and not private_status["ok"]:
  missing.append("Polygon private transaction submission: "+private_status["reason"])
 if not key: missing.append("Polygon signer key")
 if not address: missing.append("deployed Morpho executor address")
 try:
  if not 10<=int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS","100"))<=500: missing.append("slippage must be 10-500 bps")
  if not 100<=int(os.getenv("MORPHO_REPAY_BPS","2000"))<=10000: missing.append("repay fraction must be 100-10000 bps")
 except ValueError:
  missing.append("numeric slippage/repay configuration")
 result={"ok":False,"chain_id":CHAIN_ID,"enabled":_truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
         "private_submission":private_status,"broadcast_enabled":False,"missing":missing}
 if key and address and w3 is not None:
  try:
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
   legacy_gas_cap = None
   try:
    selector=Web3.keccak(text="MAX_GAS_PRICE_WEI()")[:4]
    raw_cap=w3.eth.call({"to":address,"data":selector})
    if len(raw_cap)>=32:
     value=int.from_bytes(raw_cap[-32:],"big")
     legacy_gas_cap=value if value>0 else None
   except Exception:
    pass
   live_gas_price = int(w3.eth.gas_price)
   configured_gas_cap = max_gas_price_wei()
   execution_gas_eligible = gas_price_within_cap(live_gas_price)
   if require_execution_enabled and not execution_gas_eligible:
    missing.append("live Polygon gas price exceeds the 300 Gwei execution ceiling")
   if legacy_gas_cap is not None and live_gas_price > legacy_gas_cap:
    missing.append("deployed executor has immutable legacy gas-price ceiling: "+str(legacy_gas_cap)+" wei, below live gas price "+str(live_gas_price)+" wei")
   result.update({"legacy_gas_price_cap_wei":legacy_gas_cap,
                  "live_gas_price_wei":str(live_gas_price),
                  "execution_gas_price_cap_wei":str(configured_gas_cap),
                  "execution_gas_eligible":execution_gas_eligible})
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
   result.update({"rpc_source": "configured" if rpc_source == (os.getenv("POLYGON_RPC_URL") or "").strip() else "public_fallback", "executor":Web3.to_checksum_address(address),"signer":account.address,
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
  elif address and "morpho_contract" in locals() and "executor" in locals():
   with store.connect() as conn, conn.cursor() as cur:
    cur.execute("SELECT market_id FROM morpho_market_allowlist WHERE enabled=true")
    approved_ids=[row[0] for row in cur.fetchall()]
   for market_id in approved_ids:
    try:
     market_bytes=bytes.fromhex(market_id[2:])
     market_params=morpho_contract.functions.idToMarketParams(market_bytes).call()
     if not executor.functions.allowedMarket(market_bytes).call():
      missing.append("Morpho market is not allowlisted on-chain: "+market_id)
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
 key,_key_source=resolve_polygon_execution_key()
 address=_resolve_executor_address(store)
 if not key or not address: raise RuntimeError("Missing Polygon signer or executor")
 w3,rpc_source=connect_polygon_web3(timeout=15,require_code=(MORPHO,QUOTER_V2,SWAP_ROUTER,MULTICALL3))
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
  admin_gas_cap=max_gas_price_wei()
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
  if w3.eth.get_balance(account.address)<gas*admin_gas_price:
   raise RuntimeError("Insufficient POL for the allowlist transaction gas")
  with _NONCE_LOCK:
   tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
   signed=w3.eth.account.sign_transaction(fn.build_transaction(tx),private_key=key)
   tx_hash=send_polygon_raw_transaction(signed.raw_transaction,w3)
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


def set_morpho_executor_paused(store, paused: bool) -> dict[str, Any]:
 if not isinstance(paused,bool): raise ValueError("paused must be a boolean")
 key,_key_source=resolve_polygon_execution_key()
 address=_resolve_executor_address(store)
 if not key or not address: raise RuntimeError("Missing Polygon signer or verified Morpho executor")
 w3,rpc_source=connect_polygon_web3(timeout=15,require_code=(MORPHO,QUOTER_V2,SWAP_ROUTER,MULTICALL3))
 account=w3.eth.account.from_key(key)
 executor=w3.eth.contract(address=address,abi=EXECUTOR_ABI)
 if executor.functions.owner().call().lower()!=account.address.lower():
  raise RuntimeError("Signer is not executor owner")
 current=bool(executor.functions.paused().call())
 if current==paused:
  return {"ok":True,"status":"already_paused" if paused else "already_unpaused",
          "executor":address,"owner":account.address,"paused":current,"transaction_hash":None}
 if not paused:
  preflight=morpho_execution_readiness(store,require_execution_enabled=False,require_private_submission=True)
  blockers=[x for x in preflight.get("missing",[]) if x not in ("executor paused","dedicated Morpho execution flag is disabled")]
  if blockers:
   raise RuntimeError("Cannot unpause Morpho executor until prerequisites pass: "+", ".join(blockers))
 fn_call=executor.functions.setPaused(paused)
 gas_price=int(w3.eth.gas_price); gas_cap=max_gas_price_wei()
 if gas_cap<=0 or gas_price>gas_cap:
  raise RuntimeError("Pause-control transaction blocked by 300 Gwei Polygon gas-price ceiling")
 tx={"from":account.address,"chainId":CHAIN_ID,
     "nonce":w3.eth.get_transaction_count(account.address,"pending"),"gasPrice":gas_price}
 gas=int(fn_call.estimate_gas(tx))*6//5
 max_units=int(os.getenv("MORPHO_ADMIN_MAX_GAS_UNITS","150000"))
 if gas>max_units: raise RuntimeError("Pause-control transaction exceeds configured gas-unit cap")
 tx["gas"]=gas
 if w3.eth.get_balance(account.address)<gas*gas_price:
  raise RuntimeError("Insufficient POL for pause-control transaction gas")
 fn_call.call(tx)
 with _NONCE_LOCK:
  tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
  signed=w3.eth.account.sign_transaction(fn_call.build_transaction(tx),private_key=key)
  tx_hash=send_polygon_raw_transaction(signed.raw_transaction,w3)
 receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
 if int(receipt.status)!=1: raise RuntimeError("Morpho pause-control transaction reverted")
 verified=bool(executor.functions.paused().call())
 if verified!=paused: raise RuntimeError("Morpho pause state failed on-chain verification")
 txid=tx_hash.hex()
 if not txid.startswith("0x"): txid="0x"+txid
 return {"ok":True,"status":"paused" if paused else "unpaused","executor":address,
         "owner":account.address,"paused":verified,"transaction_hash":txid,
         "block_number":int(receipt.blockNumber),"gas_used":int(receipt.gasUsed)}

def morpho_profit_milestone(store) -> dict[str, Any]:
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("SELECT count(*) FROM morpho_liquidation_attempts WHERE status='confirmed' AND net_profit_usd>0")
  count=int(cur.fetchone()[0])
 return {"profitable_confirmed_transactions":count,"target":10,"discord_unlocked":count>=10}

def update_morpho_market_allowlist(store, market_ids: list[str], enabled: bool = True) -> dict[str, Any]:
 if not market_ids or len(market_ids)>100: raise ValueError("Provide 1 to 100 market IDs")
 key,_key_source=resolve_polygon_execution_key()
 address=_resolve_executor_address(store)
 if not key or not address: raise RuntimeError("Missing Polygon signer or deployed Morpho executor")
 w3,rpc_source=connect_polygon_web3(timeout=15,require_code=(MORPHO,QUOTER_V2,SWAP_ROUTER,MULTICALL3))
 account=w3.eth.account.from_key(key)
 executor=w3.eth.contract(address=Web3.to_checksum_address(address),abi=EXECUTOR_ABI)
 morpho=w3.eth.contract(address=MORPHO,abi=MORPHO_ABI)
 if executor.functions.owner().call().lower()!=account.address.lower():
  raise RuntimeError("Signer is not executor owner")
 if executor.functions.morpho().call().lower()!=MORPHO.lower():
  raise RuntimeError("Executor is connected to a different Morpho deployment")
 results=[]
 for raw in market_ids:
  market_id=str(raw).lower()
  if not market_id.startswith("0x") or len(market_id)!=66:
   raise ValueError("Invalid Morpho market ID: "+market_id[:80])
  try: market_bytes=bytes.fromhex(market_id[2:])
  except ValueError: raise ValueError("Invalid Morpho market ID encoding")
  params=morpho.functions.idToMarketParams(market_bytes).call()
  calculated=Web3.keccak(w3.codec.encode(
   ["address","address","address","address","uint256"],list(params)
  ))
  if calculated!=market_bytes:
   raise ValueError("Market ID does not match live Polygon Morpho parameters: "+market_id)
  if enabled:
   if not executor.functions.allowedAsset(params[0]).call() or not executor.functions.allowedAsset(params[1]).call():
    raise RuntimeError("Allowlist both market tokens before approving this market: "+market_id)
  current=bool(executor.functions.allowedMarket(market_bytes).call())
  if current!=bool(enabled):
   fn=executor.functions.setMarketAllowed(market_bytes,bool(enabled))
   gas_price=int(w3.eth.gas_price); gas_cap=max_gas_price_wei()
   if gas_cap<=0 or gas_price>gas_cap:
    raise RuntimeError("Market allowlist transaction blocked by 300 Gwei Polygon gas-price ceiling")
   tx={"from":account.address,"chainId":CHAIN_ID,
       "nonce":w3.eth.get_transaction_count(account.address,"pending"),
       "gasPrice":gas_price}
   gas=int(fn.estimate_gas(tx))*6//5
   max_units=int(os.getenv("MORPHO_ADMIN_MAX_GAS_UNITS","150000"))
   if gas>max_units: raise RuntimeError("Market allowlist transaction exceeds configured gas-unit cap")
   tx["gas"]=gas
   if w3.eth.get_balance(account.address)<gas*gas_price:
    raise RuntimeError("Insufficient POL for market allowlist transaction gas")
   fn.call(tx)
   with _NONCE_LOCK:
    tx["nonce"]=w3.eth.get_transaction_count(account.address,"pending")
    signed=w3.eth.account.sign_transaction(fn.build_transaction(tx),private_key=key)
    tx_hash=send_polygon_raw_transaction(signed.raw_transaction,w3)
   receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
   if int(receipt.status)!=1: raise RuntimeError("On-chain Morpho market allowlist transaction reverted")
   current=bool(executor.functions.allowedMarket(market_bytes).call())
   if current!=bool(enabled): raise RuntimeError("On-chain market allowlist state did not verify")
   txid=tx_hash.hex()
   if not txid.startswith("0x"): txid="0x"+txid
  else:
   txid=None
  with store.connect() as conn:
   conn.execute("""INSERT INTO morpho_market_allowlist(market_id,approved_at,approved_by,enabled)
    VALUES(%s,now(),'operator',%s) ON CONFLICT(market_id) DO UPDATE SET
    enabled=EXCLUDED.enabled,approved_at=now(),approved_by='operator'""",
    (market_id,bool(enabled)))
  results.append({"market_id":market_id,"status":"allowed" if enabled else "revoked",
                  "onchain_allowed":current,"transaction_hash":txid})
 return {"ok":True,"enabled":bool(enabled),"executor":address,"owner":account.address,"results":results}

def list_morpho_market_allowlist(store) -> list[dict[str, Any]]:
 with store.connect() as conn, conn.cursor() as cur:
  cur.execute("SELECT market_id,approved_at,approved_by,enabled FROM morpho_market_allowlist ORDER BY approved_at DESC")
  return [{"market_id":r[0],"approved_at":r[1],"approved_by":r[2],"enabled":r[3]} for r in cur.fetchall()]

def execute_morpho_candidates(store, limit=50):
 """Run the Morpho simulation/execution worker under a cross-instance DB lock."""
 try:
  with store.connect() as lock_conn:
   lock_row=lock_conn.execute(
    "SELECT pg_try_advisory_lock(137,4201) AS locked"
   ).fetchone()
   locked=lock_row.get("locked") if isinstance(lock_row,dict) else lock_row[0]
   if not locked:
    return {"ok":True,"enabled":_truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
            "broadcast":False,"status":"execution_worker_busy","processed":0}
   try:
    return _execute_morpho_candidates_impl(store,limit=limit)
   finally:
    lock_conn.execute("SELECT pg_advisory_unlock(137,4201)")
 except Exception as exc:
  return {"ok":False,"enabled":_truth("KRATOS_MORPHO_EXECUTION_ENABLED"),
          "broadcast":False,"status":"execution_worker_error",
          "error":type(exc).__name__,"message":redact_secrets(exc)[:300]}

