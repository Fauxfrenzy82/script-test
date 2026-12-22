import { db, json, errorResponse } from '@/lib/db';
import { getLiveGasSnapshot, priceOpportunityGas } from '@/lib/gas';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET(){
 try{
  const sql=db();
  const [scan,rawLeads,history,economicRows,genericRows]=await Promise.all([
   sql.unsafe(`SELECT a.run_id,a.observed_at,a.content_text::jsonb AS summary
    FROM raw_artifacts a WHERE a.artifact_type='opportunity_scan_summary'
    ORDER BY a.observed_at DESC LIMIT 1`),
   sql.unsafe(`SELECT product_id,chain_key,status,protocol,payload,observed_at
    FROM protocol_observations
    WHERE source='cycle-arbitrage'
      AND run_id=COALESCE(
        (SELECT a.run_id FROM raw_artifacts a WHERE a.artifact_type='opportunity_scan_summary' ORDER BY a.observed_at DESC LIMIT 1),
        (SELECT p.run_id FROM protocol_observations p WHERE p.source='cycle-arbitrage' ORDER BY p.observed_at DESC LIMIT 1)
      )
    ORDER BY (payload->>'gross_profit_usd')::numeric DESC NULLS LAST
    LIMIT 200`),
   sql.unsafe(`SELECT count(DISTINCT run_id)::int AS scans,
      count(*) FILTER(WHERE (payload->>'net_profit_estimate_usd')::numeric>0)::int AS historical_positive_estimates,
      max(observed_at) AS latest
    FROM protocol_observations WHERE source='cycle-arbitrage' AND observed_at>now()-interval '24 hours'`),
   sql.unsafe(`SELECT e.estimate_id,e.run_id,e.opportunity_key,e.chain_key,e.protocol,
      e.gross_revenue_usd,e.gas_cost_usd,e.slippage_usd,e.protocol_fees_usd,e.other_costs_usd,
      e.net_profit_usd,e.capital_committed_usd,e.evidence_grade,e.assumptions,e.observed_at,s.gas_used
    FROM economic_estimates e
    LEFT JOIN LATERAL (
      SELECT gas_used FROM simulation_results s
      WHERE s.run_id=e.run_id AND s.chain_key=e.chain_key AND s.suite='beefy' AND s.gas_used IS NOT NULL
      ORDER BY s.observed_at DESC LIMIT 1
    ) s ON true
    WHERE e.observed_at>now()-interval '24 hours'
    ORDER BY e.observed_at DESC LIMIT 100`)
   ,sql.unsafe(`SELECT product_id,chain_key,status,protocol,source,payload,observed_at
    FROM protocol_observations
    WHERE source<>'cycle-arbitrage'
      AND observed_at>now()-interval '24 hours'
      AND (payload ? 'gross_profit_usd' OR payload ? 'net_profit_estimate_usd')
    ORDER BY observed_at DESC LIMIT 200`)
  ]);
  const chains=[...new Set([
    ...rawLeads.map((r:any)=>String(r.chain_key||'polygon').toLowerCase()),
    ...economicRows.map((r:any)=>String(r.chain_key||'').toLowerCase()),
    ...genericRows.map((r:any)=>String(r.chain_key||'').toLowerCase())
  ].filter(Boolean))];
  const snapshots=await Promise.all(chains.map(getLiveGasSnapshot));
  const snapshotByChain=new Map(snapshots.map((s:any)=>[s.chain,s]));
  const leads=rawLeads.map((row:any)=>{
    const snapshot=snapshotByChain.get(String(row.chain_key||'polygon').toLowerCase());
    if(!snapshot)return {...row,payload:{...row.payload,gas_analysis:{status:'gas_snapshot_missing',execution_eligible:false}}};
    const gas=priceOpportunityGas({...row.payload,market_observation_at:row.payload?.market_observation_at||row.observed_at},snapshot,300);
    const payload={...row.payload,gas_cost_usd:gas.gas_cost_usd,gas_cost_native:gas.gas_cost_native,gas_price_wei:gas.gas_price_wei,net_profit_estimate_usd:gas.net_profit_usd,gas_analysis:gas,execution_eligible:false};
    return {...row,status:gas.status,payload};
  });
  const economicEstimates=economicRows.map((row:any)=>{
    const snapshot=snapshotByChain.get(String(row.chain_key||'').toLowerCase());
    const gas=snapshot && row.gas_used != null && row.gas_cost_usd != null && row.net_profit_usd != null ? priceOpportunityGas({gross_profit_usd:Number(row.net_profit_usd)+Number(row.gas_cost_usd),gas_units_estimate:row.gas_used,uncertainty_buffer_usd:0,market_observation_at:row.observed_at},snapshot,300):null;
    return {...row,live_gas:gas,live_net_profit_usd:gas?.net_profit_usd??null,execution_eligible:false};
  });
  const genericLeads=genericRows.map((row:any)=>{
    const snapshot=snapshotByChain.get(String(row.chain_key||'').toLowerCase());
    const priorGross=row.payload?.gross_profit_usd;
    const reconstructedGross=priorGross!=null?Number(priorGross):
      row.payload?.net_profit_estimate_usd!=null&&row.payload?.gas_cost_usd!=null
        ? Number(row.payload.net_profit_estimate_usd)+Number(row.payload.gas_cost_usd)+Number(row.payload.uncertainty_buffer_usd??0)
        : null;
    const gas=snapshot?priceOpportunityGas({...row.payload,gross_profit_usd:reconstructedGross,market_observation_at:row.payload?.market_observation_at||row.observed_at},snapshot,300):null;
    const payload={...row.payload,gross_profit_usd:reconstructedGross,gas_cost_usd:gas?.gas_cost_usd??null,gas_cost_native:gas?.gas_cost_native??null,gas_price_wei:gas?.gas_price_wei??null,net_profit_estimate_usd:gas?.net_profit_usd??null,gas_analysis:gas||{status:'gas_snapshot_missing',execution_eligible:false},execution_eligible:false};
    return {...row,status:gas?.status||'gas_snapshot_missing',payload};
  });
  const economicLeads=economicEstimates.map((row:any)=>({
    product_id:'economic-'+row.estimate_id,
    chain_key:row.chain_key,
    protocol:row.protocol||row.opportunity_key,
    source:'economic_estimate',
    observed_at:row.observed_at,
    status:row.live_gas?.status||'gas_units_missing',
    payload:{
      kind:'economic_estimate',
      notional_usd:row.capital_committed_usd,
      gross_profit_usd:row.live_gas?.gross_profit_usd??null,
      gas_cost_usd:row.live_gas?.gas_cost_usd??null,
      gas_cost_native:row.live_gas?.gas_cost_native??null,
      gas_price_wei:row.live_gas?.gas_price_wei??null,
      net_profit_estimate_usd:row.live_gas?.net_profit_usd??null,
      uncertainty_buffer_usd:0,
      gas_analysis:row.live_gas||{status:'gas_units_missing',execution_eligible:false,blockers:['No matching simulation gas-used measurement']},
      route:[],
      route_hops:null,
      token_screen_pass:false,
      execution_eligible:false
    }
  }));
  const allLeads=[...leads,...genericLeads,...economicLeads];
  const latest=scan[0]||null;
  const positive=allLeads.filter((r:any)=>r.payload?.gas_analysis?.status==='positive_net_estimate').length;
  const top=allLeads.reduce((best:any,r:any)=>Number(r.payload?.net_profit_estimate_usd)>Number(best?.payload?.net_profit_estimate_usd??-Infinity)?r:best,null);
  const summary={...(latest?.summary||{}),cycles_tested:latest?.summary?.cycles_tested??leads.length,positive_estimates:positive,top_net_estimate_usd:top?.payload?.net_profit_estimate_usd??null,gas_repriced_count:allLeads.filter((r:any)=>r.payload?.gas_analysis?.gas_cost_usd!=null).length,gas_blocked_count:allLeads.filter((r:any)=>r.payload?.gas_analysis?.status==='gas_price_cap_exceeded').length,gas_policy_max_gwei:300};
  return json({ok:true,summary,run_id:latest?.run_id||rawLeads[0]?.run_id||null,scanned_at:latest?.observed_at||rawLeads[0]?.observed_at||null,leads:allLeads,economic_estimates:economicEstimates,gas_snapshots:snapshots,history:history[0]||{scans:0,historical_positive_estimates:0,latest:null},policy:{maxGasGwei:300,allNetEstimatesRepricedAtRequestTime:true,executionEnabled:false,reason:'No transaction is broadcast by the Atlas read model; positive estimates still require exact calldata simulation and independent execution checks.'}});
 }catch(e){return errorResponse(e);}
}
