"""Polygon Aave V2 borrower indexer and liquidation opportunity research.

Indexes LendingPool Borrow events from the verified deployment block, then treats events only
as leads: every account health factor, reserve balance, collateral flag, oracle price,
pool liquidity and Uniswap quote is re-read at one pinned block. Read-only; never signs.
"""
from __future__ import annotations
from security_utils import redact_secrets

import json
import os
import time
from decimal import Decimal
from typing import Any

from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from polygon_rpc import connect_polygon_web3, polygon_rpc_urls
from collectors import http_json
from position_economics import collateral_snapshot, polygon_gas_market, gas_cost_usd

CHAIN_ID = 137
POOL = Web3.to_checksum_address("0x8dFf5E27EA6b7AC08EbFdf9eB090F32ee9a30fcf")
DATA_PROVIDER = Web3.to_checksum_address("0x7551b5D2763519d4e37e8B81929D336De671d46d")
ORACLE = Web3.to_checksum_address("0x0229F777B0fAb107F9591a41d5F02E4e98dB6f2d")
UNISWAP_QUOTER = Web3.to_checksum_address("0x61fFE014bA17989E743c5F6cB21bF9697530B21e")
POLYGON_START_BLOCK = 12_687_245  # Aave V2 Polygon LendingPool deployment block

POOL_ABI = [
 {"type":"function","name":"getReservesList","stateMutability":"view","inputs":[],"outputs":[{"type":"address[]"}]},
 {"type":"function","name":"getUserAccountData","stateMutability":"view","inputs":[{"name":"user","type":"address"}],
  "outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"}]},
 {"type":"function","name":"FLASHLOAN_PREMIUM_TOTAL","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]},
]
DATA_ABI = [
 {"type":"function","name":"getAllReservesTokens","stateMutability":"view","inputs":[],"outputs":[{"type":"tuple[]","components":[{"name":"symbol","type":"string"},{"name":"tokenAddress","type":"address"}]}]},
 {"type":"function","name":"getReserveData","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],
  "outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint40"}]},
 {"type":"function","name":"getReserveTokensAddresses","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],
  "outputs":[{"type":"address"},{"type":"address"},{"type":"address"}]},
 {"type":"function","name":"getUserReserveData","stateMutability":"view","inputs":[{"name":"asset","type":"address"},{"name":"user","type":"address"}],
  "outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint40"},{"type":"bool"}]},
 {"type":"function","name":"getReserveConfigurationData","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],
  "outputs":[{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint256"},{"type":"bool"},{"type":"bool"},{"type":"bool"},{"type":"bool"},{"type":"bool"}]},
]
ORACLE_ABI = [{"type":"function","name":"getAssetPrice","stateMutability":"view","inputs":[{"name":"asset","type":"address"}],"outputs":[{"type":"uint256"}]}]
ERC20_ABI = [
 {"type":"function","name":"balanceOf","stateMutability":"view","inputs":[{"name":"account","type":"address"}],"outputs":[{"type":"uint256"}]},
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
]
QUOTER_ABI = [{"type":"function","name":"quoteExactInputSingle","stateMutability":"nonpayable",
 "inputs":[{"name":"params","type":"tuple","components":[{"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"},{"name":"amountIn","type":"uint256"},{"name":"fee","type":"uint24"},{"name":"sqrtPriceLimitX96","type":"uint160"}]}],
 "outputs":[{"type":"uint256"},{"type":"uint160"},{"type":"uint32"},{"type":"uint256"}]}]
BORROW_TOPIC = Web3.to_hex(Web3.keccak(text="Borrow(address,address,address,uint256,uint256,uint256,uint16)"))

DDL = """
CREATE TABLE IF NOT EXISTS aave_v2_scan_state (
 cursor_key text PRIMARY KEY, cursor_block bigint NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS aave_v2_borrowers (
 borrower_address text PRIMARY KEY, first_seen_block bigint NOT NULL,
 last_seen_block bigint NOT NULL, last_checked_at timestamptz
);
CREATE INDEX IF NOT EXISTS aave_v2_borrowers_due_idx ON aave_v2_borrowers(last_checked_at);
CREATE TABLE IF NOT EXISTS aave_v2_liquidation_candidates (
 candidate_id bigserial PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
 chain_id integer NOT NULL, borrower_address text NOT NULL, debt_asset text NOT NULL,
 collateral_asset text NOT NULL, health_factor numeric(78,0) NOT NULL,
 debt_balance numeric(78,0) NOT NULL, collateral_balance numeric(78,0) NOT NULL,
 debt_to_cover numeric(78,0) NOT NULL, quoted_collateral_out numeric(78,0),
 estimated_gross_profit_usd numeric, estimated_gas_cost_usd numeric,
 estimated_net_profit_usd numeric, verified_block bigint NOT NULL,
 status text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(borrower_address,debt_asset,collateral_asset)
);
CREATE INDEX IF NOT EXISTS aave_v2_candidate_status_idx
 ON aave_v2_liquidation_candidates(status,observed_at DESC);
"""

def _get_cursor(store, cursor_key: str = "polygon_aave_v2_pool_borrow") -> int | None:
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT cursor_block FROM aave_v2_scan_state WHERE cursor_key=%s", (cursor_key,))
        row = cur.fetchone()
        return int(row[0]) if row else None

def _initial_scan_start(block: int, cursor: int | None, archive_configured: bool, recent_window: int):
    if cursor is not None:
        return cursor+1,"incremental"
    if archive_configured:
        return POLYGON_START_BLOCK,"full_archive"
    window=max(1000,min(10000,int(recent_window)))
    return max(POLYGON_START_BLOCK,block-window+1),"recent_window_then_live"

def _set_cursor(store, block: int, cursor_key: str = "polygon_aave_v2_pool_borrow") -> None:
    with store.connect() as conn:
        conn.execute("""INSERT INTO aave_v2_scan_state(cursor_key,cursor_block,updated_at)
          VALUES(%s,%s,now()) ON CONFLICT(cursor_key) DO UPDATE
          SET cursor_block=EXCLUDED.cursor_block,updated_at=now()""", (cursor_key, block))

def _delete_cursor(store, cursor_key: str) -> None:
    with store.connect() as conn:
        conn.execute("DELETE FROM aave_v2_scan_state WHERE cursor_key=%s", (cursor_key,))

def _borrowers_from_logs(logs: list[dict]) -> set[str]:
    found=set()
    for item in logs:
        topics=item.get("topics") or []
        if len(topics) < 3:
            continue
        raw=topics[2].hex() if hasattr(topics[2],"hex") else str(topics[2])
        address=Web3.to_checksum_address("0x"+raw[-40:])
        if int(address,16):
            found.add(address)
    return found

def _candidate_pairs(w3, data, oracle, pool, borrower, reserves, block, quoter, gas_price, pol_usd, gas_market):
    account = pool.functions.getUserAccountData(borrower).call(block_identifier=block)
    health_factor=int(account[5])
    if health_factor >= 10**18 or int(account[1]) <= 0:
        return []
    premium_bps=int(pool.functions.FLASHLOAN_PREMIUM_TOTAL().call(block_identifier=block))
    balances=[]
    for reserve in reserves:
        user_data=data.functions.getUserReserveData(reserve,borrower).call(block_identifier=block)
        current_a=int(user_data[0])
        stable_debt=int(user_data[1])
        variable_debt=int(user_data[2])
        collateral_enabled=bool(user_data[8])
        if current_a > 0 and collateral_enabled:
            balances.append({"asset":reserve,"balance":current_a,"kind":"collateral","enabled":collateral_enabled})
        if stable_debt+variable_debt > 0:
            balances.append({"asset":reserve,"balance":stable_debt+variable_debt,"kind":"debt"})
    collaterals=[x for x in balances if x["kind"]=="collateral"]
    debts=[x for x in balances if x["kind"]=="debt"]
    results=[]
    close_factor_bps=10_000 if health_factor < 95*10**16 else 5_000
    for debt in debts:
        debt_asset=Web3.to_checksum_address(debt["asset"])
        debt_contract=w3.eth.contract(address=debt_asset,abi=ERC20_ABI)
        debt_decimals=int(debt_contract.functions.decimals().call(block_identifier=block))
        debt_price=int(oracle.functions.getAssetPrice(debt_asset).call(block_identifier=block))
        reserve_state=data.functions.getReserveData(debt_asset).call(block_identifier=block)
        pool_liquidity=int(reserve_state[0])  # available underlying liquidity held by the reserve aToken
        if debt_price<=0 or pool_liquidity<=0:
            continue
        debt_to_cover=min(debt["balance"]*close_factor_bps//10_000,pool_liquidity)
        if debt_to_cover<=0:
            continue
        for collateral in collaterals:
            collateral_asset=Web3.to_checksum_address(collateral["asset"])
            if collateral_asset.lower()==debt_asset.lower():
                continue
            config=data.functions.getReserveConfigurationData(collateral_asset).call(block_identifier=block)
            collateral_decimals=int(config[0])
            liquidation_bonus_bps=int(config[3])
            collateral_price=int(oracle.functions.getAssetPrice(collateral_asset).call(block_identifier=block))
            if collateral_price<=0 or liquidation_bonus_bps<=10_000:
                continue
            collateral_check=collateral_snapshot(
                token_address=collateral_asset,balance_raw=collateral["balance"],
                decimals=collateral_decimals,price_usd=Decimal(collateral_price)/Decimal(10**8),
                enabled=bool(collateral.get("enabled",True)),
                token_code_present=bool(w3.eth.get_code(collateral_asset,block_identifier=block)),
                block_number=block,source="protocol reserve configuration + protocol oracle",
            )
            if not collateral_check["verified"]:
                continue
            collateral_estimate=(debt_to_cover*debt_price*(10**collateral_decimals)*liquidation_bonus_bps//
                (collateral_price*(10**debt_decimals)*10_000))
            collateral_estimate=min(collateral_estimate,collateral["balance"])
            if collateral_estimate<=0:
                continue
            quoted=None
            quote_gas=None
            best_fee=None
            for fee in (100,500,3000,10000):
                try:
                    q=quoter.functions.quoteExactInputSingle((collateral_asset,debt_asset,collateral_estimate,fee,0)).call(block_identifier=block)
                    if quoted is None or int(q[0])>quoted:
                        quoted=int(q[0]); quote_gas=int(q[3]); best_fee=fee
                except Exception:
                    continue
            if quoted is None:
                continue
            premium=debt_to_cover*premium_bps//10_000
            gross_debt=quoted-debt_to_cover-premium
            debt_usd=Decimal(debt_price)/Decimal(10**8)
            gross_usd=Decimal(gross_debt)/Decimal(10**debt_decimals)*debt_usd
            gas_units=int(quote_gas or 0)
            if gas_units<=0:
                continue
            gas_detail=gas_cost_usd(gas_units,gas_market)
            gas_usd=Decimal(gas_detail["gas_cost_usd"])
            net_usd=gross_usd-gas_usd
            results.append({
              "borrower":borrower,"debt_asset":debt_asset,"collateral_asset":collateral_asset,
              "health_factor":health_factor,"debt_balance":debt["balance"],"collateral_balance":collateral["balance"],
              "debt_to_cover":debt_to_cover,"collateral_estimate":collateral_estimate,"quoted_output":quoted,"uniswap_fee":best_fee,
              "flash_premium_bps":premium_bps,"liquidation_bonus_bps":liquidation_bonus_bps,
              "collateral_check":collateral_check,
              "gross_profit_usd":str(gross_usd),"gas_cost_usd":str(gas_usd),"net_profit_usd":str(net_usd),
              "gas_units_estimate":gas_units,"gas_market":gas_market,"gas_detail":gas_detail,
              "gas_estimate_scope":"Uniswap Quoter eth_call only; excludes liquidation, flashloan callback and final swap transaction overhead",
              "gas_lower_bound":True,"gas_simulation_complete":False,
              "status":"gas_unverified",
              "block":block,"quote_fees_tested":[100,500,3000,10000],
              "warning":"Aave liquidation close-factor, collateral cap, bonus rounding and exact router simulation must be revalidated in the executor eth_call."
            })
    return results

POLYGON_RPC_FALLBACKS = tuple(polygon_rpc_urls(include_archive=True))

def _scan_borrower_logs(start: int, end: int, chunk: int):
    use_archive = start < end - 9_000
    urls=polygon_rpc_urls(include_archive=use_archive)
    errors=[]
    for url in urls:
        try:
            candidate=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":20}))
            candidate.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
            if not candidate.is_connected() or int(candidate.eth.chain_id)!=CHAIN_ID:
                errors.append(url+": unavailable or wrong chain")
                continue
            provider_block=int(candidate.eth.block_number)
            scan_end=min(end,provider_block)
            if scan_end<start:
                return candidate,set(),url,start-1,provider_block
            borrowers=set()
            for lo in range(start,scan_end+1,chunk):
                hi=min(scan_end,lo+chunk-1)
                logs=candidate.eth.get_logs({"address":POOL,"fromBlock":lo,"toBlock":hi,"topics":[BORROW_TOPIC]})
                borrowers.update(_borrowers_from_logs(logs))
                if hi < scan_end:
                    if "blockmachine.io" in url:
                        time.sleep(30.0)  # 10 RU/query; two Aave lanes share the public 60 RU/min budget.
                    else:
                        time.sleep(max(1.0, float(os.getenv("AAVE_V2_RPC_LOG_DELAY_SECONDS", "1.0"))))
            return candidate,borrowers,url,scan_end,provider_block
        except Exception as exc:
            errors.append(url+": "+type(exc).__name__+": "+redact_secrets(exc)[:160])
    raise RuntimeError("Aave V2 Polygon Borrow-event scan failed across RPC failovers: "+" | ".join(errors[-8:]))

def scan_aave_v2_liquidations(store, run_id: str) -> dict[str, Any]:
    if os.getenv("ACTIVE_CHAIN","polygon").lower()!="polygon":
        return {"ok":True,"skipped":True,"reason":"Aave V2 Polygon adapter is Polygon-only"}
    with store.connect() as conn:
        conn.execute(DDL)
    w3,probe_url=connect_polygon_web3(timeout=20,require_code=(POOL,DATA_PROVIDER,ORACLE,UNISWAP_QUOTER))
    block=int(w3.eth.block_number)
    pool=w3.eth.contract(address=POOL,abi=POOL_ABI)
    data=w3.eth.contract(address=DATA_PROVIDER,abi=DATA_ABI)
    oracle=w3.eth.contract(address=ORACLE,abi=ORACLE_ABI)
    quoter=w3.eth.contract(address=UNISWAP_QUOTER,abi=QUOTER_ABI)
    for address in (POOL,DATA_PROVIDER,ORACLE,UNISWAP_QUOTER):
        if not w3.eth.get_code(address,block_identifier=block):
            raise RuntimeError("Aave V2/Uniswap dependency has no bytecode: "+address)
    archive_available = bool(os.getenv("AAVE_ARCHIVE_RPC_URL"))
    recent_window = int(os.getenv("AAVE_V2_RECENT_WINDOW_BLOCKS","9000"))
    cursor=_get_cursor(store)
    marker_cursor = _get_cursor(store, "polygon_aave_v2_pool_borrow_archive_backfill_started")
    if not archive_available and marker_cursor is not None:
        # An archive candidate may later prove to be key-gated. Fall back to a
        # fresh recent window and clear the marker so a real archive can retry.
        cursor = max(POLYGON_START_BLOCK, block - recent_window)
        _set_cursor(store, cursor, "polygon_aave_v2_pool_borrow")
        _delete_cursor(store, "polygon_aave_v2_pool_borrow_archive_backfill_started")
    elif archive_available and marker_cursor is None:
        # Rewind a previous recent-only checkpoint exactly once for full history.
        if cursor is not None and cursor > POLYGON_START_BLOCK + recent_window:
            _set_cursor(store, POLYGON_START_BLOCK - 1, "polygon_aave_v2_pool_borrow")
            cursor = POLYGON_START_BLOCK - 1
        _set_cursor(store, block, "polygon_aave_v2_pool_borrow_archive_backfill_started")
    start,coverage_mode=_initial_scan_start(block,cursor,archive_available,recent_window)
    max_blocks=max(1000,min(100000,int(os.getenv("AAVE_V2_LOG_SCAN_MAX_BLOCKS","25000"))))
    end=min(block,start+max_blocks-1)
    chunk=max(100,min(10000,int(os.getenv("AAVE_V2_LOG_SCAN_CHUNK","1000"))))
    w3,borrowers,rpc_source,end,block=_scan_borrower_logs(start,end,chunk)
    with store.connect() as conn:
        for borrower in borrowers:
            conn.execute("INSERT INTO aave_v2_borrowers(borrower_address,first_seen_block,last_seen_block) VALUES(%s,%s,%s) ON CONFLICT(borrower_address) DO UPDATE SET last_seen_block=GREATEST(aave_v2_borrowers.last_seen_block,EXCLUDED.last_seen_block)",(borrower,start,end))
    _set_cursor(store,end)
    reserve_rows=data.functions.getAllReservesTokens().call(block_identifier=block)
    reserves=[Web3.to_checksum_address(row[1]) for row in reserve_rows]
    price_payload={}
    try:
        price_payload=http_json("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=12)
    except Exception:
        price_payload={}
    pol_usd=Decimal(str(((price_payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}).get("price") or "0"))
    if pol_usd<=0:
        raise RuntimeError("Current POL/USD price unavailable; cannot value Aave gas")
    gas_market=polygon_gas_market(w3,pol_usd)
    gas_price=int(gas_market["effective_gas_price_wei"])
    max_accounts=max(1,min(500,int(os.getenv("AAVE_V2_MAX_ACCOUNTS_PER_SCAN","250"))))
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT borrower_address FROM aave_v2_borrowers ORDER BY last_checked_at NULLS FIRST,last_seen_block DESC LIMIT %s",(max_accounts,))
        due_borrowers=[Web3.to_checksum_address(row[0]) for row in cur.fetchall()]
    all_results=[]
    checked=[]
    for borrower in due_borrowers:
        try:
            borrower_results=_candidate_pairs(w3,data,oracle,pool,borrower,reserves,block,quoter,gas_price,pol_usd,gas_market)
            all_results.extend(borrower_results)
            if not borrower_results:
                with store.connect() as conn:
                    conn.execute("UPDATE aave_v2_liquidation_candidates SET status='not_currently_actionable',observed_at=now(),verified_block=%s WHERE borrower_address=%s",(block,borrower))
            checked.append(borrower)
        except Exception:
            continue
    if checked:
        with store.connect() as conn:
            conn.execute("UPDATE aave_v2_borrowers SET last_checked_at=now() WHERE borrower_address = ANY(%s)",(checked,))
    min_profit=Decimal("0")
    with store.connect() as conn:
        for item in all_results:
            status=item["status"]
            evidence=dict(item)
            conn.execute("""INSERT INTO aave_v2_liquidation_candidates
              (chain_id,borrower_address,debt_asset,collateral_asset,health_factor,debt_balance,
               collateral_balance,debt_to_cover,quoted_collateral_out,estimated_gross_profit_usd,
               estimated_gas_cost_usd,estimated_net_profit_usd,verified_block,status,evidence)
              VALUES(137,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
              ON CONFLICT(borrower_address,debt_asset,collateral_asset) DO UPDATE SET
               observed_at=now(),health_factor=EXCLUDED.health_factor,debt_balance=EXCLUDED.debt_balance,
               collateral_balance=EXCLUDED.collateral_balance,debt_to_cover=EXCLUDED.debt_to_cover,
               quoted_collateral_out=EXCLUDED.quoted_collateral_out,
               estimated_gross_profit_usd=EXCLUDED.estimated_gross_profit_usd,
               estimated_gas_cost_usd=EXCLUDED.estimated_gas_cost_usd,
               estimated_net_profit_usd=EXCLUDED.estimated_net_profit_usd,
               verified_block=EXCLUDED.verified_block,status=EXCLUDED.status,evidence=EXCLUDED.evidence""",
              (item["borrower"],item["debt_asset"],item["collateral_asset"],str(item["health_factor"]),
               str(item["debt_balance"]),str(item["collateral_balance"]),str(item["debt_to_cover"]),
               str(item["quoted_output"]),item["gross_profit_usd"],item["gas_cost_usd"],item["net_profit_usd"],
               block,status,json.dumps(evidence,default=str)))
    return {"ok":True,"chain_id":137,"block":block,"log_scan":{"from_block":start,"to_block":end,
      "blocks_scanned":max(0,end-start+1),"next_block":end+1,"indexed_borrowers":len(borrowers)},
      "accounts_checked":len(checked),"indexed_borrower_total":len(due_borrowers),"candidate_pairs":len(all_results),
      "positive_estimates":sum(1 for x in all_results if x["status"]=="indicative_positive" and Decimal(x["net_profit_usd"])>=min_profit),
      "execution_enabled":False,"broadcast":False,"rpc_source":rpc_source,
      "coverage":coverage_mode,"historical_backfill_available":bool(os.getenv("AAVE_ARCHIVE_RPC_URL")),
      "min_net_profit_usd":"0; strictly positive net required"}
