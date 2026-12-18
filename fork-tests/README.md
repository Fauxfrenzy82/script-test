# KRATOS production scope — Polygon / Merkl only

> This section supersedes older multi-chain, Beefy, market-discovery, DEX-arbitrage and capital-universe descriptions below. Those modules and their historical records remain in the repository/database for traceability, but they are not part of the active production pipeline.

The active worker is deliberately narrow, with an independent Polygon Morpho Blue liquidation-discovery lane:

1. Probe Polygon RPC only (chain ID 137), with configured and public keyless RPC fallbacks.
2. Discover live Merkl opportunities and campaign terms on Polygon only.
3. Derive the reward-check wallet from `POLYGON_EXECUTION_PRIVATE_KEY`; if `REWARD_WALLET_ADDRESS` is supplied, require it to match the derived signer address.
4. Query the wallet-specific Merkl Polygon rewards endpoint; validate cumulative amount, claimed amount and Merkle proofs.
5. Price only wallet-specific, proof-confirmed claimable reward deltas. Campaign budgets, APR, protocol TVL and points never count as wallet income.
6. Persist source observations, wallet claim checks, token valuations, raw payloads and run summaries in Neon.\n7. Poll Polygon Morpho Blue markets and borrower positions, then verify accrued debt, collateral, oracle price and LLTV against current on-chain reads. Persist unhealthy candidates as research evidence only; no Morpho liquidation is broadcast by the discovery worker.

**Active production lanes:** Polygon Merkl reward evidence, Polygon Morpho Blue borrower discovery, and a separate read-only Polygon cross-DEX / triangular-cycle opportunity scanner. The opportunity scanner consumes independently corroborated pool observations, validates factory/bytecode and token risk, pins all quotes to one block, and records net estimates plus blockers. It runs every 120 seconds by default. No DEX route is signed or broadcast; live arbitrage remains blocked until an atomic executor is built, fork-tested, independently audited, and explicitly enabled. Cross-chain execution remains disabled.

**Profitability simulation:** every 300 seconds, KRATOS re-reads the wallet's Polygon Merkl claimables, validates the distributor and token contracts, executes an `eth_call` from the reward wallet, estimates gas with a 20% margin, prices reward tokens and POL, calculates net claim value, and persists one row per reward in `rewards.claim_profitability_assessments`. Shared claim gas is allocated proportionally by gross reward value. This is an estimate, not realized profit.

**Safety:** Merkl claim simulation remains explicitly non-broadcasting. Morpho borrower discovery is read-only and verifies health with current on-chain market, position, IRM and oracle reads. No Morpho transaction is signed or broadcast. The dedicated `KRATOS_MORPHO_EXECUTION_ENABLED` flag defaults off; live submission is blocked until seize-exact sizing, compatible executable swap quotes, gas-aware net-profit checks, final simulation, deployment verification and receipt reconciliation are complete. No historical rows are deleted.

**Default cadence:** Polygon RPC every 120 seconds; Merkl reward discovery every 120 seconds; wallet diagnostic every 600 seconds (first run at worker startup); claim profitability simulation every 300 seconds. The dashboard/health service remains independent from the reward scan clock.

---

# KRATOS research worker

The Render service runs four independent research clocks and writes append-only, UUID-linked evidence to Neon. It performs read-only RPC/catalogue collection and isolated Foundry fork simulations. It does not broadcast transactions.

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
python3 -m py_compile runner.py research_store.py collectors.py advanced_research.py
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

## Continuous opportunity engine (new)

- `opportunity_engine.py` performs read-only Polygon pool-state reads at one pinned block. It validates the RPC chain ID, reads `token0()`, `token1()`, ERC-20 decimals and reserves, and supports constant-product V2 pools only where the DEX fee is explicitly known (QuickSwap V2, SushiSwap, and Uniswap V2). Uniswap V3 pools are quoted through the official Polygon QuoterV2 contract, and QuickSwap V3 Algebra pools through QuickSwap's official Algebra Quoter, both using `eth_call`; DEX factory addresses are checked before a pool is admitted. Unknown AMM families and fee models are skipped.
- The scanner builds two-pool cross-venue cycles and three-pool triangular cycles. It tests actual input sizes beginning at USD 0.50 (default ladder: $0.50, $1, $2, $5, $10, $25), using integer base-unit arithmetic.
- Every on-chain read in a scan is pinned to the same block. The quote engine estimates gas per hop, includes transaction intrinsic gas and a 25% gas margin, values POL gas through DefiLlama's public price endpoint, and deducts an additional uncertainty buffer from gross edge.
- Token risk is screened through GoPlus's public Polygon token-security endpoint. Unknown token-security results never pass the screen. This is a risk signal, not an audit or guarantee.
- Results are persisted as `source=cycle-arbitrage`, with route, pools, fees, block, notional, input/output, gross edge, estimated gas, buffer, net estimate, token-security results and explicit execution blockers.
- The opportunity scan runs as an independent scheduler lane every 120 seconds by default (`OPPORTUNITY_SCAN_INTERVAL_SECONDS`); it is not coupled to the slow full research cycle. It uses the configured Polygon RPC when present and falls back to public Polygon RPC endpoints when absent; no user-supplied API key is required.
- A positive estimate is **not execution-ready**. Fee-on-transfer behaviour, exact router calldata, end-to-end fork execution, wallet balance/allowance, transaction inclusion cost and MEV protection remain hard gates. The current worker remains read-only and never requests a signature or broadcasts a transaction.
### Independent discovery and micro-capital defaults

- The discovery layer now combines GeckoTerminal with a second, independent DexPaprika pool index, then cross-checks pool identity/liquidity/activity against DexScreener and verifies bytecode/factory on Polygon. DexPaprika is keyless for its first search page; its free data can lag by up to 60 seconds, so it broadens discovery but never replaces fresh on-chain quotes.
- GeckoTerminal discovery reads two pages by default. The low-capital path independently admits pools from $500 TVL, $250 24-hour volume and 10 transactions; the original $50k/$100k/100 market-screen remains a separate higher-activity classification.
- The quote scan defaults to a 120-second interval, up to 60 pools / 180 cycles, and notional sizes from $0.50 upward. LI.FI reference quotes now default to $0.50 and the cache key includes the notional, so old $50 quotes cannot suppress small-size quotes.

### Worker uptime

A GitHub Actions keepalive workflow pings the Render `/health` endpoint every five minutes to prevent the Free web service's 15-minute idle spin-down. This is an uptime mitigation, not an always-on guarantee: Render can restart free instances, and the workspace's 750 monthly free instance hours are shared across its free services. The worker is designed to resume from Neon-backed state after restart.


## Polygon-first, multi-chain reward discovery

- Polygon remains KRATOS's primary market-scanning and future execution network. Other EVM networks are research-only unless a separate, explicit execution policy is added; the Polygon execution wallet must never be used as a cross-chain wallet by implication.
- Merkl reward discovery now reads its public `/v4/chains` directory and scans every network returned by that directory. The scan falls back to the existing Ethereum, Arbitrum, Base, Optimism and Polygon set if the directory is unavailable. Wallet-specific reward checks use the same discovered chain set. It reads one 100-item page per chain by default to keep unauthenticated public API traffic bounded; `MERKL_REWARD_MAX_PAGES` can raise the per-chain page limit.
- Beefy boost discovery derives additional network names from the public all-vault catalogue, rather than restricting boost collection to the original five-chain shortlist.
- These are public read-only endpoints; no API key, provider account, private RPC URL or new contract is required. Public RPC fallbacks remain chain-ID checked before on-chain data is trusted.
- Reward evidence is classified by source and type: wallet-specific Merkl balances with valid proofs, live campaigns, airdrop/points candidates, Beefy boosts, BIFI staking/fee-share indicators, and protocol-level buyback statistics. Campaign budgets, APY/APR, points and protocol metrics are never counted as wallet-claimable income.
- Only source-confirmed wallet claimables enter the claim-value meter. Gross token value is indicative; exact claim calldata, gas simulation, exit costs and net proceeds must still be established before any execution decision.
- Morpho Blue market research currently uses the public Morpho Read API on Base. The official Morpho contract address directory lists Polygon under Morpho Midnight, but does not establish a Morpho Blue deployment on Polygon; KRATOS must not mislabel Midnight as Blue or fabricate a Polygon Blue market. Morpho Blue remains a Base research source unless an official Blue deployment is verified on another chain.

## Advanced research layer

- Advanced collectors run on full research cycles and every 15 minutes by default. They use the existing append-only Neon protocol-observation and artifact stores.
- 0x Swap API v2 performs read-only route-price sampling for USDC/WETH on Base and USDC/WPOL on Polygon. It records source fills, quoted amounts, gas fields, issues and latency. ZEROX_API_KEY is required; without it the worker records blocked_missing_api_key and continues.
- Base discovery uses GeckoTerminal with DexScreener corroboration and bounded on-chain bytecode verification. One page is read by default to respect provider rate limits; BASE_DISCOVERY_PAGES can be set from 1 to 4.
- Morpho Base checks verify Morpho Blue at 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb and current Blue Bundles V1 at 0x4D28D900e381eCE4B351302f1Abe588496793A2b against chain ID 8453 and live bytecode. Current Bundles expose protocol-specific position operations; they are not a general-purpose arbitrary DEX flashloan executor. Deprecated Bundler3 is excluded.
- Merkl API v4 records both live opportunity-level and campaign-level evidence on Base and Polygon. Campaign records preserve reward/target token addresses, raw budget, configured APR settings, compute/distribution chain IDs and duration where supplied. Provider APR is retained as raw data unless its units are established; it is not treated as net yield.
- Solver-readiness sampling records five sequential RPC block-number round trips and p50/p95. It does not measure order-flow, websocket, private-relay, inclusion or end-to-end solver latency. Solver participation remains disabled.
- Fiat conversion and off-ramp workflows are outside KRATOS's research scope. Collectors are read-only and do not sign or broadcast transactions.

- Morpho Base market research uses the current public Read API (not the legacy GraphQL API), samples up to five Base Blue markets by default, and records state, available liquidity, utilization, 24h/7d realized supply and borrow APY averages, token metadata and USD estimates when price/decimals are available. Morpho native APY excludes Merkl rewards; these remain separately recorded.

- Morpho Base market screening now includes the documented cbBTC/USDC seed market, collateral-token metadata, indexer block lag, and explicit flags for zero supply, implausible supply valuation, negligible immediate liquidity, near-full utilization, missing APY history and unverified token metadata. Flagged markets are never promoted as trade candidates.

- Merkl reward valuation records provider token price, raw campaign budget, budget token units and an indicative USD budget estimate when token price and decimals are available. It also marks points rewards, missing market prices and cross-chain reward delivery separately. These are campaign-budget snapshots, not expected earnings or claimable balances.

- Catalog storage is guarded at 900 MB by default. Full Beefy/DefiLlama catalog snapshots are deferred above that threshold; their discovery clock is six hours, while Polygon market discovery runs every 30 minutes and Base pool discovery every hour. Morpho/reward/0x/latency research keeps its 15-minute clock.
- Raw artifacts are content-addressed. Identical content is stored once and linked to every research run through `raw_artifact_refs`; existing artifact rows and run history are preserved.


## Polygon reward execution (new)

KRATOS now has a separate, guarded Polygon Merkl claim executor. The read-only reward scanner remains responsible for discovery; the executor queries the configured wallet's Polygon rewards endpoint, validates cumulative amounts and proofs, simulates the claim from the earning wallet, checks token/POL pricing and gas economics, then optionally signs and broadcasts. Merkl's distributor claim uses the cumulative `amount` from its API, while the newly claimable delta is used only for valuation and post-claim balance accounting.

After a confirmed claim, reward tokens remain in the execution wallet. No treasury transfer is attempted in this phase. Treasury separation is deferred until accumulated realised profit exceeds $200 and the user explicitly approves that expansion.

Live execution is disabled unless `KRATOS_EXECUTION_ENABLED=true`. Required Render variable: `POLYGON_EXECUTION_PRIVATE_KEY`. `REWARD_WALLET_ADDRESS` is optional; the worker derives the public address internally from the key when absent, and validates equality when present. The key remains in Render's secret store and is never logged or returned. The scheduler checks every five minutes and shares a mutex with reward discovery to prevent overlapping reward operations.

The executor fails closed on wrong chain ID, absent contract/token bytecode, malformed proof, unpriced/stale reward token, missing POL price, failed `eth_call`, excessive estimated gas, insufficient native gas balance, or insufficient net USD value. Claimed tokens stay in the execution wallet. Default economics controls are a $0.05 minimum estimated net claim value and a $0.10 maximum estimated claim gas cost. These are configurable, not promises of profit. The first adapter is Merkl on Polygon; no other protocol is considered executable merely because it appears in discovery data.


## Aave V3 Polygon liquidation discovery

- The Aave adapter indexes Pool `Borrow` events from the verified Polygon Pool creation block, persists its log cursor and borrower set, and rechecks a bounded queue of accounts every scan.
- Each account is re-read through the Aave Pool and Protocol Data Provider at one pinned Polygon block. The scanner checks health factor, actual reserve balances, collateral-enabled flags, current reserve configuration, Aave oracle prices, available Pool flash liquidity, current flash-loan premium, and Uniswap V3 QuoterV2 output.
- The scanner applies the Aave close-factor threshold as a conservative research estimate, calculates a collateral amount with the configured liquidation bonus, and subtracts estimated POL gas. Candidate rows are evidence, not execution permission.
- Aave discovery runs independently every 120 seconds by default (`AAVE_SCAN_INTERVAL_SECONDS`). Historical event indexing is incremental and its cursor/backfill progress is exposed in the scheduler result.
- Aave live execution remains disabled. The existing Aave executor has no automatic borrower/plan submission adapter yet; exact liquidation-call simulation, reserve/close-factor rounding validation, contract deployment, token allowlists, and wallet gas controls remain mandatory before enabling it.


## Morpho flash-loan DEX arbitrage execution contract

- `src/KratosMorphoArbitrage.sol` is a Polygon-only atomic cycle executor using Morpho Blue's native flash loan callback. It supports 2-4 hop closed cycles through explicitly owner-allowlisted Uniswap V2-compatible routers and Uniswap V3 exact-input-single routes.
- The contract checks chain, deadline, route continuity, cycle closure, router/venue allowlists, token allowlists, fee tiers, exact token balance deltas, exact router output accounting, flash-loan repayment and a minimum debt-token profit. Existing token dust is preserved and only surplus is transferred to the owner.
- It deliberately does not support arbitrary calls, bridges, sandwiching, oracle manipulation, or QuickSwap Algebra V3 routes yet. Those require a separately tested adapter; the read-only scanner may discover routes that this executor cannot execute.
- Deployment target is `morpho_arbitrage` in the controlled contract deployment controller. It is not automatically deployed or enabled by this change. Router/token allowlists are configured only after the user authorizes the associated wallet gas spend.
- A scanner-positive estimate is not an executable plan. KRATOS must still construct the exact route, encode the call, perform `eth_call` from the executor owner, estimate actual transaction gas, enforce the $5 net-profit floor and $1.50 gas ceiling, and re-quote immediately before any broadcast.


## Execution adapters and wallet activation gates

- The Aave discovery lane now feeds `aave_execution.py`. It rechecks account health, re-quotes collateral-to-debt output, estimates the exact Aave executor call, runs an owner-originated `eth_call`, and applies the configured gas-price, gas-cost and net-profit limits. Optional live signing is behind `KRATOS_AAVE_EXECUTION_ENABLED=false` by default.
- The Polygon cycle scanner now feeds `arbitrage_execution.py`. It reconstructs fresh hop quotes from the stored route, checks Morpho flash-loan token liquidity, token/router allowlists, the executor owner, gas limits and the $5 net-profit floor, then simulates the exact contract call. Optional live signing is behind `KRATOS_ARBITRAGE_EXECUTION_ENABLED=false` by default.
- The Morpho arbitrage contract currently supports QuickSwap V2, SushiSwap V2 and Uniswap V3. QuickSwap Algebra V3 observations remain research-only until a dedicated, tested router adapter is added. Unknown router families are rejected, not guessed.
- Neither execution flag is enabled by this PR. The arbitrage contract and Aave/Morpho liquidator contracts must be deployed and their exact token/router allowlists configured before live execution. All deployment and allowlist transactions consume wallet POL and are deliberately deferred until the wallet gas budget is explicitly approved.


## Independent market-data refresh dependency

- Polygon pool discovery now runs as its own scheduled lane every 300 seconds by default (`MARKET_DISCOVERY_INTERVAL_SECONDS`). It refreshes GeckoTerminal and DexPaprika public pool observations, corroborates them with DexScreener, verifies pool bytecode/factory, and persists the resulting evidence.
- Startup ordering is staggered: market discovery begins first, Morpho scans follow, the cycle-arbitrage scanner follows after the pool refresh, and Aave borrower checks follow after that. The lanes then retain their independent intervals.
- This closes the previous stale-input gap where the opportunity scanner was running every two minutes while its GeckoTerminal/DexPaprika pool evidence had not been refreshed for several days. A fresh feed still does not imply a profitable route; the scanner must independently verify pools, token prices, token security, executable quotes, gas and net edge.


## Private transaction submission gate

- Morpho liquidation, Aave liquidation and Morpho flash-loan arbitrage require `POLYGON_PRIVATE_TX_RPC_URL` for live broadcast. Read/quote calls continue using `POLYGON_RPC_URL`; only signed transaction submission is sent to the private endpoint.
- The private endpoint is configured as Polygon through `POLYGON_PRIVATE_TX_CHAIN_ID=137`; because Polygon's service is submission-only, reads and chain verification remain on `POLYGON_RPC_URL`. If the endpoint is absent or a different chain is declared, live execution fails closed. The signed submission itself must succeed; there is no public-mempool fallback. Simulations remain available.
- Polygon Labs announced a Polygon Private Mempool submission path intended to bypass the public mempool, with a free baseline tier; the public announcement does not publish the actual RPC URL. Access/setup through Polygon is required. KRATOS does not guess an endpoint or fall back to public broadcast.


## Aave scanner RPC load controls

- Aave borrower indexing now retries its bounded Borrow-event scan across configured Polygon RPC, PublicNode, dRPC, LlamaRPC and Ankr when an endpoint rejects log queries. Subsequent account reads use the provider that completed the log scan.
- The default Aave interval is five minutes, offset after the heavier quote scan. Each pass indexes up to 25,000 blocks in 5,000-block chunks and checks at most 10 borrowers. All limits are configurable through `AAVE_SCAN_INTERVAL_SECONDS`, `AAVE_LOG_SCAN_MAX_BLOCKS`, `AAVE_LOG_SCAN_CHUNK` and `AAVE_MAX_ACCOUNTS_PER_SCAN`.
- This reduces the 429/rate-limit pressure seen when Aave log indexing overlapped with the 180-cycle quote scan. Initial historical indexing is incremental; the returned cursor shows progress and the borrower queue is revisited for fresh health factors.


## Batched strategy allowlist activation

- Aave, Morpho liquidation and Morpho arbitrage contracts now expose bounded batch allowlist setters to reduce setup transactions.
- The protected `POST /strategies/allowlist-sync` endpoint requires the explicit body confirmation `CONFIGURE_POLYGON_STRATEGY_ALLOWLISTS`. It derives a curated token set from active Aave reserve symbols (USDC, USDC.e, USDT, WETH, WMATIC/WPOL, DAI, WBTC), verifies token bytecode, then configures Aave/Morpho assets and the arbitrage token set plus QuickSwap V2, Sushi V2 and Uniswap V3 routers.
- It refuses unverified deployments, owner mismatches, gas above the configured 100 gwei ceiling, oversized batches or insufficient wallet POL reserve. It simulates each admin call and waits for three confirmations. No allowlist transaction runs automatically.
- Morpho market IDs remain a separate evidence-based allowlist: KRATOS must only approve a market after its token/market metadata and live opportunity evidence are verified.


Aave's historical borrower index uses bounded `eth_getLogs` requests and includes keyless archive-capable Polygon fallbacks (`rpc-polygon.blockmachine.io` and `rpcfree.com/polygon-rpc`) before the shared PublicNode/dRPC endpoints. The chunk defaults to 1,000 blocks to stay inside stricter public-provider limits; the selected provider and exact cursor are recorded. If every provider rejects historical logs, the cursor does not advance and no borrower is silently skipped.

- The same explicit allowlist sync also enables only Morpho markets that produced a fresh (`<=5 minutes`) `unhealthy_candidate` observation after on-chain verification and whose loan and collateral tokens are both in the curated reserve asset set. It does not approve all discovered markets or markets with unknown collateral tokens; the execution planner still performs fresh health, quote, gas and exact-call simulation checks.


## Gas-authorized strategy activation

- A dedicated activation scheduler runs every 10 minutes but is disabled by default (`KRATOS_STRATEGY_ACTIVATION_ENABLED=false`). When explicitly enabled, separate flags authorize deployment of the Aave liquidator (`KRATOS_AAVE_AUTO_DEPLOY=true`) and Morpho arbitrage executor (`KRATOS_MORPHO_ARB_AUTO_DEPLOY=true`). Deployments still pass the existing Polygon deployment readiness checks and gas-price cap.
- Once the Morpho liquidator, Aave liquidator and arbitrage executor are all verified, an additional explicit flag (`KRATOS_STRATEGY_ALLOWLIST_SYNC_ENABLED=true`) plus the exact confirmation setting `KRATOS_STRATEGY_ALLOWLIST_SYNC_CONFIRMATION=CONFIGURE_POLYGON_STRATEGY_ALLOWLISTS` authorizes batched asset/router setup and evidence-gated Morpho market permissions.
- This scheduler never enables Aave or arbitrage live execution. `KRATOS_AAVE_EXECUTION_ENABLED` and `KRATOS_ARBITRAGE_EXECUTION_ENABLED` remain separate, false-by-default controls; live broadcasts also require the Polygon private submission endpoint.


## Aave discovery coverage when archive RPC is unavailable

- If `AAVE_ARCHIVE_RPC_URL` is configured, Aave starts from the Polygon V3 Pool creation block and incrementally backfills full borrower history.
- Without an archive endpoint, the first pass intentionally starts from the most recent 9,000 Polygon blocks (configurable up to 10,000), then tracks new Borrow events continuously. The worker reports `recent_window_then_live` rather than claiming full historical coverage. This allows keyless discovery to operate without silently pretending to have indexed older open positions.
- To obtain complete historical borrower coverage, configure a Polygon archive RPC in `AAVE_ARCHIVE_RPC_URL`; this is a read-only endpoint and is separate from the private transaction submission endpoint.
