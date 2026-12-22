import { json } from '@/lib/db';
import { getLiveGasSnapshot } from '@/lib/gas';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET(){
 try{
  const live=await Promise.all(['polygon','ethereum'].map(getLiveGasSnapshot));
  const chains=live.map((snapshot:any)=>({
   chain:snapshot.chain,
   status:snapshot.status,
   chainId:snapshot.chainId,
   nativeSymbol:snapshot.nativeSymbol,
   gasPriceWei:snapshot.gasPriceWei,
   gasPriceGwei:snapshot.gasPriceGwei,
   nativePriceUsd:snapshot.nativePriceUsd,
   endpointHost:snapshot.rpcSource,
   priceSource:snapshot.priceSource,
   observedAt:snapshot.observedAt,
   error:snapshot.error,
   benchmarks:[],
   storedBenchmarkAt:null
  }));
  return json({
   ok:true,
   generatedAt:new Date().toISOString(),
   chains,
   coverage:{evmChains:chains.filter((c:any)=>c.status==='live').length,nonEvmMetrics:'not yet measured'},
   policy:{
    maxGasGwei:300,
    gasPriceSource:'live eth_gasPrice RPC with configured/public fallback',
    nativePriceSource:'CoinGecko with DefiLlama fallback',
    gasCostFormula:'gas units × live gas price × native-token USD price',
    executionGasEstimate:'transaction calldata simulation required; route benchmarks are not execution estimates'
   },
   interpretation:'Live gas and native-token prices are read independently of the research database. Opportunity-specific gas units are repriced in the Opportunities API. Polygon PoS has no rollup L1 data fee; other networks require chain-specific fee adapters before their costs can be called complete.'
  });
 }catch(e){
  console.error('[kratos-gas]',e instanceof Error?e.message:'unknown gas read error');
  return json({ok:false,error:'Live gas data temporarily unavailable'},503);
 }
}
