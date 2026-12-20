"""Read-only Morpho Blue liquidation economics planner.

This module discovers and ranks liquidation sizes before an executor is deployed.
Its gas figure is explicitly a conservative baseline, not an exact estimate; it
never signs, deploys, broadcasts, or treats a quote as proof of execution.
"""
from __future__ import annotations
import json
import math
import os
from decimal import Decimal
from typing import Any

from web3 import Web3
from polygon_rpc import connect_polygon_web3, max_gas_price_wei, live_polygon_fee_data
from security_utils import redact_secrets

from morpho_execution import (
    MORPHO, QUOTER_V2, WMATIC, MULTICALL3, MORPHO_ABI, QUOTER_ABI,
    _accrued_market, _best_route_quote, _price_usd, _token_decimals,
    liquidation_incentive_factor_wad, shares_to_assets_up,
    seized_assets_for_repay, flash_loan_amount,
)

JPYC = Web3.to_checksum_address("0xE7C3D8C9a439feDe00D2600032D5dB0Be71C3c29")
USDC = Web3.to_checksum_address("0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359")


DDL = """
CREATE TABLE IF NOT EXISTS morpho_liquidation_plans (
 plan_id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
 market_id text NOT NULL, borrower_address text NOT NULL, repay_bps integer NOT NULL,
 status text NOT NULL, repay_shares numeric(78,0), repay_assets numeric(78,0),
 collateral_seized numeric(78,0), quoted_output numeric(78,0),
 amount_out_minimum numeric(78,0), gas_price_wei numeric(78,0),
 gas_limit_estimate numeric(78,0), gas_cost_native numeric(78,0),
 gas_cost_debt_token numeric(78,0), gross_profit_usd numeric,
 gas_cost_usd numeric, net_profit_usd numeric,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS morpho_liquidation_plans_recent_idx
 ON morpho_liquidation_plans(market_id,borrower_address,created_at DESC);
ALTER TABLE morpho_liquidation_candidates
 ADD COLUMN IF NOT EXISTS planner_checked_at timestamptz;
"""


def _debt_price_usd(w3, quoter, address: str, decimals: int) -> Decimal:
    """Prefer a fresh market price; fall back to a small live on-chain quote into USDC."""
    try:
        return _price_usd(address)
    except Exception:
        token = Web3.to_checksum_address(address)
        if token.lower() == USDC.lower():
            raise
        usdc_usd = _price_usd(USDC)
        token_decimals = int(decimals)
        if token_decimals < 0 or token_decimals > 36:
            raise RuntimeError("unsupported token decimals for on-chain price fallback")
        # Quote 0.01 token to limit price impact while retaining enough output precision.
        sample_amount = max(1, (10 ** token_decimals) // 100)
        quoted_usdc, _path, _fees, _gas, _tokens = _best_route_quote(
            w3, quoter, token, USDC, sample_amount, allow_three_hop=False
        )
        token_units = Decimal(sample_amount) / Decimal(10 ** token_decimals)
        price = (Decimal(int(quoted_usdc)) / Decimal(10**6)) / token_units * usdc_usd
        if price <= 0:
            raise RuntimeError("on-chain token/USDC price quote was zero")
        return price

def _execution_gas_gate(gas_price_wei: int, gas_cap_wei: int) -> dict[str, Any]:
    eligible = gas_cap_wei > 0 and gas_price_wei <= gas_cap_wei
    return {
        "eligible": eligible,
        "gas_price_wei": int(gas_price_wei),
        "gas_price_cap_wei": int(gas_cap_wei),
        "reason": None if eligible else
            "live Polygon gas exceeds the execution ceiling; research continues, execution remains blocked",
        "research_continues": True,
        "broadcast": False,
    }


def plan_morpho_liquidations(store, run_id: str | None = None, limit: int = 5) -> dict[str, Any]:
    if os.getenv("ACTIVE_CHAIN", "polygon").lower() != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho planner",
                "execution_authorized": False, "broadcast": False}
    with store.connect() as conn:
        conn.execute(DDL)
    w3, rpc_source = connect_polygon_web3(timeout=15, require_code=(MORPHO, QUOTER_V2, MULTICALL3))
    block = int(w3.eth.block_number)
    fee_data = live_polygon_fee_data(w3)
    gas_price = int(fee_data["gas_price_wei"])
    gas_cap = max_gas_price_wei()
    # Research must continue when gas is expensive. The cap is an execution
    # guard only; exact transaction gas and net economics are evaluated later
    # against final executor calldata. Never discard discovery because of gas.
    execution_gas_gate = _execution_gas_gate(gas_price, gas_cap)
    execution_gas_eligible = execution_gas_gate["eligible"]
    morpho = w3.eth.contract(address=MORPHO, abi=MORPHO_ABI)
    quoter = w3.eth.contract(address=QUOTER_V2, abi=QUOTER_ABI)
    # Exact gas is estimated from final executor calldata in morpho_execution.py.
    gas_limit = None
    gas_native = None
    gas_native_units = None
    slippage_bps = max(10, min(500, int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS", "100"))))
    size_options = tuple(int(x) for x in os.getenv(
        "MORPHO_REPAY_BPS_OPTIONS", "1000,2500,5000,7500,10000"
    ).split(",") if x.strip())
    size_options = tuple(x for x in size_options if 100 <= x <= 10_000) or (1000,2500,5000,7500,10000)
    candidate_limit = max(1, min(200, int(limit)))
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT c.market_id,c.borrower_address
          FROM morpho_liquidation_candidates c
          WHERE c.status='unhealthy_candidate' AND c.verified_block >= %s
          AND (c.planner_checked_at IS NULL OR c.planner_checked_at < now()-interval '5 minutes')
          AND NOT EXISTS (
            SELECT 1 FROM morpho_liquidation_plans p
            WHERE p.market_id=c.market_id AND p.borrower_address=c.borrower_address
              AND p.created_at > now()-interval '60 seconds'
          )
          ORDER BY c.observed_at DESC LIMIT %s""", (max(0, block-5000), candidate_limit))
        candidates = cur.fetchall()
    plans = []
    errors = []
    for raw_market_id, raw_borrower in candidates:
        market_id = str(raw_market_id).lower()
        borrower = Web3.to_checksum_address(raw_borrower)
        with store.connect() as conn:
            conn.execute("UPDATE morpho_liquidation_candidates SET planner_checked_at=now() WHERE market_id=%s AND borrower_address=%s",
                         (market_id, borrower))
        try:
            market_bytes = bytes.fromhex(market_id.removeprefix("0x"))
            params = tuple(morpho.functions.idToMarketParams(market_bytes).call(block_identifier=block))
            state, accrued_borrow_assets = _accrued_market(w3, morpho, market_bytes, params)
            position = morpho.functions.position(market_bytes, borrower).call(block_identifier=block)
            borrow_shares, collateral = int(position[1]), int(position[2])
            if borrow_shares <= 0 or collateral <= 0 or int(state[3]) <= 0:
                with store.connect() as conn:
                    conn.execute("""UPDATE morpho_liquidation_candidates SET status='no_debt',
                      verified_block=%s,observed_at=now() WHERE market_id=%s AND borrower_address=%s""",
                      (block, market_id, borrower))
                continue
            debt = Web3.to_checksum_address(params[0])
            collateral_token = Web3.to_checksum_address(params[1])
            oracle = w3.eth.contract(address=Web3.to_checksum_address(params[2]),
                                     abi=[{"type":"function","name":"price","stateMutability":"view",
                                           "inputs":[],"outputs":[{"type":"uint256"}]}])
            oracle_price = int(oracle.functions.price().call(block_identifier=block))
            total_borrow_shares = int(state[3])
            current_debt = shares_to_assets_up(borrow_shares, accrued_borrow_assets, total_borrow_shares)
            max_borrow = (collateral * oracle_price // 10**36) * int(params[4]) // 10**18
            if max_borrow >= current_debt:
                with store.connect() as conn:
                    conn.execute("""UPDATE morpho_liquidation_candidates SET status='healthy',
                      is_healthy=true,verified_block=%s,observed_at=now()
                      WHERE market_id=%s AND borrower_address=%s""", (block, market_id, borrower))
                continue
            debt_decimals = _token_decimals(w3, debt)
            debt_usd = _debt_price_usd(w3, quoter, debt, debt_decimals)
            native_usd = _debt_price_usd(w3, quoter, WMATIC, 18)
            gas_cost_usd = None
            gas_cost_debt = None
            gas_path = b""
            gas_fees = []
            gas_quote_gas = None
            gas_route_tokens = []
            lif = liquidation_incentive_factor_wad(int(params[4]))
            market_plans = []
            for repay_bps in size_options:
                repay_shares = max(1, borrow_shares * repay_bps // 10_000)
                repay_shares = min(repay_shares, borrow_shares)
                repay_assets = shares_to_assets_up(repay_shares, accrued_borrow_assets, total_borrow_shares)
                if repay_assets <= 0:
                    continue
                seized = seized_assets_for_repay(repay_assets, lif, oracle_price)
                if seized <= 0 or seized > collateral:
                    continue
                quoted, swap_path, route_fees, quote_gas, route_tokens = _best_route_quote(
                    w3, quoter, collateral_token, debt, seized
                )
                amount_out_min = quoted * (10_000 - slippage_bps) // 10_000
                flash_amount = flash_loan_amount(repay_assets)
                gross_token = amount_out_min - flash_amount
                gross_usd = Decimal(gross_token) / Decimal(10**debt_decimals) * debt_usd
                net_usd = None
                status = "awaiting_exact_transaction_simulation" if gross_token > 0 else "gross_unprofitable_estimate"
                evidence = {
                    "chain_id": 137, "block_number": block, "market_id": market_id,
                    "borrower": borrower, "repay_bps": repay_bps,
                    "current_debt_assets": str(current_debt), "repay_shares": str(repay_shares),
                    "repay_assets": str(repay_assets), "collateral_seized_estimate": str(seized),
                    "quoted_output": str(quoted), "minimum_output_after_slippage": str(amount_out_min),
                    "flash_loan_principal": str(flash_amount), "flash_loan_fee": "0",
                    "gas_price_wei": str(gas_price), "gas_price_gwei": str(Decimal(gas_price)/Decimal(10**9)),
                    "gas_fee_source": fee_data["source"], "gas_fee_sampled_at": fee_data["sampled_at"],
                    "gas_limit_estimate": None, "gas_estimate_source": "exact_executor_simulation_required",
                    "gas_estimate_is_exact": False, "gas_cost_native": None,
                    "gas_cost_debt_token": None, "gas_cost_usd": None,
                    "gross_profit_usd": str(gross_usd), "estimated_net_profit_usd": None,
                    "debt_token": debt, "collateral_token": collateral_token,
                    "debt_token_decimals": debt_decimals, "debt_token_price_usd": str(debt_usd),
                    "native_price_usd": str(native_usd), "swap_route_tokens": route_tokens,
                    "swap_route_fee_tiers": route_fees, "swap_path": "0x"+swap_path.hex(),
                    "gas_conversion_route_tokens": [], "gas_conversion_fee_tiers": [], "gas_conversion_path": None,
                    "quoter_gas_estimate": quote_gas, "slippage_bps": slippage_bps,
                    "market_lltv_wad": str(params[4]), "oracle_price_1e36": str(oracle_price),
                    "rpc_source": "configured" if rpc_source == os.getenv("POLYGON_RPC_URL","").strip() else "public_fallback",
                    "execution_gas_eligible": execution_gas_eligible,
                    "execution_gas_gate_reason": execution_gas_gate["reason"],
                    "execution_authorized": False, "broadcast": False,
                }
                with store.connect() as conn:
                    conn.execute("""INSERT INTO morpho_liquidation_plans
                      (market_id,borrower_address,repay_bps,status,repay_shares,repay_assets,
                       collateral_seized,quoted_output,amount_out_minimum,gas_price_wei,gas_limit_estimate,
                       gas_cost_native,gas_cost_debt_token,gross_profit_usd,gas_cost_usd,net_profit_usd,evidence)
                      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                      (market_id,borrower,repay_bps,status,str(repay_shares),str(repay_assets),str(seized),
                       str(quoted),str(amount_out_min),str(gas_price),gas_limit,gas_native,
                       str(gas_cost_debt) if gas_cost_debt is not None else None,str(gross_usd),gas_cost_usd,net_usd,
                       json.dumps(evidence,default=str)))
                market_plans.append({"repay_bps":repay_bps,"status":status,
                                     "gross_profit_usd":str(gross_usd),"estimated_net_profit_usd":None,"evidence":evidence})
            if market_plans:
                best = max(market_plans,key=lambda x:Decimal(x["gross_profit_usd"]))
                plans.append({"market_id":market_id,"borrower":borrower,"best_size":best,
                              "sizes_tested":len(market_plans)})
        except Exception as exc:
            error = {"market_id":market_id,"borrower":borrower,"error":type(exc).__name__,
                     "message":redact_secrets(exc)[:300]}
            errors.append(error)
    plans.sort(key=lambda x:Decimal(x["best_size"]["gross_profit_usd"]),reverse=True)
    result = {"ok":True,"chain_id":137,"block_number":block,"rpc_source":"configured" if rpc_source == os.getenv("POLYGON_RPC_URL","").strip() else "public_fallback",
              "candidates_considered":len(candidates),"plans_created":sum(x["sizes_tested"] for x in plans),
              "gross_positive_candidates":sum(1 for x in plans if x["best_size"]["status"]=="awaiting_exact_transaction_simulation"),
              "top_opportunities":plans[:10],
              "errors":errors,"gas_price_wei":gas_price,"gas_fee_source":fee_data["source"],"gas_fee_sampled_at":fee_data["sampled_at"],
              "gas_price_cap_wei":gas_cap,"execution_gas_gate":execution_gas_gate,
              "gas_limit_estimate":None,"gas_estimate_is_exact":False,
              "net_profit_authority":"morpho_execution_exact_simulation",
              "execution_authorized":False,"broadcast":False}
    if store is not None and run_id:
        store.artifact(run_id,"morpho_liquidation_planner","morpho-liquidation-plans.json",
                       json.dumps(result,sort_keys=True,default=str))
    return result
