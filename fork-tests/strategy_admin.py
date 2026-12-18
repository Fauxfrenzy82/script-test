"""Explicitly-confirmed, batched Polygon strategy allowlist setup."""
import json, math, os, time
from decimal import Decimal
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from wallet_keys import resolve_polygon_execution_key
from research_store import ResearchStore

CHAIN_ID=137
DATA_PROVIDER=Web3.to_checksum_address("0x243Aa95cAC2a25651eda86e80bEe66114413c43b")
DATA_PROVIDER_ABI=[{"type":"function","name":"getAllReservesTokens","stateMutability":"view","inputs":[],"outputs":[{"type":"tuple[]","components":[{"name":"symbol","type":"string"},{"name":"tokenAddress","type":"address"}]}]}]
ASSET_SYMBOLS={"USDC","USDC.E","USDT","WETH","WMATIC","WPOL","DAI","WBTC"}
QUICKSWAP_V2=Web3.to_checksum_address("0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff")
SUSHI_V2=Web3.to_checksum_address("0x1b02dA8Cb0d097eB8D57A175b88c7D8b47997506")
UNISWAP_V3=Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
DDL="""
CREATE TABLE IF NOT EXISTS strategy_admin_events (
 event_id bigserial PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now(),
 strategy text NOT NULL,action text NOT NULL,tx_hash text UNIQUE,status text NOT NULL,
 gas_used numeric(78,0),gas_cost_wei numeric(78,0),details jsonb NOT NULL DEFAULT '{}'::jsonb
);
"""
AAVE_ADMIN_ABI=[
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"allowedAsset","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"setAssetsAllowed","stateMutability":"nonpayable","inputs":[{"type":"address[]"},{"type":"bool"}],"outputs":[]}
]
MORPHO_ADMIN_ABI=AAVE_ADMIN_ABI
ARB_ADMIN_ABI=[
 {"type":"function","name":"owner","stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]},
 {"type":"function","name":"allowedToken","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"bool"}]},
 {"type":"function","name":"allowedRouterVenue","stateMutability":"view","inputs":[{"type":"address"}],"outputs":[{"type":"uint8"}]},
 {"type":"function","name":"setTokensAllowed","stateMutability":"nonpayable","inputs":[{"type":"address[]"},{"type":"bool"}],"outputs":[]},
 {"type":"function","name":"setRoutersAllowed","stateMutability":"nonpayable","inputs":[{"type":"address[]"},{"type":"uint8[]"}],"outputs":[]}
]

def _select_curated_reserve_assets(reserves):
    return sorted({Web3.to_checksum_address(address) for symbol,address in reserves
                   if str(symbol).upper() in ASSET_SYMBOLS})

def _deployment_key(key):
    return {"aave":"AAVE","morpho":"MORPHO","morpho_arbitrage":"MORPHO_ARB"}.get(str(key).lower(),str(key).upper())

def _deployment(store,key):
    contract_key=_deployment_key(key)
    with store.connect() as conn,conn.cursor() as cur:
        cur.execute("SELECT contract_address,owner_address FROM contract_deployments WHERE contract_key=%s AND chain_id=137 AND status='verified' ORDER BY deployed_at DESC LIMIT 1",(contract_key,))
        row=cur.fetchone()
    return (Web3.to_checksum_address(row[0]),Web3.to_checksum_address(row[1])) if row else (None,None)

def _send_admin(w3,account,key,strategy,action,fn,store):
    gas_price=int(w3.eth.gas_price)
    gas_cap=int(os.getenv("MORPHO_MAX_GAS_PRICE_WEI","100000000000"))
    if gas_price>gas_cap: raise RuntimeError("gas price exceeds configured Polygon cap")
    estimate=int(fn.estimate_gas({"from":account.address}))
    gas_limit=math.ceil(estimate*1.20)
    max_units=int(os.getenv("KRATOS_ADMIN_MAX_GAS_UNITS","500000"))
    if gas_limit>max_units: raise RuntimeError("allowlist batch exceeds admin gas-unit cap")
    reserve=int(Decimal(os.getenv("KRATOS_ADMIN_POL_RESERVE","0.05"))*Decimal(10**18))
    required=gas_limit*gas_price+reserve
    balance=int(w3.eth.get_balance(account.address))
    if balance<required: raise RuntimeError("wallet POL balance is below gas plus reserve")
    fn.call({"from":account.address,"gas":gas_limit})
    tx=fn.build_transaction({"from":account.address,"nonce":w3.eth.get_transaction_count(account.address),
        "chainId":CHAIN_ID,"gas":gas_limit,"gasPrice":gas_price})
    signed=w3.eth.account.sign_transaction(tx,key)
    tx_hash=w3.eth.send_raw_transaction(signed.raw_transaction)
    receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=180)
    if int(receipt.status)!=1: raise RuntimeError("allowlist transaction reverted")
    deadline=time.monotonic()+180
    while int(w3.eth.block_number)<int(receipt.blockNumber)+2 and time.monotonic()<deadline:
        time.sleep(2)
    if int(w3.eth.block_number)<int(receipt.blockNumber)+2:
        raise RuntimeError("allowlist transaction confirmation timeout")
    gas_cost=int(receipt.gasUsed)*int(receipt.effectiveGasPrice)
    with store.connect() as conn:
        conn.execute("""INSERT INTO strategy_admin_events(strategy,action,tx_hash,status,gas_used,gas_cost_wei,details)
          VALUES(%s,%s,%s,'confirmed',%s,%s,%s::jsonb) ON CONFLICT(tx_hash) DO NOTHING""",
          (strategy,action,tx_hash.hex(),int(receipt.gasUsed),str(gas_cost),
           json.dumps({"block_number":int(receipt.blockNumber),"gas_price_wei":gas_price,"estimated_gas":estimate})))
    return {"strategy":strategy,"action":action,"status":"confirmed","tx_hash":tx_hash.hex(),
            "block_number":int(receipt.blockNumber),"gas_used":int(receipt.gasUsed),"gas_cost_wei":str(gas_cost)}

def configure_polygon_strategy_allowlists(store:ResearchStore,confirmation:str):
    if confirmation!="CONFIGURE_POLYGON_STRATEGY_ALLOWLISTS":
        return {"ok":False,"broadcast":False,"error":"Explicit allowlist confirmation phrase missing"}
    key,key_source=resolve_polygon_execution_key()
    if not key:return {"ok":False,"broadcast":False,"error":"Polygon signer key unavailable"}
    rpc=os.getenv("POLYGON_RPC_URL")
    if not rpc:return {"ok":False,"broadcast":False,"error":"Polygon read RPC unavailable"}
    w3=Web3(Web3.HTTPProvider(rpc,request_kwargs={"timeout":20}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
    if not w3.is_connected() or int(w3.eth.chain_id)!=CHAIN_ID:
        return {"ok":False,"broadcast":False,"error":"Configured Polygon RPC is unavailable or wrong chain"}
    account=w3.eth.account.from_key(key)
    data=w3.eth.contract(address=DATA_PROVIDER,abi=DATA_PROVIDER_ABI)
    reserves=data.functions.getAllReservesTokens().call()
    assets=[asset for asset in _select_curated_reserve_assets(reserves) if w3.eth.get_code(asset)]
    if not assets:return {"ok":False,"broadcast":False,"error":"No curated Aave reserve assets verified on Polygon"}
    results=[];blocked=[]
    deployment_map={}
    for required_key in ("aave","morpho","morpho_arbitrage"):
        deployed_address,deployed_owner=_deployment(store,required_key)
        if not deployed_address:
            blocked.append({"strategy":required_key,"reason":"verified contract deployment missing"})
        elif deployed_owner.lower()!=account.address.lower():
            blocked.append({"strategy":required_key,"reason":"deployed owner differs from signer"})
        else:
            deployment_map[required_key]=(deployed_address,deployed_owner)
    if blocked:
        return {"ok":False,"broadcast":False,"signer":account.address,"verified_aave_reserve_assets":assets,"transactions":[],"blocked":blocked}
    targets=[("aave",AAVE_ADMIN_ABI,"allowedAsset","setAssetsAllowed"),
             ("morpho",MORPHO_ADMIN_ABI,"allowedAsset","setAssetsAllowed")]
    for strategy,abi,read_fn,set_fn in targets:
        address,owner=deployment_map[strategy]
        contract=w3.eth.contract(address=address,abi=abi)
        read_method=getattr(contract.functions,read_fn)
        set_method=getattr(contract.functions,set_fn)
        missing=[asset for asset in assets if not read_method(asset).call()]
        if not missing:continue
        result=_send_admin(w3,account,key,strategy,"allow_assets",set_method(missing,True),store)
        result["assets"]=missing;results.append(result)
    arb_address,arb_owner=deployment_map["morpho_arbitrage"]
    if arb_address:
        contract=w3.eth.contract(address=arb_address,abi=ARB_ADMIN_ABI)
        missing=[asset for asset in assets if not contract.functions.allowedToken(asset).call()]
        if missing:
            result=_send_admin(w3,account,key,"morpho_arbitrage","allow_tokens",contract.functions.setTokensAllowed(missing,True),store)
            result["assets"]=missing;results.append(result)
        routers=[QUICKSWAP_V2,SUSHI_V2,UNISWAP_V3]
        venues=[1,1,2]
        missing_routers=[(router,venue) for router,venue in zip(routers,venues)
                         if int(contract.functions.allowedRouterVenue(router).call())!=venue]
        if missing_routers:
            router_list=[x[0] for x in missing_routers];venue_list=[x[1] for x in missing_routers]
            result=_send_admin(w3,account,key,"morpho_arbitrage","allow_routers",
                contract.functions.setRoutersAllowed(router_list,venue_list),store)
            result["routers"]=router_list;results.append(result)
    asset_keys=[asset.lower() for asset in assets]
    market_ids=[]
    with store.connect() as conn,conn.cursor() as cur:
        cur.execute("SELECT DISTINCT market_id FROM morpho_liquidation_candidates WHERE chain_id=137 AND status='unhealthy_candidate' AND observed_at>now()-interval '5 minutes' AND lower(evidence->'loan_token'->>'address')=ANY(%s) AND lower(evidence->'collateral_token'->>'address')=ANY(%s)",(asset_keys,asset_keys))
        market_ids=[row[0] for row in cur.fetchall()]
        for market_id in market_ids:
            cur.execute("INSERT INTO morpho_market_allowlist(market_id,approved_at,approved_by,enabled) VALUES(%s,now(),'kratos_verified_candidate',true) ON CONFLICT(market_id) DO UPDATE SET enabled=true,approved_at=now(),approved_by='kratos_verified_candidate'",(market_id,))
    return {"ok":not blocked,"broadcast":bool(results),"signer":account.address,"signer_key_source":key_source,
            "verified_aave_reserve_assets":assets,"morpho_markets_enabled":market_ids,"transactions":results,"blocked":blocked,
            "note":"Only curated Aave reserve assets, fresh unhealthy Morpho markets using those assets, and the three supported Polygon router families are configured."}
