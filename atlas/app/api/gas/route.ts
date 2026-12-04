import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(){
 try{
  const rows=await db().unsafe("SELECT DISTINCT ON (chain_key) chain_key,status,payload,observed_at FROM protocol_observations WHERE source='gas-intelligence' AND product_id='operation-benchmarks' ORDER BY chain_key,observed_at DESC");
  const chains=rows.map((r:any)=>({chain:r.chain_key,status:r.status,observedAt:r.observed_at,chainId:r.payload?.chain_id,nativeSymbol:r.payload?.native_symbol,gasPriceWei:r.payload?.gas_price_wei,baseFeeWei:r.payload?.base_fee_wei,priorityFeeWei:r.payload?.priority_fee_wei,nativePriceUsd:r.payload?.native_price_usd,endpointHost:r.payload?.endpoint_host,benchmarks:Object.entries(r.payload?.benchmarks||{}).map(([operation,v]:[string,any])=>({operation,gasUnits:v.gas_units_assumption,costNative:v.cost_native,costUsd:v.cost_usd,l1DataFeeIncluded:v.l1_data_fee_included}))}));
  return json({ok:true,generatedAt:new Date().toISOString(),chains:[...chains.values()].sort((a,b)=>a.chain.localeCompare(b.chain)),coverage:{evmChains:chains.size,nonEvmMetrics:'not yet measured'},interpretation:'Benchmarks are indicative gas-unit estimates, not transaction-specific simulations. Rollup L1 data fees are excluded.'});
 }catch(e){return errorResponse(e);}
}
