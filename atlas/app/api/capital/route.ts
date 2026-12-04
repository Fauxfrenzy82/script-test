import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(){
 try{
  const sql=db();
  const [sectors,chains,estimates]=await Promise.all([
   sql.unsafe("SELECT payload->>'sector' AS sector,count(*)::int AS observations,COALESCE(sum((payload->>'protocol_count')::int),0)::int AS protocols,max(observed_at) AS latest FROM protocol_observations WHERE source='capital-domain' GROUP BY payload->>'sector' ORDER BY observations DESC"),
   sql.unsafe("SELECT chain_key,count(*)::int AS observations,count(DISTINCT payload->>'sector')::int AS sectors,max(observed_at) AS latest FROM protocol_observations WHERE source='capital-domain' GROUP BY chain_key ORDER BY observations DESC"),
   sql.unsafe("SELECT estimate_id,opportunity_key,chain_key,protocol,gross_revenue_usd,gas_cost_usd,slippage_usd,protocol_fees_usd,other_costs_usd,net_profit_usd,capital_committed_usd,duration_seconds,evidence_grade,observed_at FROM economic_estimates WHERE net_profit_usd IS NOT NULL AND capital_committed_usd>0 ORDER BY net_profit_usd DESC LIMIT 30")
  ]);
  return json({ok:true,generatedAt:new Date().toISOString(),sectors,chains,estimates,allocationReady:estimates.length>0,interpretation:'Sector records are protocol-universe discovery, not investment recommendations. Capital rankings require comparable measured net economics; unknown costs are never assumed to be zero.'});
 }catch(e){return errorResponse(e);}
}
