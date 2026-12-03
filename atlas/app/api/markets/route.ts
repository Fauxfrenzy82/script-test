import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(){
 try{
  const sql=db();
  const [summary,pools,errors]=await Promise.all([
   sql.unsafe("WITH latest AS (SELECT run_id FROM protocol_observations WHERE source='geckoterminal' AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1) SELECT count(DISTINCT product_id)::int AS observed,count(DISTINCT product_id) FILTER(WHERE status='candidate')::int AS candidates,max(observed_at) AS latest FROM protocol_observations WHERE source='geckoterminal' AND chain_key='polygon' AND run_id=(SELECT run_id FROM latest)"),
   sql.unsafe("SELECT product_id,protocol,status,tvl_usd,payload->>'pool_name' AS pool_name,payload->'cross_source'->>'corroborated' AS cross_source_corroborated,payload->'contract_verification'->>'status' AS contract_verification,(payload->>'volume_usd_24h')::numeric AS volume_24h_usd,(payload->'transactions_24h'->>'total')::numeric AS transactions_24h,observed_at FROM protocol_observations WHERE source='geckoterminal' AND chain_key='polygon' AND run_id=(SELECT run_id FROM protocol_observations WHERE source='geckoterminal' AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1) ORDER BY (status='candidate') DESC,tvl_usd DESC NULLS LAST LIMIT 100"),
   sql.unsafe("SELECT COALESCE(sum(jsonb_array_length(COALESCE(content_text::jsonb->'errors','[]'::jsonb))),0)::int AS source_errors FROM raw_artifacts WHERE artifact_type='market_discovery_summary' AND observed_at>now()-interval '24 hours'")
  ]);
  return json({ok:true,summary:{observed:summary[0]?.observed||0,candidates:summary[0]?.candidates||0,latest:summary[0]?.latest||null,source_errors:errors[0]?.source_errors||0},pools});
 }catch(e){return errorResponse(e);}
}
