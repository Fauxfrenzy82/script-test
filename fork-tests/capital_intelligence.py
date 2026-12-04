"""Cross-sector protocol universe discovery; no automatic profitability claims."""
import json,urllib.request
from chain_registry import EVM_CHAINS,NON_EVM_NETWORKS
SECTORS={"dex_liquidity":["dex","exchange","amm","spot"],"lending_credit":["lending","cdp","money market","borrow"],"yield_vaults":["yield","vault"],"staking_restaking":["staking","restaking"],"derivatives":["derivatives","perps","perpetual","options"],"stablecoins":["stablecoin"],"real_world_assets":["rwa","real world assets","tokenized"],"bridges_interoperability":["bridge","cross chain"],"insurance_protection":["insurance"],"infrastructure_data":["oracle","infrastructure","data availability"]}
ALIASES={"ethereum":"Ethereum","optimism":"Optimism","polygon":"Polygon","bsc":"Binance","gnosis":"Gnosis","zksync":"zkSync Era","polygon-zkevm":"Polygon zkEVM","base":"Base","arbitrum":"Arbitrum","avalanche":"Avalanche","celo":"Celo","mantle":"Mantle","linea":"Linea","scroll":"Scroll","opbnb":"opBNB","sonic":"Sonic","unichain":"Unichain","blast":"Blast","mode":"Mode","worldchain":"World Chain","berachain":"Berachain","ink":"Ink"}
def classify(category,name=""):
 t=(str(category or "")+" "+str(name or "")).lower()
 for sector,terms in SECTORS.items():
  if any(x in t for x in terms):return sector
 return None
def get(url):
 req=urllib.request.Request(url,headers={"User-Agent":"KRATOS/1.0","Accept":"application/json"})
 with urllib.request.urlopen(req,timeout=25) as r:return json.loads(r.read().decode())
def collect_capital_universe(store,run_id):
 result={"ok":False,"source":"DefiLlama protocol directory","observed":0,"sectors":{},"chains":{},"non_evm_candidates":NON_EVM_NETWORKS}
 try:
  ps=get("https://api.llama.fi/protocols");rows=[];counts={}
  for chain in EVM_CHAINS:
   alias=ALIASES.get(chain)
   if not alias:continue
   buckets={s:[] for s in SECTORS}
   for p in ps:
    if alias not in (p.get("chains") or []):continue
    sector=classify(p.get("category"),p.get("name"))
    if not sector:continue
    v=(p.get("chainTvls") or {}).get(alias)
    if isinstance(v,dict):v=v.get("tvl")
    try:tvl=float(v) if v is not None else None
    except (ValueError,TypeError):tvl=None
    buckets[sector].append((tvl if tvl is not None else -1,p))
   for sector,items in buckets.items():
    selected=sorted(items,key=lambda z:z[0],reverse=True)[:5]
    if not selected:continue
    top=[{"name":p.get("name"),"slug":p.get("slug"),"category":p.get("category"),"tvl_usd":None if tvl<0 else tvl,"url":p.get("url")} for tvl,p in selected]
    rows.append({"source":"capital-domain","chain_key":chain,"protocol":"Sector discovery","product_id":sector+"@"+chain,"status":"discovered","tvl_usd":None,"payload":{"sector":sector,"source_chain":alias,"top_protocols":top,"protocol_count":len(items),"source":"DefiLlama","interpretation":"Sector universe discovery; listed TVL is not executable liquidity or net return."}})
    counts[sector]=counts.get(sector,0)+len(top)
  if rows:store.protocol_observations(run_id,rows)
  result.update({"ok":True,"observed":len(rows),"sectors":counts,"chains":{c:sum(r["chain_key"]==c for r in rows) for c in EVM_CHAINS},"directory_protocols":len(ps)})
 except Exception as e:result.update({"error_class":type(e).__name__,"error":str(e)[:400]})
 result["limitations"]=["Sector classification is heuristic and preserves source category.","Non-EVM networks are candidates only until native data adapters exist.","TVL is not pool depth, claimable rewards, yield or investment evidence."]
 store.artifact(run_id,"capital_universe_summary","capital-universe.json",json.dumps(result,sort_keys=True,default=str));return result
def collect_capital_allocation(store,run_id):
 result={"ok":False,"allocation_ready":False,"ranked_economic_estimates":[]}
 try:
  with store.connect() as conn:
   cur=conn.cursor()
   cur.execute("SELECT chain_key,protocol,source,count(*),max(observed_at) FROM protocol_observations WHERE observed_at>now()-interval '14 days' GROUP BY chain_key,protocol,source ORDER BY max(observed_at) DESC LIMIT 200")
   result["evidence_coverage"]=[{"chain":r[0],"protocol":r[1],"source":r[2],"observations":r[3],"latest":r[4].isoformat() if r[4] else None} for r in cur.fetchall()]
   cur.execute("SELECT estimate_id,opportunity_key,chain_key,protocol,net_profit_usd,capital_committed_usd,duration_seconds,evidence_grade,observed_at FROM economic_estimates WHERE net_profit_usd IS NOT NULL AND capital_committed_usd>0 ORDER BY net_profit_usd DESC LIMIT 30")
   result["ranked_economic_estimates"]=[{"id":r[0],"opportunity":r[1],"chain":r[2],"protocol":r[3],"net_usd":str(r[4]),"capital_usd":str(r[5]),"duration_seconds":str(r[6]) if r[6] is not None else None,"evidence_grade":r[7],"observed_at":r[8].isoformat() if r[8] else None} for r in cur.fetchall()]
  result.update({"ok":True,"allocation_ready":bool(result["ranked_economic_estimates"]),"policy":"No investment ranking is emitted without measured net economics; unknown costs are never treated as zero."})
 except Exception as e:result.update({"error_class":type(e).__name__,"error":str(e)[:400]})
 store.artifact(run_id,"capital_allocation_summary","capital-allocation.json",json.dumps(result,sort_keys=True,default=str));return result
