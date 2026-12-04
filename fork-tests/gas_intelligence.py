"""Read-only cross-chain gas benchmarks. Benchmarks are indicative, never execution quotes."""
import json, time, urllib.request
from decimal import Decimal
from chain_registry import EVM_CHAINS, NON_EVM_NETWORKS, rpc_url
from advanced_research import _rpc, _host
BENCHMARKS={"native_transfer":21000,"erc20_transfer":65000,"dex_swap":150000,"multi_hop_swap":220000,"lp_entry":220000,"lp_exit":220000,"vault_deposit":180000,"vault_withdraw":180000,"reward_harvest":250000,"reward_claim":120000,"lending_supply":180000,"lending_borrow":250000,"liquidation":500000,"bridge_deposit":250000,"multi_step_execution":450000}
def prices():
 ids=sorted({c["price"] for c in EVM_CHAINS.values()});url="https://coins.llama.fi/prices/current/"+",".join("coingecko:"+x for x in ids)
 try:
  req=urllib.request.Request(url,headers={"User-Agent":"KRATOS/1.0"})
  with urllib.request.urlopen(req,timeout=18) as r:data=json.loads(r.read().decode())
  return {k.split(":",1)[-1]:Decimal(str(v["price"])) for k,v in data.get("coins",{}).items() if v.get("price") is not None}
 except Exception:return {}
def collect_gas_intelligence(store,run_id):
 px=prices();summary={"ok":False,"chains":{},"non_evm_candidates":NON_EVM_NETWORKS,"benchmarks":BENCHMARKS};rows=[]
 for chain,cfg in EVM_CHAINS.items():
  url=rpc_url(chain);start=time.perf_counter();out={"chain_id":cfg["id"],"native_symbol":cfg["native"],"endpoint_host":_host(url),"status":"unavailable","benchmarks":{}}
  try:
   actual=int(_rpc(url,"eth_chainId"),16)
   if actual!=cfg["id"]:raise ValueError("chain ID mismatch: "+str(actual))
   block=_rpc(url,"eth_getBlockByNumber",["latest",False]) or {};gas=int(_rpc(url,"eth_gasPrice"),16)
   try:priority=int(_rpc(url,"eth_maxPriorityFeePerGas"),16)
   except Exception:priority=None
   out.update({"status":"measured","actual_chain_id":actual,"block_number":int(block["number"],16),"gas_price_wei":str(gas),"base_fee_wei":block.get("baseFeePerGas"),"priority_fee_wei":str(priority) if priority else None,"native_price_usd":str(px[cfg["price"]]) if cfg["price"] in px else None,"rpc_latency_ms":round((time.perf_counter()-start)*1000,2)})
   if cfg["price"] in px:
    for op,units in BENCHMARKS.items():
     native=Decimal(gas)*units/Decimal(10**18);usd=native*px[cfg["price"]]
     out["benchmarks"][op]={"gas_units_assumption":units,"cost_native":str(native),"cost_usd":str(usd),"l1_data_fee_included":False}
   else:out["price_status"]="native price unavailable"
  except Exception as e:out.update({"status":"unavailable","error_class":type(e).__name__,"error":str(e)[:250],"rpc_latency_ms":round((time.perf_counter()-start)*1000,2)})
  summary["chains"][chain]=out
  rows.append({"source":"gas-intelligence","chain_key":chain,"protocol":"Gas benchmark","product_id":"operation-benchmarks","status":out["status"],"payload":{"chain_id":cfg["id"],"native_symbol":cfg["native"],"endpoint_host":out["endpoint_host"],"status":out["status"],"gas_price_wei":out.get("gas_price_wei"),"base_fee_wei":out.get("base_fee_wei"),"priority_fee_wei":out.get("priority_fee_wei"),"native_price_usd":out.get("native_price_usd"),"block_number":out.get("block_number"),"rpc_latency_ms":out.get("rpc_latency_ms"),"benchmarks":out["benchmarks"],"error_class":out.get("error_class"),"error":out.get("error")}})
 if rows:store.protocol_observations(run_id,rows)
 summary["coverage"]={"evm_candidates":len(EVM_CHAINS),"evm_measured":sum(x["status"]=="measured" for x in summary["chains"].values()),"non_evm_candidates":len(NON_EVM_NETWORKS),"non_evm_measured":0}
 summary["ok"]=summary["coverage"]["evm_measured"]>0
 summary["limitations"]=["L2 data-publication fees are excluded unless independently measured.","Operation gas units are explicit benchmark assumptions, not transaction-specific eth_estimateGas results.","Non-EVM networks are registered but not represented as EVM gas measurements."]
 store.artifact(run_id,"gas_intelligence_summary","gas-intelligence.json",json.dumps(summary,sort_keys=True,default=str));return summary
