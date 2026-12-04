# Research system specification

## Objective
Build a reproducible, evidence-first DeFi capital intelligence system. It discovers candidate protocols and products, measures chain and execution conditions, simulates strategy actions on isolated forks, and eventually estimates net expected return. It must be allowed to recommend NO ACTION when evidence is weak or economics are negative.

## Research principles
1. Separate observed, derived, assumed, and unavailable values. Never silently convert missing data to zero.
2. Preserve raw evidence with retrieval timestamps, source names, hashes, chain IDs, block numbers, and contract addresses wherever available.
3. Keep observations append-only. Corrections create new observations; they do not overwrite historical evidence.
4. Make each research run reproducible using a run UUID, source/config fingerprint, source payload hashes, commit SHA, fork block, and test output artifact.
5. A passing fork test proves only that the simulated call passed under that fork state and test setup. It does not prove a live opportunity or profitability.
6. Protocol TVL is not pool depth, executable liquidity, exit capacity, or a guarantee that a trade can be routed.
7. Never annualize one observation. Estimate persistence and frequency from repeated, time-separated observations and out-of-sample checks.
8. Never send transactions. Fork tests execute against isolated local state only. No private keys are needed.

## Current implementation in this release
- Neon schema and append-only tables for research runs, RPC observations, protocol observations, simulation results, raw artifacts, historical price observations, and economic estimates.
- Read-only JSON-RPC probes for configured Ethereum, Arbitrum, Base, Optimism, and Polygon endpoints. Polygon (137) is the default active network; Ethereum (1) remains selectable.
- RPC observations include chain ID verification, latest block number/hash/time, gas price, base fee, client version, latency, endpoint hostname, and sanitized errors.
- Beefy public API snapshots: vault metadata, APY and TVL are joined by vault ID; chain-specific records are stored with source payload and hashes.
- DefiLlama protocol directory snapshot across five target chains. This is broad protocol/TVL context, not pool-level liquidity or opportunity proof.
- Chain-aware Beefy harvest Foundry fork tests on the selected network and Liquity V2 liquidation tests on Ethereum only. Polygon never inherits the Ethereum strategy address; full Forge output is persisted to Neon.
- Ethereum Beefy economics use historical WETH pricing from DefiLlama cross-checked against Chainlink ETH/USD at the fork block. Polygon economics independently price the strategy native() reward token and native POL using DefiLlama historical token prices; a known WMATIC fallback is explicitly marked as a single-source wrapped-native assumption.
- HTTP health/status/log/network endpoints, authenticated persistent network switching, and authenticated manual /run. Four independent research clocks run while the service remains active: RPC 2m, adaptive discovery 5–30m, economics 15m, and deep verification 20m.

## Evidence model
- research_runs: run identity, time bounds, code SHA, public config fingerprint, outcome.
- rpc_observations: per-endpoint, per-run chain and execution environment measurements.
- protocol_observations: time-stamped product/protocol catalog records; source payloads are preserved as JSONB and content hashes.
- simulation_results: suite outcome, fork block, gas measurements, revert evidence and structured metrics.
- raw_artifacts: immutable Forge traces, source manifests, run summaries and collector errors with SHA-256 and byte length.
- price_observations: source-specific token prices with source timestamps, block number, confidence, raw payload, and payload hash.
- economic_estimates: gross reward and gas cost in USD, explicit slippage/fee treatment, net-before-overhead estimate, source observation IDs, and assumptions. Beefy estimates carry chain-specific price evidence grades and remain upper bounds because transaction intrinsic gas and outer execution overhead are not yet measured.

## Economic definitions
Net profit (USD) = realized/estimated gross revenue − gas cost − slippage − protocol fees − other execution costs.
Capital efficiency = net profit / (capital committed × elapsed time).
All components require units, token decimals, price source, observation time, and uncertainty. For simulated gas, the Beefy test reports an internal-call gas estimate multiplied by a measured/configured gas price; this excludes transaction intrinsic and outer execution overhead and is not a final transaction cost. Ethereum reward USD uses DefiLlama historical WETH and gas USD uses Chainlink ETH/USD at the fork block. Polygon reward-token USD and native POL gas USD use independent DefiLlama historical token prices where available; only a known WMATIC fallback uses an explicit 1:1 wrapped-native assumption. Price freshness and spread control the evidence grade. The reported net is an optimistic upper bound before missing transaction overhead and other costs.
Reward amounts are token base units until token decimals and a price source are verified. A native/wrapped-token delta must not be treated as USD without a price.
A scenario liquidation under a simulated collateral-price shock is a stress test, not evidence that a liquidation is currently executable.

## Next research stages
### Stage 2 — market and opportunity discovery
Add source adapters for lending markets, liquidations, permissionless harvests, gauges, vaults, incentive campaigns, DEX pools, and intent/auction venues. Each adapter must declare source authority, refresh cadence, chain coverage, data grain, rate limits, and failure behavior. Capture contract/function identifiers and historical snapshots.

### Stage 3 — liquidity and execution intelligence
Collect pool reserves/ticks, token decimals, quote routes, price impact, depth at multiple trade sizes, withdrawal/exit feasibility, gas and calldata estimates. Cross-check independent price/TVL sources. Record the exact block for all on-chain reads.

### Stage 4 — competition and opportunity persistence
Measure competing transaction frequency, unique actors, first-seen/first-executed timing, harvest cadence, opportunity lifetime, and capital crowding. Distinguish low competition from no demand or inadequate liquidity.

### Stage 5 — risk and contract intelligence
Record verification/source status, proxy and implementation addresses, upgrade authority, pause/guardian controls, oracle dependencies, audit evidence, exploit history, depeg and withdrawal risks. Treat unknown as unknown.

### Stage 6 — calibrated economics and allocation
Simulate representative capital sizes and multiple routes. Include gas, intrinsic overhead, priority fees, slippage, protocol fees, failed execution probability, opportunity decay, and capital lockup. Estimate distributions and confidence intervals from repeated observations; validate on later time windows. Rank by risk-adjusted net return per unit capital/time, not advertised APY.

## Acceptance gates
- Database migration is idempotent and the service health check verifies database connectivity.
- Every completed cycle has a run row, source observations, and a run-summary artifact; failures are retained with error evidence.
- RPC chain IDs are checked against the intended network; endpoint secrets are never stored in logs or labels.
- Fork tests are isolated and never broadcast.
- Every numeric economic claim has a source, unit, timestamp/block, and assumptions.
- No opportunity is labelled profitable until all major costs and exit constraints are measured.
- Failed, empty, reverted, stale, and unavailable results remain queryable.

## Implemented engineering layer — on-chain quote and cycle opportunity research

The Polygon opportunity engine now reads verified pool state at a pinned block and searches two-pool cross-venue and three-pool triangular cycles. It supports factory-verified constant-product V2 venues, Uniswap V3 QuoterV2, and QuickSwap V3 Algebra Quoter reads; unsupported pool families are deliberately skipped. Input sizes start at USD 0.50 and use integer token base units. Net estimates deduct estimated gas, transaction intrinsic gas, a gas margin, and an uncertainty reserve. GoPlus public token-security screening is recorded per token. Each result is appended as a `cycle-arbitrage` observation with its block, route, quote method, costs, security evidence and execution blockers.

A positive result is an **indicative lead**, not a profit claim or a permission to trade. It is not promoted to execution-eligible until exact router calldata, transfer-tax behaviour, wallet balances/allowances, a full end-to-end fork simulation, fresh quote validation, and MEV/inclusion costs are verified. The worker has no signing key and performs no live transaction submission. Public RPC fallback means the scanner can operate without the user sourcing provider credentials; public endpoints may rate-limit, so failures are retained as unavailable rather than replaced with invented values.
## Independent low-capital market coverage

Discovery now combines two GeckoTerminal pages with the first keyless DexPaprika pool-search page, then corroborates addresses and market metrics through DexScreener and verifies Polygon bytecode/factory before quoting. The low-capital lane uses $500 TVL, $250 24-hour volume and 10 transactions as discovery floors; the higher $50k/$100k/100 activity classification remains separate. The first DexPaprika page is keyless but may lag by up to 60 seconds, so it is used to expand the candidate universe, not as a substitute for pinned-block on-chain quotes. The opportunity scan defaults to 120 seconds, 60 pools and 180 cycles. LI.FI reference quotes now use $0.50 by default and cache by notional.

### Worker uptime

A GitHub Actions keepalive workflow pings the Render `/health` endpoint every five minutes to prevent the Free web service's 15-minute idle spin-down. This is an uptime mitigation, not an always-on guarantee: Render can restart free instances, and the workspace's 750 monthly free instance hours are shared across its free services. The worker is designed to resume from Neon-backed state after restart.


## Advanced research workflow

The advanced research layer runs as an independent 15-minute research clock and during full cycles. It uses the existing append-only protocol observation and artifact stores. Sources are labelled by provider and chain; every source result includes retrieval context and explicit interpretation limits.

### 0x route-price observations
0x Swap API v2 is used in read-only price mode on Base and Polygon. The collector samples configured USDC/native wrapped-token pairs, records request latency, returned amounts, gas fields, route fills and issues, and does not request a signature or broadcast a transaction. A missing API key is a recorded configuration state, not silently treated as a zero quote.

### Base market and lending infrastructure
Base has an independent GeckoTerminal discovery pass, bounded DexScreener corroboration and on-chain pool bytecode verification. Morpho Blue at 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb and current Blue Bundles V1 at 0x4D28D900e381eCE4B351302f1Abe588496793A2b are checked by chain ID and bytecode. The Bundles architecture is assessed according to its documented fixed, caller-position-scoped entrypoints. No deprecated Bundler3 or legacy adapter is part of this system.

### Rewards evidence
Merkl API v4 live opportunities and attached campaigns are sampled on Base and Polygon. Both opportunity and campaign records are persisted separately, including reward/target token addresses, raw budget, configured APR settings, chain IDs and duration where supplied. Provider APR and TVL are retained as observations only, with raw APR units preserved until verified. Net return requires separate evidence for eligibility, incremental capital, reward-token depth, price impact, claim costs, dilution, time-to-claim and exit costs. A reward campaign is never automatically classified as profitable.

### Solver infrastructure evidence
The worker samples RPC block-number round-trip latency five times on Base and Polygon and persists p50/p95, endpoint class, block spread and failures. These measurements are not solver-grade latency. Order-flow access, websocket freshness, private relay response, simulation throughput, inclusion competitiveness and uptime remain unmeasured. Solver participation stays disabled until those dimensions are separately established.

### Scope boundary
KRATOS measures native asset and USD-equivalent research economics. Fiat/mobile-money settlement is outside the system. All collectors are read-only; no live transaction submission, wallet key, allowance or signature is used.


### Morpho Blue market state on Base
The current Morpho Read API is used instead of the legacy GraphQL endpoint. The collector lists Base Blue markets and samples a bounded number of markets, then reads state, liquidity and historical APY averages. It preserves raw integer amounts, token decimals/prices, utilization, LLTV and fee fields. Supply/borrow APY values are historical window averages (for example 24h and 7d), not instantaneous rates, and exclude Merkl rewards. No API action endpoint or transaction builder is called.


### Morpho market quality controls
The market collector prioritizes the documented Base cbBTC/USDC market alongside a bounded sample of listed markets. It reads loan and collateral token metadata, verifies token metadata where exposed, compares Morpho's last indexed block with the Base RPC head, and flags zero supply, supply-value outliers, low immediate liquidity, near-full utilization, missing APY history and stale indexer state. These flags are evidence-quality and liquidity warnings, not a token audit. No sampled market is automatically promoted to execution.

Campaign reward budgets are scaled using the reward token's decimals and valued only when Merkl supplies a token price. The resulting USD figure is labelled an indicative budget valuation, not expected earnings. Points rewards without a market price remain unpriced; reward-token chain and distribution chain are retained to expose cross-chain claim/settlement requirements.


### Storage and artifact retention
Full Beefy and DefiLlama catalog discovery runs on a six-hour baseline with a 900 MB database soft limit. Above that limit, full catalog writes are deferred while smaller market and advanced research tracks continue. Polygon market discovery runs independently every 30 minutes; Base pool discovery runs hourly; 0x, Morpho and reward intelligence retain a 15-minute cadence. Raw artifacts are content-addressed and run associations are preserved in `raw_artifact_refs`, preventing repeated identical snapshots from consuming new storage. This migration does not delete historical artifacts.


## Global capital intelligence expansion
- Discovery-first registry: 22 EVM candidates with configured/public RPC endpoints and chain-ID validation, plus eight separately labelled non-EVM candidates. Candidate registration does not imply measured support.
- Gas intelligence: chain-specific gas price, base fee, priority fee, block and latency observations; operation-level gas-unit benchmark estimates in native and USD units when price data exists. L2 data-publication costs remain explicitly excluded unless separately measured. Benchmarks are not contract-specific execution quotes.
- Capital universe: DefiLlama protocol-directory classification across ten sectors and the registered EVM chain set. Sector classification is heuristic; TVL remains discovery context, not executable liquidity or net yield.
- Allocation ledger: displays only existing economic estimates with measured net values. It does not rank a sector as investable when comparable cost, risk and persistence evidence is missing.
- Storage constraint: no database or new table is introduced. Raw artifact writes are bounded and content-deduplicated; protocol snapshots with identical source/product/payload are suppressed for 24 hours. Atlas reads raw_artifacts directly rather than depending on the unavailable raw_artifact_refs table.
- All collectors remain read-only. No signing keys, wallet actions or live transaction submissions are introduced.
