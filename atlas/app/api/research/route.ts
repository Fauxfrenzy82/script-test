import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET() {
 try {
  const rows=await db().unsafe("SELECT r.run_id,r.started_at,r.finished_at,r.status,r.git_sha,r.error_summary,EXTRACT(EPOCH FROM (r.finished_at-r.started_at))::int AS duration_seconds,(SELECT count(*)::int FROM rpc_observations x WHERE x.run_id=r.run_id) AS rpc_count,(SELECT count(*)::int FROM protocol_observations x WHERE x.run_id=r.run_id) AS protocol_rows,(SELECT count(*)::int FROM simulation_results x WHERE x.run_id=r.run_id) AS simulation_count,(SELECT count(*)::int FROM raw_artifacts x WHERE x.run_id=r.run_id) AS artifact_count FROM research_runs r WHERE r.config_public->>'ACTIVE_CHAIN'='polygon' ORDER BY r.started_at DESC LIMIT 30");
  return json({ok:true,scope:{chain:'polygon',chainId:137},runs:rows});
 } catch(e) { return errorResponse(e); }
}