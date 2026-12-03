# KRATOS research worker

The Render service runs six independent research clocks and writes append-only, UUID-linked evidence to Neon. It performs read-only RPC/catalogue collection and isolated Foundry fork simulations. It does not broadcast transactions.

## Network selection

- `ACTIVE_CHAIN=polygon` is the default. The supported alternatives are `polygon` (chain ID 137) and `ethereum` (chain ID 1).
- The active network is persisted in Neon (`system_settings.active_chain`) and survives worker restarts.
- Switch the active network with authenticated `POST /network`, JSON body `{"chain":"polygon"}` or `{"chain":"ethereum"}`. The endpoint requires `Authorization: Bearer <CONTROL_TOKEN>`.
- `GET /network` reports the active network, chain ID, RPC readiness, and strategy readiness.
- Each scheduled operation captures the active network when it starts. A switch does not change an in-flight fork test.
- Evidence remains multi-chain and historical records are never deleted by a switch. Every run records its selected chain in `config_public`; simulation and economics rows carry the actual chain key and chain ID.

### RPC and Beefy configuration

- `POLYGON_RPC_URL`: Polygon RPC (chain ID 137); used by default when Polygon is active.
- `MAINNET_RPC_URL`: Ethereum RPC (chain ID 1), used by the Ethereum fork suite.
- `BEEFY_RPC_URL_POLYGON`: optional dedicated Polygon Beefy RPC; otherwise `POLYGON_RPC_URL` is used.
- `BEEFY_RPC_URL_ETHEREUM`: optional dedicated Ethereum Beefy RPC; otherwise legacy `BEEFY_RPC_URL` or `MAINNET_RPC_URL` is used.
- `BEEFY_STRATEGY_POLYGON`: optional explicit Polygon strategy override. Without it, the worker selects an active Polygon Beefy vault by highest reported TVL and resolves the vault's `strategy()` on the fork. Set optional `BEEFY_VAULT_ID_POLYGON` to pin a particular vault. This selection is a verification target, not a profitability ranking.
- `BEEFY_STRATEGY_ETHEREUM`: optional Ethereum strategy override; legacy `BEEFY_STRATEGY` remains supported for Ethereum only.
- The worker never reuses an Ethereum strategy address on Polygon. It stores the selected vault, selection rule, TVL/APY snapshot, and resolved strategy as evidence. If no active Polygon vault qualifies, it records `passed_no_candidate` rather than reporting a worker failure or inventing a target.
- Beefy catalogue collection preserves all supported chains. The selected network controls the fork test and its economics.
- Liquity V2 verification remains Ethereum-specific and is explicitly skipped while Polygon is active.

## Research schedule

- RPC sampling: every 120 seconds (2 minutes).
- Discovery: initially every 600 seconds (10 minutes); adapts to 5 minutes after catalogue changes and 30 minutes when stable.
- Economic valuation: every 900 seconds (15 minutes), only for fresh successful simulation evidence.
- Deep Foundry verification: every 1200 seconds (20 minutes), three times per hour.
- Pool opportunity scan: every 300 seconds (5 minutes), independent of the catalogue and display clocks.

The dashboard's 20-second refresh is a separate display clock, not a research schedule.

## Economic valuation

- Ethereum: historical WETH pricing from DefiLlama cross-checked against Chainlink ETH/USD at the fork block.
- Polygon: historical POL pricing from DefiLlama's `coingecko:polygon-ecosystem-token` asset ID is cross-checked against the actual strategy `native()` reward-token contract price when available. Only the known WMATIC contract may fall back to an explicitly recorded 1:1 wrapped-native assumption.
- All estimates exclude transaction intrinsic gas and outer execution overhead until measured. A net estimate is an upper bound, not realized PnL.

## Data collection

Neon stores RPC observations, protocol catalogue observations, fork simulation results, immutable source/Forge artifacts, historical price observations, and economic estimates. Beefy API and DefiLlama protocol-directory snapshots remain broad discovery inputs. The discovery clock also samples GeckoTerminal's public Polygon trending and top-pool endpoints, storing pool contracts, reserve liquidity, 24h volume and transaction activity. Protocol TVL is not pool liquidity, quote depth, or executable capital capacity. A screened pool is only a research lead, never a profitability claim.

## Endpoints

- `GET /ping`: lightweight keepalive; does not query Neon.
- `GET /health`: verifies database connectivity.
- `GET /status`: worker state, selected network, and schedule.
- `GET /network`: active network and configuration readiness.
- `GET /logs`: recent worker logs.
- `POST /network`: authenticated persistent network switch.
- `POST /run`: authenticated manual full research cycle.

## Local checks

```bash
python3 -m py_compile runner.py research_store.py collectors.py
python3 -m unittest discover -s tests -v
forge build
forge test --match-path test/BeefyHarvest.t.sol -vvvv
forge test --match-path test/LiquityLiquidate.t.sol -vvvv
```

See `RESEARCH_SPEC.md` for research standards, measurement model, limitations, and roadmap.

## Polygon market discovery

- Public source: GeckoTerminal API v2, `/networks/polygon/trending_pools` and `/networks/polygon/pools`.
- Pool rows are persisted as `source=geckoterminal`, `chain_key=polygon`, with the pool address as identity and contract address.
- Default screen: reserve at least USD 50,000, 24-hour volume at least USD 100,000, and at least 100 24-hour transactions.
- Thresholds can be configured using `POOL_MIN_TVL_USD`, `POOL_MIN_VOLUME_24H_USD`, and `POOL_MIN_TRANSACTIONS_24H`.
- Passing the screen does not prove executable depth, route availability, gas-adjusted profit, MEV resistance, or a trade opportunity.

### Candidate verification

- Top screened Polygon pools (bounded by `POOL_MAX_CONTRACT_VERIFICATIONS`, default 12) are checked against the configured Polygon RPC: chain ID must be 137 and the pool address must return non-empty bytecode. The bytecode SHA-256 is retained.
- All discovered pool addresses are cross-checked against the independent public DexScreener pair endpoint. Market liquidity is considered corroborated only when the second source returns a pair, non-zero liquidity and volume, and (when both sources report liquidity) the relative liquidity difference is at most 50%.
- Neither code verification nor two-source market corroboration proves token safety, route execution, or profitability.

### Route-reference quotes

- The quote layer uses LI.FI's public same-chain Polygon quote endpoint. It considers only the highest-liquidity candidates that have Polygon pool bytecode verification and independent DexScreener corroboration.
- Default maximum: 10 quotes per run, USD 50 input notional, 6-hour cache. This stays below LI.FI's unauthenticated quote allowance (75 requests per 2-hour window) under normal scheduling.
- Set `POOL_QUOTE_MAX_CANDIDATES`, `POOL_QUOTE_NOTIONAL_USD`, `LIFI_QUOTE_TTL_HOURS`, and `MARKET_QUOTE_INTERVAL_SECONDS` to tune it. Optional `LIFI_API_KEY` raises provider rate limits.
- LI.FI returns a best-available aggregator route for the token pair. It is not a quote isolated to the discovered pool, and it is not an arbitrage profit estimate or a transaction broadcast.

### Rate-limit fallback

- GeckoTerminal is limited to one primary top-pools request per discovery cycle.
- If GeckoTerminal returns no pool data (including HTTP 429), KRATOS refreshes the last-known pool addresses through the independent DexScreener API, stores those observations under `source=dexscreener`, and marks the result as a fallback refresh rather than a complete new-pool discovery pass.
- The Atlas Markets API reads the latest run from either source and shows the actual source beside each pool.

### Pool-specific quotes and micro-capital route analysis

- The opportunity clock reads only pools that passed independent source corroboration and on-chain bytecode checks.
- The current adapter set is deliberately narrow: standard QuickSwap V2 constant-product pools and Uniswap V3 QuoterV2 pools on Polygon. Other pool types are recorded as unsupported until their deployed ABI and fee model are verified; they are never guessed.
- V2 quotes use live `getReserves()`, on-chain `token0()/token1()`, and the 0.30% fee model. Uniswap V3 quotes use the Polygon QuoterV2 deployment through `eth_call`; token decimals and pool fee are read on-chain.
- Each supported pool is quoted in both directions at USD 0.50, 1, 2, 5, 10, 20 and 50 notionals. Two-pool round trips are compared where two supported pools share the same token pair.
- The round-trip model subtracts estimated gas, a 25% gas headroom and a 5 bps MEV haircut. It is a research estimate only: no atomic executor, fork simulation, transaction calldata, approval or wallet signature is included.
- The engine uses the configured Polygon RPC if available, then falls back to public Polygon RPC endpoints. It validates chain ID 137 before reading state. No API key is required for this layer.
- Results are appended as `pool-quote` and `pool-arbitrage` observations and exposed in Atlas. A positive estimate is a candidate for fork simulation, not a trade-ready or guaranteed return.
- `OPPORTUNITY_SCAN_INTERVAL_SECONDS` defaults to 300; `POOL_ENGINE_MAX_POOLS` defaults to 12.
