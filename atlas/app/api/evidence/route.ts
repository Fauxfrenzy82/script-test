import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(request:Request) {
 try {
  const id=new URL(request.url).searchParams.get('id');
  if(id&&/^\d+$/.test(id)) {
   const rows=await db().unsafe("SELECT a.artifact_id,r.run_id,r.observed_at,r.artifact_type,r.artifact_name,a.content_sha256,a.byte_length,a.content_text FROM raw_artifact_refs r JOIN raw_artifacts a ON a.artifact_id=r.artifact_id WHERE a.artifact_id="+id+" ORDER BY r.observed_at DESC LIMIT 1");
   return rows[0]?json({ok:true,artifact:rows[0]}):json({ok:false,error:'Artifact not found'},404);
  }
  const rows=await db().unsafe("SELECT a.artifact_id,r.run_id,r.observed_at,r.artifact_type,r.artifact_name,a.content_sha256,a.byte_length FROM raw_artifact_refs r JOIN raw_artifacts a ON a.artifact_id=r.artifact_id ORDER BY r.observed_at DESC LIMIT 60");
  return json({ok:true,artifacts:rows});
 } catch(e) { return errorResponse(e); }
}