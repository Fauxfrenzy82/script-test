export type GasSnapshot = {
  chain: string;
  chainId: number;
  nativeSymbol: string;
  gasPriceWei: string | null;
  gasPriceGwei: number | null;
  nativePriceUsd: number | null;
  observedAt: string;
  rpcSource: string;
  priceSource: string | null;
  status: 'live' | 'partial' | 'unavailable';
  error?: string;
};

const NETWORKS: Record<string, { chainId: number; symbol: string; coingeckoId: string; rpcEnv: string; rpcFallback: string }> = {
  polygon: { chainId: 137, symbol: 'POL', coingeckoId: 'polygon-ecosystem-token', rpcEnv: 'POLYGON_RPC_URL', rpcFallback: 'https://polygon-bor-rpc.publicnode.com' },
  ethereum: { chainId: 1, symbol: 'ETH', coingeckoId: 'ethereum', rpcEnv: 'ETHEREUM_RPC_URL', rpcFallback: 'https://cloudflare-eth.com' },
};

const asFinite = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};

async function rpcCall(url: string, method: string, params: unknown[] = []) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }),
    cache: 'no-store',
    signal: AbortSignal.timeout(5000),
  });
  if (!response.ok) throw new Error('RPC HTTP ' + response.status);
  const body = await response.json();
  if (body.error || body.result == null) throw new Error(body.error?.message || 'RPC returned no result');
  return body.result as string;
}

export async function getLiveGasSnapshot(chain: string): Promise<GasSnapshot> {
  const key = chain.toLowerCase();
  const config = NETWORKS[key];
  if (!config) {
    return { chain: key, chainId: 0, nativeSymbol: '—', gasPriceWei: null, gasPriceGwei: null, nativePriceUsd: null, observedAt: new Date().toISOString(), rpcSource: 'unsupported', priceSource: null, status: 'unavailable', error: 'Unsupported EVM network' };
  }

  const configuredRpc = process.env[config.rpcEnv];
  const rpcCandidates = [...new Set([configuredRpc, config.rpcFallback].filter(Boolean))] as string[];
  let rpcSource = 'unavailable';
  let gasPriceWei: string | null = null;
  let rpcError: string | undefined;
  for (const candidate of rpcCandidates) {
    try {
      gasPriceWei = await rpcCall(candidate, 'eth_gasPrice');
      rpcSource = candidate.split('://')[1]?.split('/')[0] || candidate;
      break;
    } catch (error) {
      rpcError = error instanceof Error ? error.message : 'RPC gas read failed';
    }
  }

  let nativePriceUsd: number | null = null;
  let priceSource: string | null = null;
  let priceError: string | undefined;
  try {
    const url = 'https://api.coingecko.com/api/v3/simple/price?ids=' + encodeURIComponent(config.coingeckoId) + '&vs_currencies=usd';
    const response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error('CoinGecko HTTP ' + response.status);
    const body = await response.json();
    nativePriceUsd = asFinite(body?.[config.coingeckoId]?.usd);
    if (nativePriceUsd === null || nativePriceUsd <= 0) throw new Error('CoinGecko native-token USD price unavailable');
    priceSource = 'CoinGecko public simple-price endpoint';
  } catch (error) {
    priceError = error instanceof Error ? error.message : 'CoinGecko price read failed';
  }
  if (nativePriceUsd === null) {
    try {
      const coin = 'coingecko:' + config.coingeckoId;
      const response = await fetch('https://coins.llama.fi/prices/current/' + encodeURIComponent(coin), { cache: 'no-store', signal: AbortSignal.timeout(5000) });
      if (!response.ok) throw new Error('DefiLlama HTTP ' + response.status);
      const body = await response.json();
      nativePriceUsd = asFinite(body?.coins?.[coin]?.price);
      if (nativePriceUsd === null || nativePriceUsd <= 0) throw new Error('DefiLlama native-token USD price unavailable');
      priceSource = 'DefiLlama public price endpoint';
      priceError = undefined;
    } catch (error) {
      priceError = [priceError, error instanceof Error ? error.message : 'DefiLlama price read failed'].filter(Boolean).join('; ');
    }
  }

  const gasPriceGwei = gasPriceWei ? Number(BigInt(gasPriceWei)) / 1e9 : null;
  const status: GasSnapshot['status'] = gasPriceWei !== null && nativePriceUsd !== null ? 'live' : gasPriceWei !== null || nativePriceUsd !== null ? 'partial' : 'unavailable';
  return {
    chain: key,
    chainId: config.chainId,
    nativeSymbol: config.symbol,
    gasPriceWei,
    gasPriceGwei,
    nativePriceUsd,
    observedAt: new Date().toISOString(),
    rpcSource,
    priceSource,
    status,
    error: [rpcError, priceError].filter(Boolean).join('; ') || undefined,
  };
}

export function priceOpportunityGas(payload: Record<string, any>, snapshot: GasSnapshot) {
  const rawUnits = asFinite(payload.gas_units_estimate_with_buffer) ?? asFinite(payload.gas_units_estimate);
  const gasUnits = rawUnits === null ? null : Math.ceil(rawUnits * (payload.gas_units_estimate_with_buffer == null ? 1.25 : 1));
  const grossProfitUsd = asFinite(payload.gross_profit_usd);
  const uncertaintyBufferUsd = asFinite(payload.uncertainty_buffer_usd);
  const gasPriceGwei = snapshot.gasPriceGwei;
  const nativePriceUsd = snapshot.nativePriceUsd;
  const marketObservedAt = payload.market_observation_at ?? payload.observed_at ?? null;
  const marketAgeMs = marketObservedAt ? Math.max(0, Date.now() - new Date(String(marketObservedAt)).getTime()) : null;
  const marketDataFresh = marketAgeMs !== null && Number.isFinite(marketAgeMs) && marketAgeMs <= 15 * 60 * 1000;
  const gasCostNative = gasUnits !== null && snapshot.gasPriceWei
    ? (gasUnits * Number(BigInt(snapshot.gasPriceWei)) / 1e18)
    : null;
  const gasCostUsd = gasCostNative !== null && nativePriceUsd !== null ? gasCostNative * nativePriceUsd : null;
  const netProfitUsd = grossProfitUsd !== null && gasCostUsd !== null && uncertaintyBufferUsd !== null
    ? grossProfitUsd - gasCostUsd - uncertaintyBufferUsd
    : null;
  const validGasQuote = gasPriceGwei !== null && gasPriceGwei > 0;
  const status = !snapshot.gasPriceWei || nativePriceUsd === null
    ? 'gas_data_incomplete'
    : gasUnits === null
      ? 'gas_units_missing'
      : !withinGasCap
        ? 'gas_price_cap_exceeded'
        : !marketDataFresh
          ? 'market_data_stale'
          : grossProfitUsd === null
            ? 'economics_incomplete'
            : uncertaintyBufferUsd === null
            ? 'uncertainty_cost_missing'
            : netProfitUsd !== null && netProfitUsd > 0
          ? 'positive_net_estimate'
          : 'not_profitable_after_gas';
  return {
    gas_units: gasUnits,
    gas_price_wei: snapshot.gasPriceWei,
    gas_price_gwei: gasPriceGwei,
    native_symbol: snapshot.nativeSymbol,
    native_price_usd: nativePriceUsd,
    gas_cost_native: gasCostNative,
    gas_cost_usd: gasCostUsd,
    uncertainty_buffer_usd: uncertaintyBufferUsd,
    gross_profit_usd: grossProfitUsd,
    net_profit_usd: netProfitUsd,
    max_gas_gwei: null,
    within_gas_cap: null,
    gas_price_policy: 'no_fixed_ceiling_net_profitability_only',
    gas_price_source: snapshot.rpcSource,
    native_price_source: snapshot.priceSource,
    gas_observed_at: snapshot.observedAt,
    market_observed_at: marketObservedAt,
    market_age_seconds: marketAgeMs === null ? null : Math.floor(marketAgeMs / 1000),
    market_data_fresh: marketDataFresh,
    gas_units_source: payload.gas_units_estimate_with_buffer != null ? 'stored_buffered_gas_estimate' : 'stored_gas_estimate_plus_25_percent',
    transaction_specific_estimate: false,
    status,
    execution_eligible: false,
    blockers: [
      ...(snapshot.status !== 'live' ? ['Live gas and native-token price are not both available'] : []),
      ...(gasUnits === null ? ['No gas-unit estimate for this opportunity'] : ['Gas units are a route-level estimate, not eth_estimateGas for final transaction calldata']),
      ...(!validGasQuote ? ['Live gas-price quote is missing or invalid'] : []),
      ...(!marketDataFresh ? ['Underlying opportunity quote is missing a timestamp or older than 15 minutes; it cannot be treated as a current opportunity'] : []),
      ...(grossProfitUsd === null ? ['Gross edge is missing; net profit cannot be reconstructed safely'] : []),
      ...(uncertaintyBufferUsd === null ? ['Uncertainty buffer is missing; net profit is not classified'] : []),
      ...(netProfitUsd === null ? ['Net profit cannot be established from complete live gas inputs'] : netProfitUsd <= 0 ? ['Net profit is not positive after live gas and uncertainty buffer'] : []),
      'Exact router calldata simulation, wallet checks and execution authorization remain separate requirements',
    ],
  };
}
