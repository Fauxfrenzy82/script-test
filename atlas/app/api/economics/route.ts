import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET() {
 try {
  const rows=await db().unsafe("SELECT e.estimate_id,e.run_id,e.observed_at,e.opportunity_key,e.chain_key,e.protocol,e.gross_revenue_usd,e.gas_cost_usd,e.slippage_usd,e.protocol_fees_usd,e.other_costs_usd,e.net_profit_usd,e.capital_committed_usd,e.duration_seconds,e.annualized_return,e.evidence_grade,e.assumptions,e.source_observation_ids,s.outcome AS simulation_outcome,s.fork_block,s.gas_used FROM economic_estimates e LEFT JOIN LATERAL (SELECT outcome,fork_block,gas_used FROM simulation_results WHERE run_id=e.run_id AND suite='beefy' AND chain_key=e.chain_key ORDER BY observed_at DESC LIMIT 1) s ON true WHERE (e.chain_key=COALESCE((SELECT value FROM system_settings WHERE key='active_chain'),'polygon') OR (COALESCE((SELECT value FROM system_settings WHERE key='active_chain'),'polygon')='ethereum' AND e.chain_key='beefy')) ORDER BY e.observed_at DESC LIMIT 20");
  return json({ok:true,estimates:rows,active_network:'Neon system_settings.active_chain',rule:'Only estimates for the active research network are returned. No estimate is treated as realized PnL. Partial upper-bound estimates exclude costs stated in their assumptions.'});
 } catch(e) { return errorResponse(e); }
}