"""Read-only Polygon Impermax V2 LP-collateral liquidation discovery.

Enumerates the verified Impermax Factory registry, indexes Borrow events from
each active Borrowable, and re-reads Collateral.accountLiquidity at a pinned
block. LP collateral USD is independently checked from Uniswap reserves and
the protocol's TWAP-derived getPrices(). No signing or transaction broadcast.
"""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal
from typing import Any

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

from polygon_rpc import polygon_rpc_urls, connect_polygon_web3
from collectors import http_json
from position_economics import collateral_snapshot, polygon_gas_market

CHAIN_ID=137
ROUTER=Web3.to_checksum_address("0x7C79A1c2152665273ebD50e9E88d92A887a83BA0")
FACTORY_EXPECTED=Web3.to_checksum_address("0xBB92270716C8c424849F17cCc12F4F24AD4064D6")
SCALE=10**18
START_BLOCK=int(os.getenv("IMPERMAX_START_BLOCK","0"))
MAX_POOLS=max(1,min(300,int(os.getenv("IMPERMAX_MAX_POOLS","200"))))
MAX_BORROWERS=max(1,min(5000,int(os.getenv("IMPERMAX_MAX_BORROWERS_PER_SCAN","1500"))))
RECENT_WINDOW=max(1000,min(500000,int(os.getenv("IMPERMAX_RECENT_WINDOW_BLOCKS","50000"))))
CHUNK=max(100,min(5000,int(os.getenv("IMPERMAX_LOG_CHUNK_BLOCKS","1000"))))

ROUTER_ABI=[
 {"type":"function","name":"factory","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]}
]
FACTORY_ABI=[
 {"type":"function","name":"allLendingPoolsLength","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"allLendingPools","stateMutability":"view","inputs":[{"type":"uint256"}],"outputs":[{"type":"address"}]},
 {"type":"function","name":"getLendingPool","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[
  {"type":"bool"},{"type":"uint24"},{"type":"address"},{"type":"address"},{"type":"address"}]},
 {"type":"function","name":"simpleUniswapOracle","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
]
BORROWABLE_ABI=[
 {"type":"function","name":"underlying","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"collateral","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"totalBorrows","stateMutability":"view","inputs":[],"outputs":[{"type":"uint112"}]},
 {"type":"function","name":"borrowBalance","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
 {"type":"event","name":"Borrow","anonymous":False,"inputs":[
  {"indexed":True,"name":"sender","type":"address"},
  {"indexed":True,"name":"borrower","type":"address"},
  {"indexed":True,"name":"receiver","type":"address"},
  {"indexed":False,"name":"borrowAmount","type":"uint256"},
  {"indexed":False,"name":"repayAmount","type":"uint256"},
  {"indexed":False,"name":"accountBorrowsPrior","type":"uint256"},
  {"indexed":False,"name":"accountBorrows","type":"uint256"},
  {"indexed":False,"name":"totalBorrows","type":"uint256"}]},
]
COLLATERAL_ABI=[
 {"type":"function","name":"underlying","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"borrowable0","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"borrowable1","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"simpleUniswapOracle","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"exchangeRate","stateMutability":"nonpayable","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"accountLiquidity","stateMutability":"nonpayable","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"},{"type":"uint256"}]},
 {"type":"function","name":"getPrices","stateMutability":"nonpayable","inputs":[],"outputs":[{"type":"uint256"},{"type":"uint256"}]},
 {"type":"function","name":"safetyMarginSqrt","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"liquidationIncentive","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"liquidationFee","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"liquidationPenalty","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
]
PAIR_ABI=[
 {"type":"function","name":"token0","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"token1","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"getReserves","stateMutability":"view","inputs":[],"outputs":[{"type":"uint112"},{"type":"uint112"},{"type":"uint32"}]},
 {"type":"function","name":"totalSupply","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
]
TOKEN_ABI=[
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"symbol","stateMutability":"view","inputs":[],"outputs":[{"type":"string"}]},
]
BORROW_TOPIC=Web3.to_hex(Web3.keccak(text="Borrow(address,address,address,uint256,uint256,uint256,uint256,uint256)"))

DDL="""
CREATE TABLE IF NOT EXISTS impermax_scan_state(
 cursor_key text PRIMARY KEY,cursor_block bigint NOT NULL,updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS impermax_borrowers(
 borrower_address text NOT NULL,pool_pair text NOT NULL,first_seen_block bigint NOT NULL,
 last_seen_block bigint NOT NULL,last_checked_at timestamptz,
 PRIMARY KEY(borrower_address,pool_pair)
);
CREATE INDEX IF NOT EXISTS impermax_borrowers_due_idx ON impermax_borrowers(last_checked_at);
CREATE TABLE IF NOT EXISTS impermax_liquidation_candidates(
 candidate_id bigserial PRIMARY KEY,observed_at timestamptz NOT NULL DEFAULT now(),
 chain_id integer NOT NULL,borrower_address text NOT NULL,pool_pair text NOT NULL,
 debt_market text NOT NULL,collateral_market text NOT NULL,debt_asset text NOT NULL,
 collateral_asset text NOT NULL,debt_balance_raw numeric(78,0) NOT NULL,
 collateral_balance_raw numeric(78,0) NOT NULL,debt_value_usd numeric,
 collateral_value_usd numeric,shortfall_usd numeric,verified_block bigint NOT NULL,
 status text NOT NULL,evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(borrower_address,pool_pair,debt_market)
);
CREATE INDEX IF NOT EXISTS impermax_candidates_status_idx
 ON impermax_liquidation_candidates(status,observed_at DESC);
"""

def _cursor(store):
 with store.connect() as conn,conn.cursor() as cur:
  cur.execute("SELECT cursor_block FROM impermax_scan_state WHERE cursor_key='polygon_impermax_borrow'")
  row=cur.fetchone()
  return int(row[0]) if row else None

def _set_cursor(store,block):
 with store.connect() as conn:
  conn.execute("""INSERT INTO impermax_scan_state(cursor_key,cursor_block)
   VALUES('polygon_impermax_borrow',%s) ON CONFLICT(cursor_key) DO UPDATE
   SET cursor_block=EXCLUDED.cursor_block,updated_at=now()""",(block,))

def _price_batch(addresses):
 ids=["polygon:"+x.lower() for x in sorted(set(addresses))]
 out={}
 for i in range(0,len(ids),50):
  payload=http_json("https://coins.llama.fi/prices/current/"+",".join(ids[i:i+50]),timeout=15)
  out.update(payload.get("coins") or {})
 return out

def _token_meta(w3,address,block):
 c=w3.eth.contract(address=Web3.to_checksum_address(address),abi=TOKEN_ABI)
 decimals=int(c.functions.decimals().call(block_identifier=block))
 try: symbol=str(c.functions.symbol().call(block_identifier=block))
 except Exception: symbol="UNKNOWN"
 if decimals<0 or decimals>36: raise ValueError("invalid ERC20 decimals")
 return decimals,symbol

def _connect(start,end,borrowables):
 errors=[]
 for url in polygon_rpc_urls():
  try:
   w3=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":25}))
   w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
   if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID: continue
   found=set()
   scan_end=min(end,int(w3.eth.block_number))
   for index,(borrowable,pair) in enumerate(borrowables,1):
    for lo in range(start,scan_end+1,CHUNK):
     hi=min(scan_end,lo+CHUNK-1)
     logs=w3.eth.get_logs({"address":borrowable,"fromBlock":lo,"toBlock":hi,"topics":[BORROW_TOPIC]})
     for log in logs:
      topics=log.get("topics") or []
      if len(topics)<3: continue
      borrower=Web3.to_checksum_address("0x"+bytes(topics[2])[-20:].hex())
      if int(borrower,16): found.add((borrower,pair))
     if hi<scan_end: time.sleep(max(0.0,float(os.getenv("IMPERMAX_LOG_DELAY_SECONDS","0.04"))))
    if index % 5 == 0 or index == len(borrowables):
     print(f"[impermax] borrowable log progress={index}/{len(borrowables)} borrowers={len(found)} blocks={start}-{scan_end}",flush=True)
   return w3,found,url,scan_end,int(w3.eth.block_number)
  except Exception as exc:
   errors.append(type(exc).__name__+": "+str(exc)[:140])
 raise RuntimeError("Impermax Polygon Borrow log scan failed: "+" | ".join(errors[-5:]))

def _lp_price_from_twap(token_price_usd: Decimal, token_decimals: int, lp_decimals: int, lp_per_token_raw: int) -> Decimal | None:
 if token_price_usd<=0 or lp_per_token_raw<=0 or token_decimals<0 or lp_decimals<0:
  return None
 return token_price_usd*Decimal(10**lp_decimals)*Decimal(SCALE)/(Decimal(10**token_decimals)*Decimal(lp_per_token_raw))

def _price_usd(prices,address):
 item=prices.get("polygon:"+address.lower()) or {}
 try: value=Decimal(str(item.get("price") or "0"))
 except Exception: value=Decimal(0)
 return value if value>0 else None

def scan_impermax_liquidations(store,run_id):
 if os.getenv("ACTIVE_CHAIN","polygon").lower()!="polygon":
  return {"ok":True,"skipped":True,"reason":"Impermax adapter is Polygon-only","broadcast":False}
 with store.connect() as conn: conn.execute(DDL)
 w3,rpc_probe=connect_polygon_web3(timeout=20,require_code=(ROUTER,FACTORY_EXPECTED))
 block=int(w3.eth.block_number)
 router=w3.eth.contract(address=ROUTER,abi=ROUTER_ABI)
 factory_address=Web3.to_checksum_address(router.functions.factory().call(block_identifier=block))
 if factory_address!=FACTORY_EXPECTED: raise RuntimeError("Impermax Router factory does not match verified Polygon Factory")
 if not w3.eth.get_code(factory_address,block_identifier=block): raise RuntimeError("Impermax Factory has no Polygon bytecode")
 factory=w3.eth.contract(address=factory_address,abi=FACTORY_ABI)
 oracle_address=Web3.to_checksum_address(factory.functions.simpleUniswapOracle().call(block_identifier=block))
 if not w3.eth.get_code(oracle_address,block_identifier=block): raise RuntimeError("Impermax TWAP oracle has no Polygon bytecode")
 pool_count=int(factory.functions.allLendingPoolsLength().call(block_identifier=block))
 if pool_count>MAX_POOLS: raise RuntimeError(f"Impermax pool registry {pool_count} exceeds configured bound {MAX_POOLS}")
 pools=[]
 for i in range(pool_count):
  pair=Web3.to_checksum_address(factory.functions.allLendingPools(i).call(block_identifier=block))
  if not w3.eth.get_code(pair,block_identifier=block): continue
  entry=factory.functions.getLendingPool(pair).call(block_identifier=block)
  initialized=bool(entry[0]); collateral_address=Web3.to_checksum_address(entry[2])
  b0=Web3.to_checksum_address(entry[3]); b1=Web3.to_checksum_address(entry[4])
  if not initialized or not collateral_address or not b0 or not b1: continue
  if not w3.eth.get_code(collateral_address,block_identifier=block) or not w3.eth.get_code(b0,block_identifier=block) or not w3.eth.get_code(b1,block_identifier=block): continue
  collateral=w3.eth.contract(address=collateral_address,abi=COLLATERAL_ABI)
  pair_contract=w3.eth.contract(address=pair,abi=PAIR_ABI)
  borrow0=w3.eth.contract(address=b0,abi=BORROWABLE_ABI)
  borrow1=w3.eth.contract(address=b1,abi=BORROWABLE_ABI)
  try:
   if Web3.to_checksum_address(collateral.functions.underlying().call(block_identifier=block))!=pair: continue
   if Web3.to_checksum_address(collateral.functions.borrowable0().call(block_identifier=block))!=b0: continue
   if Web3.to_checksum_address(collateral.functions.borrowable1().call(block_identifier=block))!=b1: continue
   if Web3.to_checksum_address(borrow0.functions.collateral().call(block_identifier=block))!=collateral_address: continue
   if Web3.to_checksum_address(borrow1.functions.collateral().call(block_identifier=block))!=collateral_address: continue
   if Web3.to_checksum_address(collateral.functions.simpleUniswapOracle().call(block_identifier=block))!=oracle_address: continue
   token0=Web3.to_checksum_address(pair_contract.functions.token0().call(block_identifier=block))
   token1=Web3.to_checksum_address(pair_contract.functions.token1().call(block_identifier=block))
   d0,s0=_token_meta(w3,token0,block); d1,s1=_token_meta(w3,token1,block)
   lp_decimals=int(pair_contract.functions.decimals().call(block_identifier=block))
   b0_under=Web3.to_checksum_address(borrow0.functions.underlying().call(block_identifier=block))
   b1_under=Web3.to_checksum_address(borrow1.functions.underlying().call(block_identifier=block))
   bd0,bs0=_token_meta(w3,b0_under,block); bd1,bs1=_token_meta(w3,b1_under,block)
   if b0_under!=token0 or b1_under!=token1: continue
   pools.append({"pair":pair,"collateral":collateral_address,"borrowable0":b0,"borrowable1":b1,
    "token0":token0,"token1":token1,"decimals0":d0,"decimals1":d1,"symbol0":s0,"symbol1":s1,
    "lp_decimals":lp_decimals,"borrow_decimals0":bd0,"borrow_decimals1":bd1,
    "borrow_symbol0":bs0,"borrow_symbol1":bs1,"borrowable0_contract":borrow0,
    "borrowable1_contract":borrow1,"collateral_contract":collateral,"pair_contract":pair_contract})
  except Exception:
   continue
 if not pools: raise RuntimeError("Impermax Factory has no initialized, internally consistent lending pools")
 cursor=_cursor(store)
 start=max(START_BLOCK,block-RECENT_WINDOW) if cursor is None else cursor+1
 end=min(block,start+max(CHUNK,int(os.getenv("IMPERMAX_MAX_BLOCKS_PER_SCAN","5000")))-1)
 borrowables=[]
 for pool in pools:
  for key in ("borrowable0","borrowable1"):
   contract=pool[key+"_contract"]
   try:
    if int(contract.functions.totalBorrows().call(block_identifier=block))>0:
     borrowables.append((pool[key],pool["pair"]))
   except Exception:
    continue
 print(f"[impermax] registry pools={len(pools)} active_borrowables={len(borrowables)} scan_window={start}-{end}",flush=True)
 w3,borrower_pairs,rpc_source,scanned_to,provider_block=_connect(start,end,borrowables)
 block=min(block,provider_block)
 if scanned_to>=start: _set_cursor(store,scanned_to)
 for pool in pools:
  pool["borrowable0_contract"]=w3.eth.contract(address=pool["borrowable0"],abi=BORROWABLE_ABI)
  pool["borrowable1_contract"]=w3.eth.contract(address=pool["borrowable1"],abi=BORROWABLE_ABI)
  pool["collateral_contract"]=w3.eth.contract(address=pool["collateral"],abi=COLLATERAL_ABI)
  pool["pair_contract"]=w3.eth.contract(address=pool["pair"],abi=PAIR_ABI)
  pool["collateral_contract"]
 token_addresses=[x for p in pools for x in (p["token0"],p["token1"])]
 prices=_price_batch(token_addresses)
 pol_payload=http_json("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=12)
 pol_usd=Decimal(str(((pol_payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}).get("price") or "0"))
 if pol_usd<=0: raise RuntimeError("Live POL/USD unavailable; refusing to publish gas valuation")
 gas_market=polygon_gas_market(w3,pol_usd,block="pending")
 pool_by_pair={p["pair"].lower():p for p in pools}
 with store.connect() as conn:
  for borrower,pair in borrower_pairs:
   conn.execute("""INSERT INTO impermax_borrowers(borrower_address,pool_pair,first_seen_block,last_seen_block)
    VALUES(%s,%s,%s,%s) ON CONFLICT(borrower_address,pool_pair) DO UPDATE SET
    last_seen_block=GREATEST(impermax_borrowers.last_seen_block,EXCLUDED.last_seen_block)""",
    (borrower,pair,start,scanned_to))
 with store.connect() as conn,conn.cursor() as cur:
  cur.execute("SELECT borrower_address,pool_pair FROM impermax_borrowers ORDER BY last_checked_at NULLS FIRST,last_seen_block DESC LIMIT %s",(MAX_BORROWERS,))
  due=[(Web3.to_checksum_address(x[0]),Web3.to_checksum_address(x[1])) for x in cur.fetchall()]
 checked=0; candidates=0; unhealthy=0
 for borrower,pair in due:
  pool=pool_by_pair.get(pair.lower())
  if not pool: continue
  collateral=pool["collateral_contract"]
  liquidity,shortfall=collateral.functions.accountLiquidity(borrower).call(block_identifier=block)
  if int(shortfall)<=0:
   with store.connect() as conn:
    conn.execute("UPDATE impermax_liquidation_candidates SET status='not_currently_unhealthy',observed_at=now(),verified_block=%s WHERE borrower_address=%s AND pool_pair=%s",(block,borrower,pair))
    conn.execute("UPDATE impermax_borrowers SET last_checked_at=now() WHERE borrower_address=%s AND pool_pair=%s",(borrower,pair))
   continue
  checked+=1; unhealthy+=1
  collateral_shares=int(collateral.functions.balanceOf(borrower).call(block_identifier=block))
  exchange_rate=int(collateral.functions.exchangeRate().call(block_identifier=block))
  lp_raw=collateral_shares*exchange_rate//SCALE
  pair_contract=pool["pair_contract"]
  reserve0,reserve1,_=pair_contract.functions.getReserves().call(block_identifier=block)
  total_supply=int(pair_contract.functions.totalSupply().call(block_identifier=block))
  p0=_price_usd(prices,pool["token0"]); p1=_price_usd(prices,pool["token1"])
  twap0,twap1=collateral.functions.getPrices().call(block_identifier=block)
  lp_price_twap0=None; lp_price_twap1=None; lp_price_spot=None
  if p0 and p1 and total_supply>0 and reserve0>0 and reserve1>0:
   lp_price_twap0=_lp_price_from_twap(p0,pool["decimals0"],pool["lp_decimals"],int(twap0))
   lp_price_twap1=_lp_price_from_twap(p1,pool["decimals1"],pool["lp_decimals"],int(twap1))
   lp_supply_units=Decimal(total_supply)/(Decimal(10)**pool["lp_decimals"])
   spot_value=(Decimal(reserve0)/(Decimal(10)**pool["decimals0"]))*p0+(Decimal(reserve1)/(Decimal(10)**pool["decimals1"]))*p1
   lp_price_spot=spot_value/lp_supply_units if lp_supply_units>0 else None
  twap_candidates=[x for x in (lp_price_twap0,lp_price_twap1) if x and x>0]
  lp_price_twap=min(twap_candidates) if len(twap_candidates)==2 else None
  lp_price=None
  deviation=None
  if lp_price_twap and lp_price_spot and lp_price_spot>0:
   deviation=abs(lp_price_twap-lp_price_spot)/max(lp_price_twap,lp_price_spot)
   if deviation<=Decimal(str(os.getenv("IMPERMAX_MAX_LP_PRICE_DEVIATION","0.25"))):
    lp_price=min(lp_price_twap,lp_price_spot)
  lp_value=(Decimal(lp_raw)/(Decimal(10)**pool["lp_decimals"]))*lp_price if lp_price else None
  oracle_address=Web3.to_checksum_address(collateral.functions.simpleUniswapOracle().call(block_identifier=block))
  check=collateral_snapshot(token_address=pool["pair"],balance_raw=lp_raw,
   decimals=pool["lp_decimals"],price_usd=lp_price or Decimal(0),enabled=True,
   token_code_present=bool(w3.eth.get_code(pool["pair"],block_identifier=block)),
   block_number=block,source="impermax_uniswap_twap_and_reserve_lp_price",
   oracle_address=oracle_address,oracle_price_raw=max(int(twap0),int(twap1)),
   oracle_code_present=bool(w3.eth.get_code(oracle_address,block_identifier=block)),
   require_usd_price=True)
  safety_margin=int(collateral.functions.safetyMarginSqrt().call(block_identifier=block))
  liquidation_incentive=int(collateral.functions.liquidationIncentive().call(block_identifier=block))
  liquidation_fee=int(collateral.functions.liquidationFee().call(block_identifier=block))
  debts=[]
  for index in (0,1):
   borrowable=pool[f"borrowable{index}_contract"]
   debt_raw=int(borrowable.functions.borrowBalance(borrower).call(block_identifier=block))
   if debt_raw<=0: continue
   debt_token=pool[f"token{index}"]
   debt_decimals=pool[f"decimals{index}"]
   debt_price=p0 if index==0 else p1
   debt_value=(Decimal(debt_raw)/(Decimal(10)**debt_decimals))*debt_price if debt_price else None
   debts.append((index,borrowable.address,debt_token,debt_raw,debt_value))
  for index,debt_market,debt_token,debt_raw,debt_value in debts:
   candidates+=1
   verified=check.get("status")=="verified_collateral" and lp_value is not None and debt_value is not None
   evidence={"run_id":run_id,"rpc_source":rpc_source,"provider_block":provider_block,"rpc_probe":rpc_probe,
    "router":ROUTER,"factory":factory_address,"pool_pair":pair,"collateral":pool["collateral"],
    "borrowable0":pool["borrowable0"],"borrowable1":pool["borrowable1"],"simple_uniswap_oracle":oracle_address,
    "token0":pool["token0"],"token1":pool["token1"],"token0_symbol":pool["symbol0"],"token1_symbol":pool["symbol1"],
    "token0_price_usd":str(p0) if p0 else None,"token1_price_usd":str(p1) if p1 else None,
    "twap_price0_lp_per_token_raw":str(twap0),"twap_price1_lp_per_token_raw":str(twap1),
    "lp_price_twap_usd":str(lp_price_twap) if lp_price_twap else None,
    "lp_price_spot_usd":str(lp_price_spot) if lp_price_spot else None,
    "lp_price_deviation":str(deviation) if deviation is not None else None,
    "lp_price_usd_conservative":str(lp_price) if lp_price else None,
    "lp_collateral_raw":str(lp_raw),"lp_collateral_units":str(Decimal(lp_raw)/(Decimal(10)**pool["lp_decimals"])),
    "lp_collateral_value_usd":str(lp_value) if lp_value is not None else None,
    "shortfall_lp_raw":str(shortfall),"shortfall_usd":str((Decimal(shortfall)/(Decimal(10)**pool["lp_decimals"]))*lp_price) if lp_price else None,
    "safety_margin_sqrt":str(safety_margin),"liquidation_incentive":str(liquidation_incentive),
    "liquidation_fee":str(liquidation_fee),"liquidation_penalty":str(collateral.functions.liquidationPenalty().call(block_identifier=block)),
    "collateral_check":check,"gas_market":gas_market,"route_status":"not_quoted"}
   status="unhealthy_discovery" if verified else "unhealthy_unpriced"
   with store.connect() as conn:
    conn.execute("""INSERT INTO impermax_liquidation_candidates
     (chain_id,borrower_address,pool_pair,debt_market,collateral_market,debt_asset,collateral_asset,
      debt_balance_raw,collateral_balance_raw,debt_value_usd,collateral_value_usd,shortfall_usd,
      verified_block,status,evidence)
     VALUES(137,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
     ON CONFLICT(borrower_address,pool_pair,debt_market) DO UPDATE SET observed_at=now(),
      debt_balance_raw=EXCLUDED.debt_balance_raw,collateral_balance_raw=EXCLUDED.collateral_balance_raw,
      debt_value_usd=EXCLUDED.debt_value_usd,collateral_value_usd=EXCLUDED.collateral_value_usd,
      shortfall_usd=EXCLUDED.shortfall_usd,verified_block=EXCLUDED.verified_block,
      status=EXCLUDED.status,evidence=EXCLUDED.evidence""",
     (borrower,pair,debt_market,pool["collateral"],debt_token,pair,debt_raw,lp_raw,
      debt_value,lp_value,((Decimal(shortfall)/(Decimal(10)**pool["lp_decimals"]))*lp_price if lp_price else None),
      block,status,json.dumps(evidence,default=str)))
  with store.connect() as conn:
   conn.execute("UPDATE impermax_borrowers SET last_checked_at=now() WHERE borrower_address=%s AND pool_pair=%s",(borrower,pair))
 return {"ok":True,"protocol":"Impermax V2","pools_discovered":len(pools),
  "borrowable_markets_scanned":len(borrowables),"borrowers_discovered":len(borrower_pairs),
  "borrowers_checked":checked,"unhealthy_borrowers":unhealthy,"unhealthy_positions_written":candidates,
  "block":block,"scan_from":start,"scan_to":scanned_to,"rpc_source":rpc_source,
  "gas_market":gas_market,"collateral_usd_requires_twap_spot_agreement":True,"broadcast":False,
  "note":"LP collateral shortfall is evaluated by Impermax accountLiquidity; route quote and exact transaction simulation are separate gates."}
