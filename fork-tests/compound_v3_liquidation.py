"""Read-only Polygon Compound III (Comet) borrower and liquidation discovery.

Comet liquidations are not Aave-style repay-and-seize calls: a liquidator
absorbs an underwater account and then purchases collateral from the Comet.
This adapter only discovers and records liquidatable accounts. It never
calls absorb(), buyCollateral(), signs, or broadcasts.
"""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal
from typing import Any

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from polygon_rpc import polygon_rpc_urls
from collectors import http_json
from position_economics import collateral_snapshot, polygon_gas_market

CHAIN_ID = 137
MARKETS = {
    "usdc": Web3.to_checksum_address("0xF25212E676D1F7F89Cd72fFEe66158f541246445"),
    "usdt": Web3.to_checksum_address("0xaeB318360f27748Acb200CE616E389A6C9409a07"),
}
COMET_ABI = [
    {"type":"function","name":"numAssets","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
    {"type":"function","name":"baseToken","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
    {"type":"function","name":"priceScale","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
    {"type":"function","name":"baseScale","stateMutability":"view","inputs":[],"outputs":[{"type":"uint64"}]},
    {"type":"function","name":"baseTokenPriceFeed","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
    {"type":"function","name":"getPrice","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
    {"type":"function","name":"getAssetInfo","stateMutability":"view","inputs":[{"type":"uint8"}],
     "outputs":[{"type":"tuple","components":[
       {"name":"offset","type":"uint8"},{"name":"asset","type":"address"},
       {"name":"priceFeed","type":"address"},{"name":"scale","type":"uint64"},
       {"name":"borrowCollateralFactor","type":"uint64"},{"name":"liquidateCollateralFactor","type":"uint64"},
       {"name":"liquidationFactor","type":"uint64"},{"name":"supplyCap","type":"uint128"}]}]},
    {"type":"function","name":"userCollateral","stateMutability":"view","inputs":[{"type":"address"},{"type":"address"}],
     "outputs":[{"type":"tuple","components":[{"name":"balance","type":"uint128"},{"name":"_reserved","type":"uint128"}]}]},
    {"type":"function","name":"borrowBalanceOf","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint256"}]},
    {"type":"function","name":"isLiquidatable","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"}]},
]
SUPPLY_TOPIC = Web3.to_hex(Web3.keccak(text="Supply(address,address,uint256)"))
WITHDRAW_TOPIC = Web3.to_hex(Web3.keccak(text="Withdraw(address,address,uint256)"))
DDL = """
CREATE TABLE IF NOT EXISTS compound_v3_scan_state (
 market_key text PRIMARY KEY, cursor_block bigint NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS compound_v3_borrowers (
 market_key text NOT NULL, borrower_address text NOT NULL,
 first_seen_block bigint NOT NULL, last_seen_block bigint NOT NULL,
 last_checked_at timestamptz,
 PRIMARY KEY(market_key,borrower_address)
);
CREATE INDEX IF NOT EXISTS compound_v3_borrowers_due_idx
 ON compound_v3_borrowers(market_key,last_checked_at);
CREATE TABLE IF NOT EXISTS compound_v3_liquidation_candidates (
 candidate_id bigserial PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
 market_key text NOT NULL, comet_address text NOT NULL, borrower_address text NOT NULL,
 base_asset text NOT NULL, collateral_asset text NOT NULL,
 debt_balance numeric(78,0) NOT NULL, collateral_balance numeric(78,0) NOT NULL,
 debt_usd numeric, collateral_usd numeric, verified_block bigint NOT NULL,
 status text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(market_key,borrower_address,collateral_asset)
);
CREATE INDEX IF NOT EXISTS compound_v3_candidate_status_idx
 ON compound_v3_liquidation_candidates(status,observed_at DESC);
"""

def _topic_address(topic) -> str:
    raw = topic.hex() if hasattr(topic, "hex") else str(topic)
    return Web3.to_checksum_address("0x" + raw[-40:])

def _scan_market_logs(comet, start: int, end: int, chunk: int):
    errors=[]
    for url in polygon_rpc_urls(include_archive=True):
        try:
            w3=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":20}))
            w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
            if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID:
                errors.append("endpoint unavailable or wrong chain")
                continue
            provider_block=int(w3.eth.block_number)
            scan_end=min(end,provider_block)
            if scan_end<start:
                return w3,set(),url,start-1,provider_block
            borrowers=set()
            for lo in range(start,scan_end+1,chunk):
                hi=min(scan_end,lo+chunk-1)
                for topic in (SUPPLY_TOPIC,WITHDRAW_TOPIC):
                    logs=w3.eth.get_logs({"address":comet,"fromBlock":lo,"toBlock":hi,"topics":[topic]})
                    for log in logs:
                        topics=log.get("topics") or []
                        if len(topics)>=3:
                            borrowers.add(_topic_address(topics[1]))
                            borrowers.add(_topic_address(topics[2]))
                time.sleep(max(0.05, float(os.getenv("POLYGON_RPC_LOG_DELAY_SECONDS", "1.0"))))
            return w3,borrowers,url,scan_end,provider_block
        except Exception as exc:
            errors.append(type(exc).__name__+": "+str(exc)[:160])
    raise RuntimeError("Compound V3 Polygon event indexing failed: "+" | ".join(errors[-6:]))

def scan_compound_v3_liquidations(store, run_id: str) -> dict[str, Any]:
    if os.getenv("ACTIVE_CHAIN","polygon").lower()!="polygon":
        return {"ok":True,"skipped":True,"reason":"Polygon-only Compound V3 adapter","broadcast":False}
    with store.connect() as conn:
        conn.execute(DDL)
    summaries=[]
    pol_usd=None
    try:
        price_payload=http_json("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=10)
        pol_usd=Decimal(str(((price_payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}).get("price") or "0"))
    except Exception:
        pol_usd=None
    for market_key,comet_address in MARKETS.items():
        probe=None
        for url in polygon_rpc_urls(include_archive=True):
            try:
                candidate=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":20}))
                candidate.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
                if candidate.is_connected() and int(candidate.eth.chain_id)==CHAIN_ID and candidate.eth.get_code(comet_address):
                    probe=candidate
                    break
            except Exception:
                continue
        if probe is None:
            summaries.append({"market":market_key,"ok":False,"reason":"Comet bytecode/RPC unavailable"})
            continue
        block=int(probe.eth.block_number)
        comet=probe.eth.contract(address=comet_address,abi=COMET_ABI)
        gas_market=polygon_gas_market(probe,pol_usd) if pol_usd and pol_usd>0 else None
        with store.connect() as conn,conn.cursor() as cur:
            cur.execute("SELECT cursor_block FROM compound_v3_scan_state WHERE market_key=%s",(market_key,))
            row=cur.fetchone()
            cursor=int(row[0]) if row else None
        window=max(1000,min(20000,int(os.getenv("COMPOUND_V3_RECENT_WINDOW_BLOCKS","9000"))))
        start=cursor+1 if cursor is not None else max(0,block-window+1)
        max_blocks=max(1000,min(50000,int(os.getenv("COMPOUND_V3_LOG_SCAN_MAX_BLOCKS","15000"))))
        end=min(block,start+max_blocks-1)
        chunk=max(100,min(5000,int(os.getenv("COMPOUND_V3_LOG_SCAN_CHUNK","1000"))))
        w3,found,rpc_source,end,provider_block=_scan_market_logs(comet_address,start,end,chunk)
        with store.connect() as conn:
            for borrower in found:
                conn.execute("""INSERT INTO compound_v3_borrowers
                  (market_key,borrower_address,first_seen_block,last_seen_block)
                  VALUES(%s,%s,%s,%s) ON CONFLICT(market_key,borrower_address)
                  DO UPDATE SET last_seen_block=GREATEST(compound_v3_borrowers.last_seen_block,EXCLUDED.last_seen_block)""",
                  (market_key,borrower,start,end))
            conn.execute("""INSERT INTO compound_v3_scan_state(market_key,cursor_block,updated_at)
              VALUES(%s,%s,now()) ON CONFLICT(market_key) DO UPDATE
              SET cursor_block=EXCLUDED.cursor_block,updated_at=now()""",(market_key,end))
        batch=max(1,min(1000,int(os.getenv("COMPOUND_V3_MAX_ACCOUNTS_PER_SCAN","500"))))
        with store.connect() as conn,conn.cursor() as cur:
            cur.execute("""SELECT borrower_address FROM compound_v3_borrowers
              WHERE market_key=%s ORDER BY last_checked_at NULLS FIRST,last_seen_block DESC LIMIT %s""",
              (market_key,batch))
            due=[Web3.to_checksum_address(x[0]) for x in cur.fetchall()]
        base=Web3.to_checksum_address(comet.functions.baseToken().call(block_identifier=block))
        base_scale=int(comet.functions.baseScale().call(block_identifier=block))
        price_scale=int(comet.functions.priceScale().call(block_identifier=block))
        base_feed=Web3.to_checksum_address(comet.functions.baseTokenPriceFeed().call(block_identifier=block))
        base_price=int(comet.functions.getPrice(base_feed).call(block_identifier=block))
        asset_info=[]
        for i in range(int(comet.functions.numAssets().call(block_identifier=block))):
            info=comet.functions.getAssetInfo(i).call(block_identifier=block)
            asset_info.append({
              "asset":Web3.to_checksum_address(info[1]),"price_feed":Web3.to_checksum_address(info[2]),
              "scale":int(info[3]),"borrow_cf":int(info[4]),"liquidate_cf":int(info[5]),
              "liquidation_factor":int(info[6]),"supply_cap":int(info[7])})
        checked=[]; candidates=0; liquidatable=0
        for borrower in due:
            try:
                debt=int(comet.functions.borrowBalanceOf(borrower).call(block_identifier=block))
                eligible=bool(comet.functions.isLiquidatable(borrower).call(block_identifier=block))
                checked.append(borrower)
                if not eligible or debt<=0:
                    with store.connect() as conn:
                        conn.execute("""UPDATE compound_v3_liquidation_candidates SET status='not_currently_liquidatable',
                          observed_at=now(),verified_block=%s WHERE market_key=%s AND borrower_address=%s""",
                          (block,market_key,borrower))
                    continue
                liquidatable+=1
                debt_usd=(Decimal(debt)*Decimal(base_price))/(Decimal(base_scale)*Decimal(price_scale))
                for info in asset_info:
                    bal=int(comet.functions.userCollateral(borrower,info["asset"]).call(block_identifier=block)[0])
                    if bal<=0:
                        continue
                    price=int(comet.functions.getPrice(info["price_feed"]).call(block_identifier=block))
                    collateral_usd=(Decimal(bal)*Decimal(price))/(Decimal(info["scale"])*Decimal(price_scale))
                    collateral_check=collateral_snapshot(
                      token_address=info["asset"],balance_raw=bal,decimals=len(str(info["scale"]))-1,
                      price_usd=Decimal(price)/Decimal(price_scale),enabled=info["liquidate_cf"]>0,
                      token_code_present=bool(w3.eth.get_code(info["asset"],block_identifier=block)),
                      block_number=block,source="Comet userCollateral + getAssetInfo + Comet price feed",
                    )
                    if not collateral_check["verified"]:
                        continue
                    evidence={"borrower":borrower,"market":market_key,"base_asset":base,
                      "debt_usd":str(debt_usd),"collateral_usd":str(collateral_usd),
                      "asset_info":info,"collateral_check":collateral_check,
                      "gas_market":gas_market,"gas_simulation_complete":False,
                      "liquidation_method":"absorb_then_buy_collateral",
                      "execution_status":"disabled_discovery_only","block":block}
                    with store.connect() as conn:
                        conn.execute("""INSERT INTO compound_v3_liquidation_candidates
                          (market_key,comet_address,borrower_address,base_asset,collateral_asset,
                           debt_balance,collateral_balance,debt_usd,collateral_usd,verified_block,status,evidence)
                          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'liquidatable_unquoted',%s::jsonb)
                          ON CONFLICT(market_key,borrower_address,collateral_asset) DO UPDATE SET
                           observed_at=now(),debt_balance=EXCLUDED.debt_balance,
                           collateral_balance=EXCLUDED.collateral_balance,debt_usd=EXCLUDED.debt_usd,
                           collateral_usd=EXCLUDED.collateral_usd,verified_block=EXCLUDED.verified_block,
                           status=EXCLUDED.status,evidence=EXCLUDED.evidence""",
                          (market_key,comet_address,borrower,base,info["asset"],str(debt),str(bal),
                           str(debt_usd),str(collateral_usd),block,json.dumps(evidence,default=str)))
                    candidates+=1
            except Exception:
                continue
        if checked:
            with store.connect() as conn:
                conn.execute("""UPDATE compound_v3_borrowers SET last_checked_at=now()
                  WHERE market_key=%s AND borrower_address=ANY(%s)""",(market_key,checked))
        summaries.append({"market":market_key,"ok":True,"block":block,
          "log_scan":{"from_block":start,"to_block":end,"blocks_scanned":max(0,end-start+1),
                      "indexed_borrowers":len(found),"cursor_next":end+1},
          "accounts_checked":len(checked),"indexed_borrower_total":len(due),
          "liquidatable_accounts":liquidatable,"candidate_collateral_pairs":candidates,
          "rpc_source":rpc_source,"base_asset":base,"base_price_1e8":base_price,
          "coverage":"recent_window_then_incremental" if cursor is None else "incremental",
          "gas_market":gas_market,
          "execution_enabled":False,"broadcast":False,
          "note":"Comet candidates require absorb simulation, buyCollateral sizing, exact swap quote and full transaction-level gas/profit validation."})
    return {"ok":all(x.get("ok") for x in summaries),"chain_id":137,"markets":summaries,
            "execution_enabled":False,"broadcast":False}
