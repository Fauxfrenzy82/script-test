import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(request:Request) {
 try {
  const id=new URL(request.url).searchParams.get('id');
  if(id&&/^\d+$/.test(id)) {
   const rows=await db().unsafe("SELECT artifact_id,run_id,observed_at,artifact_type,artifact_name,content_sha256,byte_length,content_text FROM raw_artifacts WHERE artifact_id="+id+" LIMIT 1");
   return rows[0]?json({ok:true,artifact:rows[0]}):json({ok:false,error:'Artifact not found'},404);
  }
  const rows=await db().unsafe("SELECT artifact_id,run_id,observed_at,artifact_type,artifact_name,content_sha256,byte_length FROM raw_artifacts ORDER BY observed_at DESC LIMIT 60");
  return json({ok:true,artifacts:rows});
 } catch(e) { return errorResponse(e); }
}