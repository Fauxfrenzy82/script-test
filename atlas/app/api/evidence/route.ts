import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(request:Request) {
 try {
  const id=new URL(request.url).searchParams.get('id');
  if(id&&/^\d+$/.test(id)) {
   const rows=await db().unsafe("SELECT a.artifact_id,a.run_id,a.observed_at,a.artifact_type,a.artifact_name,a.content_sha256,a.byte_length,a.content_text FROM raw_artifacts a JOIN research_runs r ON r.run_id=a.run_id WHERE a.artifact_id="+id+" AND r.config_public->>'ACTIVE_CHAIN'='polygon' ORDER BY a.observed_at DESC LIMIT 1");
   return rows[0]?json({ok:true,artifact:rows[0]}):json({ok:false,error:'Artifact not found'},404);
  }
  const rows=await db().unsafe("SELECT a.artifact_id,a.run_id,a.observed_at,a.artifact_type,a.artifact_name,a.content_sha256,a.byte_length FROM raw_artifacts a JOIN research_runs r ON r.run_id=a.run_id WHERE r.config_public->>'ACTIVE_CHAIN'='polygon' ORDER BY a.observed_at DESC LIMIT 60");
  return json({ok:true,artifacts:rows});
 } catch(e) { return errorResponse(e); }
}