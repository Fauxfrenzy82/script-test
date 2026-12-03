import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(){
 try{
  const sql=db();
  const [summary,pools,errors,quotes]=await Promise.all([
   sql.unsafe("WITH latest AS (SELECT run_id FROM protocol_observations WHERE source IN ('geckoterminal','dexscreener','dexpaprika') AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1) SELECT count(DISTINCT product_id)::int AS observed,count(DISTINCT product_id) FILTER(WHERE status='candidate')::int AS candidates,max(observed_at) AS latest,max(source) AS source FROM protocol_observations WHERE source IN ('geckoterminal','dexscreener','dexpaprika') AND chain_key='polygon' AND run_id=(SELECT run_id FROM latest)"),
   sql.unsafe("SELECT p.product_id,p.source,p.protocol,p.status,p.tvl_usd,p.payload->>'pool_name' AS pool_name,p.payload->'cross_source'->>'corroborated' AS cross_source_corroborated,p.payload->'contract_verification'->>'status' AS contract_verification,(p.payload->>'volume_usd_24h')::numeric AS volume_24h_usd,(p.payload->'transactions_24h'->>'total')::numeric AS transactions_24h,q.route_quote,p.observed_at FROM protocol_observations p LEFT JOIN LATERAL (SELECT payload->'route_quote' AS route_quote FROM protocol_observations q WHERE q.source='lifi-quote' AND q.chain_key='polygon' AND q.product_id=p.product_id ORDER BY q.observed_at DESC LIMIT 1) q ON TRUE WHERE p.source IN ('geckoterminal','dexscreener','dexpaprika') AND p.chain_key='polygon' AND p.run_id=(SELECT run_id FROM protocol_observations WHERE source IN ('geckoterminal','dexscreener','dexpaprika') AND chain_key='polygon' ORDER BY observed_at DESC LIMIT 1) ORDER BY (status='candidate') DESC,tvl_usd DESC NULLS LAST LIMIT 100"),
   sql.unsafe("SELECT COALESCE(sum(jsonb_array_length(COALESCE(a.content_text::jsonb->'errors','[]'::jsonb))+jsonb_array_length(COALESCE(a.content_text::jsonb->'geckoterminal_errors','[]'::jsonb))),0)::int AS source_errors FROM raw_artifact_refs r JOIN raw_artifacts a ON a.artifact_id=r.artifact_id WHERE r.artifact_type='market_discovery_summary' AND r.observed_at>now()-interval '24 hours'"),
   sql.unsafe("SELECT count(*) FILTER(WHERE status='quoted')::int AS quoted,max(observed_at) AS latest_quote FROM protocol_observations WHERE source='lifi-quote' AND chain_key='polygon' AND observed_at>now()-interval '24 hours'")
  ]);
  return json({ok:true,summary:{observed:summary[0]?.observed||0,candidates:summary[0]?.candidates||0,latest:summary[0]?.latest||null,source:summary[0]?.source||null,source_errors:errors[0]?.source_errors||0,quoted:quotes[0]?.quoted||0,latest_quote:quotes[0]?.latest_quote||null},pools});
 }catch(e){return errorResponse(e);}
}
