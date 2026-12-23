"""Read-only Fluid Polygon vault liquidation-swap discovery.

Fluid exposes a dedicated VaultLiquidationResolver. getAllVaultsSwap()
returns the currently available best liquidation swap per vault, including
the liquidation path and input/output amounts. This is a discovery signal,
not a net-profit claim: route execution, token transfer behaviour, gas,
MEV and transaction-level simulation remain separate gates.
"""
from __future__ import annotations
import json
import os
from decimal import Decimal
from typing import Any
from web3 import Web3
from collectors import http_json
from position_economics import collateral_snapshot, polygon_gas_market
from web3.middleware import ExtraDataToPOAMiddleware
from polygon_rpc import connect_polygon_web3

CHAIN_ID=137
STABLE_6_DECIMAL_INPUTS={
 Web3.to_checksum_address("0xc2132D05D31c914a87C6611C10748AEb04B58e8F").lower(),
 Web3.to_checksum_address("0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359").lower(),
 Web3.to_checksum_address("0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174").lower(),
}
VAULT_FACTORY=Web3.to_checksum_address("0x324c5Dc1fC42c7a4D43d92df1eBA58a54d13Bf2d")
VAULT_RESOLVER=Web3.to_checksum_address("0xA5C3E16523eeeDDcC34706b0E6bE88b4c6EA95cC")
LIQUIDATION_RESOLVER=Web3.to_checksum_address("0xd8d1a39b1Fe519113b6D8e1E82Dc92aedaD40948")
FACTORY_ABI=[
 {"type":"function","name":"totalVaults","stateMutability":"view","inputs":[],"outputs":[{"type":"uint256"}]}
]
VAULT_RESOLVER_ABI=[
 {"type":"function","name":"getAllVaultsAddresses","stateMutability":"view","inputs":[],"outputs":[{"type":"address[]"}]}
]
LIQUIDATION_RESOLVER_ABI=[
 {"type":"function","name":"getAllVaultsSwap","stateMutability":"nonpayable","inputs":[],"outputs":[
  {"type":"tuple[]","components":[
   {"name":"path","type":"tuple","components":[
    {"name":"protocol","type":"address"},{"name":"tokenIn","type":"address"},{"name":"tokenOut","type":"address"}]},
   {"name":"data","type":"tuple","components":[
    {"name":"inAmt","type":"uint256"},{"name":"outAmt","type":"uint256"},
    {"name":"withAbsorb","type":"bool"},{"name":"ratio","type":"uint256"}]}
  ]}
 ]}
]
TOKEN_ABI=[
 {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"symbol","stateMutability":"view","inputs":[],"outputs":[{"type":"string"}]}
]
DDL="""
CREATE TABLE IF NOT EXISTS fluid_liquidation_swaps (
 observation_id bigserial PRIMARY KEY, observed_at timestamptz NOT NULL DEFAULT now(),
 chain_id integer NOT NULL, vault_address text NOT NULL, token_in text NOT NULL, token_out text NOT NULL,
 amount_in numeric(78,0) NOT NULL, amount_out numeric(78,0) NOT NULL,
 token_in_decimals integer, token_out_decimals integer, token_in_symbol text, token_out_symbol text,
 with_absorb boolean NOT NULL, ratio numeric(78,0) NOT NULL, verified_block bigint NOT NULL,
 status text NOT NULL, evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(vault_address,token_in,token_out,verified_block)
);
CREATE INDEX IF NOT EXISTS fluid_liquidation_swaps_latest_idx
 ON fluid_liquidation_swaps(status,observed_at DESC);
"""

def _token_meta(w3,address,block,cache):
    key=address.lower()
    if key in cache:
        return cache[key]
    meta={"decimals":None,"symbol":None}
    try:
        c=w3.eth.contract(address=address,abi=TOKEN_ABI)
        meta["decimals"]=int(c.functions.decimals().call(block_identifier=block))
        meta["symbol"]=str(c.functions.symbol().call(block_identifier=block))[:32]
    except Exception:
        pass
    cache[key]=meta
    return meta

def scan_fluid_liquidations(store,run_id:str)->dict[str,Any]:
    if os.getenv("ACTIVE_CHAIN","polygon").lower()!="polygon":
        return {"ok":True,"skipped":True,"reason":"Polygon-only Fluid adapter","broadcast":False}
    with store.connect() as conn:
        conn.execute(DDL)
    w3,rpc_source=connect_polygon_web3(timeout=25,require_code=(VAULT_FACTORY,VAULT_RESOLVER,LIQUIDATION_RESOLVER))
    block=int(w3.eth.block_number)
    factory=w3.eth.contract(address=VAULT_FACTORY,abi=FACTORY_ABI)
    vault_resolver=w3.eth.contract(address=VAULT_RESOLVER,abi=VAULT_RESOLVER_ABI)
    liquidation=w3.eth.contract(address=LIQUIDATION_RESOLVER,abi=LIQUIDATION_RESOLVER_ABI)
    for address in (VAULT_FACTORY,VAULT_RESOLVER,LIQUIDATION_RESOLVER):
        if not w3.eth.get_code(address,block_identifier=block):
            raise RuntimeError("Fluid Polygon dependency has no bytecode: "+address)
    total_vaults=int(factory.functions.totalVaults().call(block_identifier=block))
    vaults=list(vault_resolver.functions.getAllVaultsAddresses().call(block_identifier=block))
    swaps=list(liquidation.functions.getAllVaultsSwap().call(block_identifier=block))
    token_cache={}
    price_cache={}
    pol_usd=None
    try:
        pol_payload=http_json("https://coins.llama.fi/prices/current/coingecko:polygon-ecosystem-token",timeout=10)
        pol_usd=Decimal(str(((pol_payload.get("coins") or {}).get("coingecko:polygon-ecosystem-token") or {}).get("price") or "0"))
    except Exception:
        pol_usd=None
    gas_market=polygon_gas_market(w3,pol_usd) if pol_usd and pol_usd>0 else None
    def _token_price_usd(address):
        key=address.lower()
        if key not in price_cache:
            try:
                payload=http_json("https://coins.llama.fi/prices/current/polygon:"+address,timeout=8)
                price_cache[key]=Decimal(str(((payload.get("coins") or {}).get("polygon:"+address) or {}).get("price") or "0"))
            except Exception:
                price_cache[key]=Decimal(0)
        return price_cache[key]
    saved=0
    dust_count=0
    candidate_count=0
    unverified_count=0
    for item in swaps:
        path=item[0]; data=item[1]
        vault=Web3.to_checksum_address(path[0])
        token_in=Web3.to_checksum_address(path[1])
        token_out=Web3.to_checksum_address(path[2])
        amount_in=int(data[0]); amount_out=int(data[1])
        with_absorb=bool(data[2]); ratio=int(data[3])
        if amount_in<=0 or amount_out<=0:
            continue
        is_dust = token_in.lower() in STABLE_6_DECIMAL_INPUTS and amount_in < 10_000
        in_meta=_token_meta(w3,token_in,block,token_cache)
        out_meta=_token_meta(w3,token_out,block,token_cache)
        out_price=_token_price_usd(token_out)
        collateral_check=collateral_snapshot(
          token_address=token_out,balance_raw=amount_out,decimals=out_meta.get("decimals"),
          price_usd=out_price if out_price>0 else None,enabled=True,
          token_code_present=bool(w3.eth.get_code(token_out,block_identifier=block)),
          block_number=block,source="Fluid liquidation resolver output + token metadata + DefiLlama spot price",
        )
        status = "dust_below_0_01_stable" if is_dust else ("available_liquidation_swap" if collateral_check["verified"] else "collateral_unverified")
        dust_count += int(is_dust)
        candidate_count += int(not is_dust and collateral_check["verified"])
        unverified_count += int(not is_dust and not collateral_check["verified"])
        evidence={"vault":vault,"token_in":token_in,"token_out":token_out,
          "amount_in":amount_in,"amount_out":amount_out,"with_absorb":with_absorb,
          "ratio":ratio,"block":block,"source":"Fluid VaultLiquidationResolver.getAllVaultsSwap",
          "net_profit_usd":None,"dust_classification":is_dust,"dust_threshold":"0.01 stable-token units",
          "collateral_check":collateral_check,"gas_market":gas_market,"gas_simulation_complete":False,
          "gas_estimate_scope":"No borrower transaction or absorb/buyCollateral call available in resolver-only adapter",
          "execution_enabled":False}
        with store.connect() as conn:
            conn.execute("""INSERT INTO fluid_liquidation_swaps
              (chain_id,vault_address,token_in,token_out,amount_in,amount_out,
               token_in_decimals,token_out_decimals,token_in_symbol,token_out_symbol,
               with_absorb,ratio,verified_block,status,evidence)
              VALUES(137,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
              ON CONFLICT(vault_address,token_in,token_out,verified_block) DO UPDATE SET
               observed_at=now(),amount_in=EXCLUDED.amount_in,amount_out=EXCLUDED.amount_out,
               with_absorb=EXCLUDED.with_absorb,ratio=EXCLUDED.ratio,status=EXCLUDED.status,
               evidence=EXCLUDED.evidence""",
              (vault,token_in,token_out,str(amount_in),str(amount_out),in_meta["decimals"],
               out_meta["decimals"],in_meta["symbol"],out_meta["symbol"],with_absorb,
               str(ratio),block,status,json.dumps(evidence,default=str)))
        saved+=1
    return {"ok":True,"chain_id":137,"block":block,"rpc_source":rpc_source,
      "vault_factory_total":total_vaults,"resolver_vault_count":len(vaults),
      "available_liquidation_swaps":len(swaps),"candidate_swaps":candidate_count,"dust_swaps":dust_count,"persisted_swaps":saved,
      "absorb_paths":sum(1 for x in swaps if bool(x[1][2])),
      "execution_enabled":False,"broadcast":False,"gas_market":gas_market,
      "collateral_verified_signals":candidate_count,
      "collateral_unverified_signals":unverified_count,
      "note":"Fluid resolver outputs receive token/price/collateral checks. This adapter still lacks borrower-level vault position discovery and exact absorb/buyCollateral transaction simulation; no signal is execution-qualified."}
