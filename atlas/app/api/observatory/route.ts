import { json } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
async function probe(base:string,path:string) {
 const started=Date.now();
 try {
  const response=await fetch(base.replace(/\/$/,'')+path,{cache:'no-store',signal:AbortSignal.timeout(6500)});
  const body=await response.text(); let parsed:unknown=body.slice(0,1200);
  try { parsed=JSON.parse(body); } catch {}
  return {ok:response.ok,status:response.status,latencyMs:Date.now()-started,body:parsed,checkedAt:new Date().toISOString()};
 } catch(error) { return {ok:false,status:null,latencyMs:Date.now()-started,error:error instanceof Error?error.message:'Probe failed',checkedAt:new Date().toISOString()}; }
}
export async function GET() {
 const base=process.env.RENDER_SERVICE_URL||'https://beefy-ethereum-fork-test.onrender.com';
 const [health,status]=await Promise.all([probe(base,'/health'),probe(base,'/status')]);
 return json({ok:health.ok,service:base,health,processStatus:status,semantics:{health:'HTTP process and database connectivity probe.',processStatus:'In-memory runner state; resets on restart.',researchFreshness:'Derived from durable Neon run records, not this probe.',ping:'A keepalive response is not evidence of worker activity.'}});
}