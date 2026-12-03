import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET(){
 try{
  const sql=db();
  const [scan,leads,history]=await Promise.all([
   sql.unsafe(`SELECT r.run_id,r.observed_at,a.content_text::jsonb AS summary
    FROM raw_artifact_refs r JOIN raw_artifacts a ON a.artifact_id=r.artifact_id
    WHERE r.artifact_type='opportunity_scan_summary'
    ORDER BY r.observed_at DESC LIMIT 1`),
   sql.unsafe(`SELECT product_id,status,protocol,payload,observed_at
    FROM protocol_observations
    WHERE source='cycle-arbitrage'
      AND run_id=(SELECT r.run_id FROM raw_artifact_refs r
        WHERE r.artifact_type='opportunity_scan_summary'
        ORDER BY r.observed_at DESC LIMIT 1)
    ORDER BY (payload->>'net_profit_estimate_usd')::numeric DESC
    LIMIT 100`),
   sql.unsafe(`SELECT count(DISTINCT run_id)::int AS scans,
      count(*) FILTER(WHERE (payload->>'net_profit_estimate_usd')::numeric>0)::int AS positive_estimates,
      max(observed_at) AS latest
    FROM protocol_observations
    WHERE source='cycle-arbitrage' AND observed_at>now()-interval '24 hours'`)
  ]);
  const latest=scan[0]||null;
  return json({ok:true,summary:latest?.summary||null,run_id:latest?.run_id||null,
    scanned_at:latest?.observed_at||null,leads,history:history[0]||{scans:0,positive_estimates:0,latest:null}});
 }catch(e){return errorResponse(e);}
}
