import { db, json, errorResponse } from '@/lib/db';
export const dynamic='force-dynamic'; export const runtime='nodejs';
export async function GET(){
 try{
  const rows=await db().unsafe("SELECT DISTINCT ON (chain_key,product_id) chain_key,product_id,status,payload,observed_at FROM protocol_observations WHERE source='gas-intelligence' ORDER BY chain_key,product_id,observed_at DESC");
  const chains=new Map<string,any>();
  for(const r of rows){if(!chains.has(r.chain_key))chains.set(r.chain_key,{chain:r.chain_key,benchmarks:[],status:r.status,observedAt:r.observed_at,chainId:r.payload?.chain_id,nativeSymbol:r.payload?.native_symbol,gasPriceWei:r.payload?.gas_price_wei,baseFeeWei:r.payload?.base_fee_wei,nativePriceUsd:r.payload?.native_price_usd,endpointHost:r.payload?.endpoint_host});chains.get(r.chain_key).benchmarks.push({operation:r.product_id,gasUnits:r.payload?.gas_units_assumption,costNative:r.payload?.cost_native,costUsd:r.payload?.cost_usd,l1DataFeeIncluded:r.payload?.l1_data_fee_included});}
  return json({ok:true,generatedAt:new Date().toISOString(),chains:[...chains.values()].sort((a,b)=>a.chain.localeCompare(b.chain)),coverage:{evmChains:chains.size,nonEvmMetrics:'not yet measured'},interpretation:'Benchmarks are indicative gas-unit estimates, not transaction-specific simulations. Rollup L1 data fees are excluded.'});
 }catch(e){return errorResponse(e);}
}
