import { db, json, errorResponse } from '@/lib/db';
import { getLiveGasSnapshot } from '@/lib/gas';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET(){
 try{
  const [stored,live]=await Promise.all([
   db().unsafe("SELECT DISTINCT ON (chain_key) chain_key,status,payload,observed_at FROM protocol_observations WHERE source='gas-intelligence' AND product_id='operation-benchmarks' ORDER BY chain_key,observed_at DESC"),
   Promise.all(['polygon','ethereum'].map(getLiveGasSnapshot))
  ]);
  const chains=live.map((snapshot:any)=>{
   const prior=stored.find((r:any)=>r.chain_key===snapshot.chain);
   const priorBenchmarks=prior?.payload?.benchmarks||{};
   const benchmarks=Object.entries(priorBenchmarks).map(([operation,v]:[string,any])=>{
    const units=Number(v?.gas_units_assumption);
    const costNative=Number.isFinite(units)&&snapshot.gasPriceWei?(units*Number(BigInt(snapshot.gasPriceWei))/1e18):null;
    const costUsd=costNative!==null&&snapshot.nativePriceUsd!==null?costNative*snapshot.nativePriceUsd:null;
    return {operation,gasUnits:units,costNative,costUsd,l1DataFeeIncluded:false,transactionSpecific:false};
   });
   return {chain:snapshot.chain,status:snapshot.status,chainId:snapshot.chainId,nativeSymbol:snapshot.nativeSymbol,gasPriceWei:snapshot.gasPriceWei,gasPriceGwei:snapshot.gasPriceGwei,nativePriceUsd:snapshot.nativePriceUsd,endpointHost:snapshot.rpcSource,priceSource:snapshot.priceSource,observedAt:snapshot.observedAt,error:snapshot.error,benchmarks,storedBenchmarkAt:prior?.observed_at||null};
  });
  return json({ok:true,generatedAt:new Date().toISOString(),chains,coverage:{evmChains:chains.filter((c:any)=>c.status==='live').length,nonEvmMetrics:'not yet measured'},policy:{maxGasGwei:300,gasPriceSource:'live eth_gasPrice RPC',nativePriceSource:'CoinGecko public price endpoint',gasCostFormula:'gas units × live gas price × native-token USD price',executionGasEstimate:'transaction calldata simulation required; benchmark rows are not execution estimates'},interpretation:'Live gas price and native-token price are refreshed per request. Benchmarks are indicative only. Polygon PoS has no rollup L1 data fee; other networks require chain-specific fee adapters before their costs can be called complete.'});
 }catch(e){return errorResponse(e);}
}
