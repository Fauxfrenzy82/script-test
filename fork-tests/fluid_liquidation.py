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
from typing import Any
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from polygon_rpc import connect_polygon_web3

CHAIN_ID=137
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
    saved=0
    for item in swaps:
        path=item[0]; data=item[1]
        vault=Web3.to_checksum_address(path[0])
        token_in=Web3.to_checksum_address(path[1])
        token_out=Web3.to_checksum_address(path[2])
        amount_in=int(data[0]); amount_out=int(data[1])
        with_absorb=bool(data[2]); ratio=int(data[3])
        if amount_in<=0 or amount_out<=0:
            continue
        in_meta=_token_meta(w3,token_in,block,token_cache)
        out_meta=_token_meta(w3,token_out,block,token_cache)
        evidence={"vault":vault,"token_in":token_in,"token_out":token_out,
          "amount_in":amount_in,"amount_out":amount_out,"with_absorb":with_absorb,
          "ratio":ratio,"block":block,"source":"Fluid VaultLiquidationResolver.getAllVaultsSwap",
          "net_profit_usd":None,"execution_enabled":False}
        with store.connect() as conn:
            conn.execute("""INSERT INTO fluid_liquidation_swaps
              (chain_id,vault_address,token_in,token_out,amount_in,amount_out,
               token_in_decimals,token_out_decimals,token_in_symbol,token_out_symbol,
               with_absorb,ratio,verified_block,status,evidence)
              VALUES(137,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'available_liquidation_swap',%s::jsonb)
              ON CONFLICT(vault_address,token_in,token_out,verified_block) DO UPDATE SET
               observed_at=now(),amount_in=EXCLUDED.amount_in,amount_out=EXCLUDED.amount_out,
               with_absorb=EXCLUDED.with_absorb,ratio=EXCLUDED.ratio,status=EXCLUDED.status,
               evidence=EXCLUDED.evidence""",
              (vault,token_in,token_out,str(amount_in),str(amount_out),in_meta["decimals"],
               out_meta["decimals"],in_meta["symbol"],out_meta["symbol"],with_absorb,
               str(ratio),block,json.dumps(evidence,default=str)))
        saved+=1
    return {"ok":True,"chain_id":137,"block":block,"rpc_source":rpc_source,
      "vault_factory_total":total_vaults,"resolver_vault_count":len(vaults),
      "available_liquidation_swaps":len(swaps),"persisted_swaps":saved,
      "absorb_paths":sum(1 for x in swaps if bool(x[1][2])),
      "execution_enabled":False,"broadcast":False,
      "note":"Fluid swap resolver signals are not yet net-profit verified. Each candidate still needs token-price validation, exact transaction simulation, gas and MEV deduction."}
