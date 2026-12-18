import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET() {
  try {
    const sql=db();
    const [summary,observations]=await Promise.all([
      sql.unsafe("SELECT source,chain_key,count(*)::int AS observations,max(observed_at) AS last_observed,count(*) FILTER (WHERE status='error')::int AS errors,count(*) FILTER (WHERE status='blocked_missing_api_key')::int AS awaiting_configuration FROM protocol_observations WHERE source IN ('0x-price','geckoterminal-base','morpho-base-contracts','morpho-blue-market','morpho-polygon-contracts','merkl-opportunity','merkl-campaign','solver-latency') GROUP BY source,chain_key ORDER BY source,chain_key"),
      sql.unsafe("SELECT observation_id,observed_at,source,chain_key,protocol,product_id,contract_address,status,tvl_usd,apy,apr,payload FROM protocol_observations WHERE source IN ('0x-price','geckoterminal-base','morpho-base-contracts','morpho-blue-market','morpho-polygon-contracts','merkl-opportunity','solver-latency') ORDER BY observed_at DESC LIMIT 120")
    ]);
    return json({ok:true,generatedAt:new Date().toISOString(),summary,observations,
      scope:{readOnly:true,fiatSettlement:false,solverParticipation:false,deprecatedBundler3:false}});
  } catch(e) { return errorResponse(e); }
}
