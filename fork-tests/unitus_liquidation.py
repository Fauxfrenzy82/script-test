"""Read-only Polygon Unitus (Compound V2 fork) liquidation discovery.

Uses the published Unitus Polygon Comptroller and its live market registry.
Borrow logs only discover accounts; all liquidity, balances, prices and collateral
values are re-read from chain at one pinned block. No signing or broadcasts.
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

CHAIN_ID = 137
MARKET_ADDRESSES = tuple(Web3.to_checksum_address(x) for x in ["0x5268b3c4afb0860D365a093C184985FCFcb65234","0xb3ab7148cCCAf66686AD6C1bE24D83e58E6a504e","0xc171EBE1A2873F042F1dDdd9327D00527CA29882","0xec85F77104Ffa35a5411750d70eDFf8f1496d95b","0x0c92617dF0753Af1CaB2d9Cc6A56173970d81740","0x94a14Ba6E59f4BE36a77041Ef5590Fe24445876A","0x15962427A9795005c640A6BF7f99c2BA1531aD6d","0x38D0c498698A35fc52a6EB943E47e4A5471Cd6f9","0x7D86eE431fbAf60E86b5D3133233E478aF691B68","0xcB5D9b6A9BA8eA6FA82660fAA9cC130586F939B2","0x6A3fE5342a4Bd09efcd44AC5B9387475A0678c74"])
START_BLOCK = int(os.getenv("UNITUS_POLYGON_START_BLOCK", "0"))
MAX_MARKETS = max(1, min(100, int(os.getenv("UNITUS_MAX_MARKETS", "100"))))
MAX_BORROWERS = max(1, min(5000, int(os.getenv("UNITUS_MAX_BORROWERS_PER_SCAN", "1500"))))
RECENT_WINDOW = max(1000, min(500000, int(os.getenv("UNITUS_RECENT_WINDOW_BLOCKS", "50000"))))
CHUNK = max(100, min(5000, int(os.getenv("UNITUS_LOG_CHUNK_BLOCKS", "1000"))))

COMPTROLLER_ABI = [
 {"type":"function","name":"getAllMarkets","stateMutability":"view","inputs":[],"outputs":[{"type":"address[]"}]},
 {"type":"function","name":"getAccountLiquidity","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"}]},
 {"type":"function","name":"markets","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"},{"type":"uint256"},{"type":"bool"}]},
 {"type":"function","name":"checkMembership","stateMutability":"view","inputs":[{"type":"address"},{"type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"oracle","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"closeFactorMantissa","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"liquidationIncentiveMantissa","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
]
CTOKEN_ABI = [
 {"type":"function","name":"underlying","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"comptroller","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"borrowBalanceStored","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"exchangeRateStored","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"getCash","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"event","name":"Borrow","anonymous":False,"inputs":[
  {"indexed":True,"name":"borrower","type":"address"},
  {"indexed":False,"name":"borrowAmount","type":"uint256"},
  {"indexed":False,"name":"accountBorrows","type":"uint256"},
  {"indexed":False,"name":"totalBorrows","type":"uint256"}]},
]
TOKEN_ABI = [
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"symbol","stateMutability":"view","inputs":[],"outputs":[{"type":"string"}]},
]
ORACLE_ABI = [
 {"type":"function","name":"getUnderlyingPrice","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]}
]
BORROW_TOPIC = Web3.to_hex(Web3.keccak(text="Borrow(address,uint256,uint256,uint256)"))

DDL = """
CREATE TABLE IF NOT EXISTS unitus_scan_state (
  cursor_key text PRIMARY KEY, cursor_block bigint NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS unitus_borrowers (
  borrower_address text PRIMARY KEY, first_seen_block bigint NOT NULL,
  last_seen_block bigint NOT NULL, last_checked_at timestamptz
);
CREATE INDEX IF NOT EXISTS unitus_borrowers_due_idx ON unitus_borrowers(last_checked_at);
CREATE TABLE IF NOT EXISTS unitus_liquidation_candidates (
  candidate_id bigserial PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
  chain_id integer NOT NULL, borrower_address text NOT NULL, debt_market text NOT NULL,
  collateral_market text NOT NULL, debt_asset text NOT NULL, collateral_asset text NOT NULL,
  debt_balance_raw numeric(78,0) NOT NULL, collateral_balance_raw numeric(78,0) NOT NULL,
  debt_value_usd numeric, collateral_value_usd numeric, shortfall_usd numeric,
  close_factor_mantissa numeric(78,0), liquidation_incentive_mantissa numeric(78,0),
  verified_block bigint NOT NULL, status text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
  UNIQUE(borrower_address,debt_market,collateral_market)
);
CREATE INDEX IF NOT EXISTS unitus_candidates_status_idx
 ON unitus_liquidation_candidates(status,observed_at DESC);
"""

def _cursor(store) -> int | None:
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT cursor_block FROM unitus_scan_state WHERE cursor_key='polygon_unitus_borrow'")
        row=cur.fetchone()
        return int(row[0]) if row else None

def _set_cursor(store, block: int) -> None:
    with store.connect() as conn:
        conn.execute("""INSERT INTO unitus_scan_state(cursor_key,cursor_block)
          VALUES('polygon_unitus_borrow',%s) ON CONFLICT(cursor_key) DO UPDATE
          SET cursor_block=EXCLUDED.cursor_block,updated_at=now()""",(block,))

def _connect(start: int, end: int, markets: list[str]):
    errors=[]
    for url in polygon_rpc_urls():
        try:
            w3=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":25}))
            w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
            if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID:
                continue
            borrowers=set()
            scan_end=min(end,int(w3.eth.block_number))
            for market in markets:
                for lo in range(start,scan_end+1,CHUNK):
                    hi=min(scan_end,lo+CHUNK-1)
                    logs=w3.eth.get_logs({"address":market,"fromBlock":lo,"toBlock":hi,"topics":[BORROW_TOPIC]})
                    if hi < scan_end:
                        time.sleep(max(0.0,float(os.getenv("UNITUS_LOG_DELAY_SECONDS","0.05"))))
                    for log in logs:
                        topics=log.get("topics") or []
                        if len(topics)>1:
                            raw=topics[1].hex() if hasattr(topics[1],"hex") else str(topics[1])
                            borrower=Web3.to_checksum_address("0x"+raw[-40:])
                            if int(borrower,16):
                                borrowers.add(borrower)
            return w3,borrowers,url,scan_end,int(w3.eth.block_number)
        except Exception as exc:
            errors.append(type(exc).__name__+": "+str(exc)[:140])
    raise RuntimeError("Unitus Polygon RPC/log discovery failed: "+" | ".join(errors[-5:]))

def _token_info(w3, address: str, block: int) -> tuple[int,str]:
    token=w3.eth.contract(address=Web3.to_checksum_address(address),abi=TOKEN_ABI)
    decimals=int(token.functions.decimals().call(block_identifier=block))
    try: symbol=str(token.functions.symbol().call(block_identifier=block))
    except Exception: symbol="UNKNOWN"
    if decimals<0 or decimals>36: raise ValueError("invalid token decimals")
    return decimals,symbol

def scan_unitus_liquidations(store, run_id: str) -> dict[str, Any]:
    if os.getenv("ACTIVE_CHAIN","polygon").lower()!="polygon":
        return {"ok":True,"skipped":True,"reason":"Unitus adapter is Polygon-only","broadcast":False}
    with store.connect() as conn:
        conn.execute(DDL)
    w3, rpc_probe = connect_polygon_web3(timeout=20,require_code=(MARKET_ADDRESSES[0],))
    block=int(w3.eth.block_number)
    if not w3.eth.get_code(MARKET_ADDRESSES[0],block_identifier=block):
        raise RuntimeError("Unitus reference market has no Polygon bytecode")
    reference_market=w3.eth.contract(address=MARKET_ADDRESSES[0],abi=CTOKEN_ABI)
    comptroller_address=Web3.to_checksum_address(reference_market.functions.comptroller().call(block_identifier=block))
    if not w3.eth.get_code(comptroller_address,block_identifier=block):
        raise RuntimeError("Unitus Comptroller derived from reference market has no Polygon bytecode")
    comptroller=w3.eth.contract(address=comptroller_address,abi=COMPTROLLER_ABI)
    market_addresses=[Web3.to_checksum_address(x) for x in comptroller.functions.getAllMarkets().call(block_identifier=block)]
    if not set(MARKET_ADDRESSES).issubset(set(market_addresses)):
        raise RuntimeError("Unitus Comptroller market registry does not contain all verified reference markets")
    if not market_addresses or len(market_addresses)>MAX_MARKETS:
        raise RuntimeError("Unitus live market count outside configured safety bounds")
    oracle_address=Web3.to_checksum_address(comptroller.functions.oracle().call(block_identifier=block))
    if not w3.eth.get_code(oracle_address,block_identifier=block):
        raise RuntimeError("Unitus price oracle has no bytecode")
    oracle=w3.eth.contract(address=oracle_address,abi=ORACLE_ABI)
    close_factor=int(comptroller.functions.closeFactorMantissa().call(block_identifier=block))
    liquidation_incentive=int(comptroller.functions.liquidationIncentiveMantissa().call(block_identifier=block))
    markets=[]
    for address in market_addresses:
        if not w3.eth.get_code(address,block_identifier=block): continue
        market=w3.eth.contract(address=address,abi=CTOKEN_ABI)
        try:
            if Web3.to_checksum_address(market.functions.comptroller().call(block_identifier=block)) != comptroller_address: continue
            listed=bool(comptroller.functions.markets(address).call(block_identifier=block)[0])
            underlying=Web3.to_checksum_address(market.functions.underlying().call(block_identifier=block))
            if not listed or not w3.eth.get_code(underlying,block_identifier=block): continue
            decimals,symbol=_token_info(w3,underlying,block)
            markets.append({"market":address,"underlying":underlying,"decimals":decimals,"symbol":symbol,"contract":market})
        except Exception:
            continue
    if not markets:
        raise RuntimeError("No verified Unitus markets returned from Comptroller")
    cursor=_cursor(store)
    start=max(START_BLOCK,block-RECENT_WINDOW) if cursor is None else cursor+1
    end=min(block,start+max(CHUNK, int(os.getenv("UNITUS_MAX_BLOCKS_PER_SCAN","25000")))-1)
    w3,borrowers,rpc_source,scanned_to,provider_block=_connect(start,end,[x["market"] for x in markets])
    block=min(block,provider_block)
    comptroller=w3.eth.contract(address=comptroller_address,abi=COMPTROLLER_ABI)
    oracle=w3.eth.contract(address=oracle_address,abi=ORACLE_ABI)
    for item in markets: item["contract"]=w3.eth.contract(address=item["market"],abi=CTOKEN_ABI)
    if scanned_to>=start: _set_cursor(store,scanned_to)
    with store.connect() as conn:
        for borrower in borrowers:
            conn.execute("""INSERT INTO unitus_borrowers(borrower_address,first_seen_block,last_seen_block)
              VALUES(%s,%s,%s) ON CONFLICT(borrower_address) DO UPDATE SET
              last_seen_block=GREATEST(unitus_borrowers.last_seen_block,EXCLUDED.last_seen_block)""",
              (borrower,start,scanned_to))
    price_payload=http_json("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=12)
    pol_usd=Decimal(str(((price_payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}).get("price") or "0"))
    if pol_usd<=0: raise RuntimeError("Live POL/USD unavailable; refusing to publish gas valuation")
    gas_market=polygon_gas_market(w3,pol_usd,block="pending")
    checked=0
    candidates=0
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT borrower_address FROM unitus_borrowers ORDER BY last_checked_at NULLS FIRST,last_seen_block DESC LIMIT %s",(MAX_BORROWERS,))
        due_borrowers=[Web3.to_checksum_address(row[0]) for row in cur.fetchall()]
    for borrower in due_borrowers:
        account=comptroller.functions.getAccountLiquidity(borrower).call(block_identifier=block)
        shortfall=int(account[2])
        if shortfall<=0:
            with store.connect() as conn:
                conn.execute("UPDATE unitus_liquidation_candidates SET status='not_currently_unhealthy',observed_at=now(),verified_block=%s WHERE borrower_address=%s",(block,borrower))
            continue
        checked+=1
        debts=[]
        collaterals=[]
        for item in markets:
            market=item["contract"]
            borrow=int(market.functions.borrowBalanceStored(borrower).call(block_identifier=block))
            ctoken_balance=int(market.functions.balanceOf(borrower).call(block_identifier=block))
            if borrow>0:
                price=int(oracle.functions.getUnderlyingPrice(item["market"]).call(block_identifier=block))
                if price>0:
                    debt_usd=Decimal(borrow)*Decimal(price)/Decimal(10**36)
                    debts.append({**item,"balance":borrow,"price":price,"usd":debt_usd})
            if ctoken_balance>0 and bool(comptroller.functions.checkMembership(borrower,item["market"]).call(block_identifier=block)):
                exchange_rate=int(market.functions.exchangeRateStored().call(block_identifier=block))
                underlying_raw=ctoken_balance*exchange_rate//10**18
                price=int(oracle.functions.getUnderlyingPrice(item["market"]).call(block_identifier=block))
                collateral_usd=Decimal(underlying_raw)*Decimal(price)/Decimal(10**36)
                collateral_check=collateral_snapshot(
                    token_address=item["underlying"],balance_raw=underlying_raw,
                    decimals=item["decimals"],price_usd=collateral_usd/(Decimal(underlying_raw)/(Decimal(10)**item["decimals"])) if underlying_raw else None,
                    enabled=True,token_code_present=bool(w3.eth.get_code(item["underlying"],block_identifier=block)),
                    block_number=block,source="unitus_comptroller_oracle",
                    oracle_address=oracle_address,oracle_price_raw=price,oracle_code_present=True,
                    require_usd_price=True)
                if collateral_check.get("status")=="verified_collateral":
                    collaterals.append({**item,"balance":underlying_raw,"price":price,"usd":collateral_usd,
                                        "collateral_check":collateral_check})
        if not debts or not collaterals: continue
        for debt in debts:
            for collateral in collaterals:
                if debt["market"].lower()==collateral["market"].lower(): continue
                candidates+=1
                evidence={"run_id":run_id,"rpc_source":rpc_source,"provider_block":provider_block,"rpc_probe":rpc_probe,
                    "shortfall_raw":str(shortfall),"shortfall_usd_estimate":str(Decimal(shortfall)/Decimal(10**18)),
                    "debt_symbol":debt["symbol"],"collateral_symbol":collateral["symbol"],
                    "debt_price_raw":str(debt["price"]),"collateral_price_raw":str(collateral["price"]),
                    "collateral_check":collateral["collateral_check"],"collateral_underlying_raw":str(collateral["balance"]),
                    "collateral_underlying_units":str(Decimal(collateral["balance"])/(Decimal(10)**collateral["decimals"])),
                    "collateral_value_usd":str(collateral["usd"]),"debt_value_usd":str(debt["usd"]),
                    "gas_market":gas_market,"liquidation_incentive_mantissa":str(liquidation_incentive),
                    "close_factor_mantissa":str(close_factor),"route_status":"not_quoted"}
                with store.connect() as conn:
                    conn.execute("""INSERT INTO unitus_liquidation_candidates
                      (chain_id,borrower_address,debt_market,collateral_market,debt_asset,collateral_asset,
                       debt_balance_raw,collateral_balance_raw,debt_value_usd,collateral_value_usd,shortfall_usd,
                       close_factor_mantissa,liquidation_incentive_mantissa,verified_block,status,evidence)
                      VALUES(137,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'unhealthy_discovery',%s::jsonb)
                      ON CONFLICT(borrower_address,debt_market,collateral_market) DO UPDATE SET
                       observed_at=now(),debt_balance_raw=EXCLUDED.debt_balance_raw,
                       collateral_balance_raw=EXCLUDED.collateral_balance_raw,
                       debt_value_usd=EXCLUDED.debt_value_usd,collateral_value_usd=EXCLUDED.collateral_value_usd,
                       shortfall_usd=EXCLUDED.shortfall_usd,verified_block=EXCLUDED.verified_block,
                       status=EXCLUDED.status,evidence=EXCLUDED.evidence""",
                      (borrower,debt["market"],collateral["market"],debt["underlying"],collateral["underlying"],
                       debt["balance"],collateral["balance"],debt["usd"],collateral["usd"],
                       Decimal(shortfall)/Decimal(10**18),close_factor,liquidation_incentive,block,json.dumps(evidence,default=str)))
        with store.connect() as conn:
            conn.execute("UPDATE unitus_borrowers SET last_checked_at=now() WHERE borrower_address=%s",(borrower,))
    return {"ok":True,"protocol":"Unitus","markets_discovered":len(markets),
        "borrowers_discovered":len(borrowers),"borrowers_checked":checked,
        "unhealthy_positions_written":candidates,"block":block,"scan_from":start,"scan_to":scanned_to,
        "coverage":"recent_window_then_incremental","rpc_source":rpc_source,
        "collateral_usd_verified":True,"gas_market":gas_market,"broadcast":False,
        "note":"Compound V2 liquidation candidates only; route quote and full transaction simulation are separate gates."}
