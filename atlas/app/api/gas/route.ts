import { json } from '@/lib/db';
import { getLiveGasSnapshot } from '@/lib/gas';
export const dynamic='force-dynamic';
export const runtime='nodejs';

export async function GET(){
 try{
  const snapshot=await getLiveGasSnapshot('polygon');
  const chains=[{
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
  }];
  return json({
   ok:true,
   generatedAt:new Date().toISOString(),
   chains,
   coverage:{evmChains:chains.filter((c:any)=>c.status==='live').length,scope:'Polygon PoS only'},
   policy:{
    maxGasGwei:300,
    gasPriceSource:'live eth_gasPrice RPC with configured/public fallback',
    nativePriceSource:'CoinGecko with DefiLlama fallback',
    gasCostFormula:'gas units × live gas price × native-token USD price',
    executionGasEstimate:'transaction calldata simulation required; route benchmarks are not execution estimates'
   },
   interpretation:'Live Polygon gas and native-token prices are read independently of the research database. Liquidation execution is hard-capped at 300 Gwei; discovery and research continue above that ceiling.'
  });
 }catch(e){
  console.error('[kratos-gas]',e instanceof Error?e.message:'unknown gas read error');
  return json({ok:false,error:'Live gas data temporarily unavailable'},503);
 }
}
