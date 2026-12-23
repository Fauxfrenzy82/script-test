# KRATOS worker — Polygon multi-protocol liquidation research

This document describes the active production worker. Older multi-chain, cross-DEX, capital-universe and fork-test research descriptions have been retired from the runtime.

## 1. Scope

- Active chain: Polygon PoS, chain ID 137.
- Primary strategy: Morpho Blue liquidation research and guarded execution.
- Additional Polygon liquidation discovery: Aave V2, Aave V3, RNT Lend (separate Aave V3 fork), Compound V3 (Comet), and Fluid Vaults.
- The current Polygon catalogue contains 59 protocol targets. Thirteen borrower-discovery adapters are enabled, including Morpho, Aave V2/V3, RNT, Compound V3, Fluid and additional Polygon lending protocols. All thirteen remain marked partial; none is execution-approved. Other targets remain metadata-only or historical until their actual Polygon deployments and liquidation mechanics are verified.
- Aave V2, RNT, Compound V3 and Fluid are discovery-only. Aave V3 has a separate execution path that remains independently disabled by default; RNT, Compound and Fluid have no live executor.
- RNT Lend is isolated from the official Aave executor. Recent public incident reporting makes RNT execution a separate security-review gate.
- Disabled/removed from the active worker: Ethereum, Base, Arbitrum, Optimism, generic cross-DEX arbitrage, cross-chain gas intelligence, capital-universe scans and multi-chain pool cataloguing.
- The network control endpoint rejects any chain other than Polygon.

## 2. Morpho discovery and verification

The Morpho lane runs continuously on the Polygon new-head stream, with HTTP block polling fallback.

1. Fetch the chain-wide Polygon Morpho Blue market feed using the documented cursor pagination; include listed and unlisted markets and classify every returned LLTV band locally.
2. Process up to 100 markets and 25 event histories per pass through persisted cursors. The complete 699-market inventory rotates across successive passes. Persist event cursors and known borrower addresses.
3. Enumerate borrower positions through the public Read API with independent per-market cursors.
4. Merge API positions and event-indexed borrowers.
5. Read market parameters, accrued borrow state, oracle price, IRM and borrower position from Polygon.
6. Recompute health locally. API health is never execution authority.
7. Persist current healthy/unhealthy status, API index block, verified Polygon block and evidence.

The event indexer is required because the public Read API is not a complete market-wide health feed. Market coverage advances through the complete cursor feed; borrower coverage remains page-bounded per market and is reported explicitly until each borrower cursor is exhausted.

## 3. Morpho opportunity planner

For the current unhealthy-position universe, the read-only planner builds a debt profile and ranks the largest dollar-denominated debt positions first. It does not compare raw token units across different assets. For each unhealthy candidate observed within the last seven days, including stale records, it first re-reads current Polygon state at the latest pinned block; only a currently unhealthy position proceeds to planning. It then:

- recalculates debt shares and accrued assets;
- tests multiple repay sizes (5%, 10%, 25%, 50%, 75%, 100% by default);
- computes collateral seizure using Morpho liquidation incentive math;
- obtains exact-input Uniswap V3 quotes for direct, two-hop and bounded three-hop routes;
- batches route quote calls through Polygon Multicall3, with individual-call fallback if Multicall is unavailable;
- applies configured slippage;
- records indicative quote economics but leaves net profit unknown until final executor calldata is estimated and simulated;
- prices final padded gas at the live Polygon fee quote and converts it to the debt token;
- rejects any execution above the hard 300 Gwei ceiling or whose conservative post-gas net proceeds are not strictly positive. There is no arbitrary USD profit floor or percentage margin floor.
- records every size and the best plan in Neon.

A positive plan never approves a market. An operator must explicitly approve each market through the authenticated market-allowlist control; KRATOS verifies the live Morpho market ID, requires both token assets to be allowlisted, and submits the on-chain market permission. The contract independently enforces that market permission.

The planner is a ranking and filtering system, not proof of executable profit. Exact executor gas estimation and final calldata simulation remain mandatory.

## 4. Morpho liquidation executor

`KratosMorphoLiquidator.sol` uses Morpho Blue's native zero-fee flash-loan callback:

1. The owner submits a market-parameter-bound plan.
2. The contract validates chain, market parameters, token permissions, route assets, fee tiers, deadline and active callback state.
3. Morpho lends the debt asset.
4. The authenticated callback liquidates by debt shares.
5. The executor swaps only the collateral balance delta through a validated one-to-three-hop Uniswap V3 exact-input path.
6. The executor checks minimum output and a minimum debt-token surplus.
7. Morpho pulls back the flash-loan principal.
8. The remaining debt-token surplus is transferred to the executor owner.

The contract does not discover borrowers, compute health, estimate USD gas or choose profitable sizes. Those are worker responsibilities. The on-chain Morpho liquidation remains the final eligibility check.

## 5. Economic policy

- Live Polygon Morpho execution is capped at 300 Gwei. Research and exact fork simulation continue above the ceiling, but no live execution or administrative transaction is eligible.
- `MORPHO_MAX_GAS_PRICE_WEI` may lower the cap but cannot raise it above 300 Gwei; complete live gas cost is still deducted from liquidation proceeds.
- No arbitrary fixed-dollar profit threshold or percentage margin threshold.
- No 1.5× profit-to-gas multiplier.
- No Morpho flash-loan fee buffer.
- The worker reserves the padded, transaction-specific gas estimate in the break-even calculation; the 20% gas-limit margin is not an additional profit multiple.
- The contract's `minProfit` is the estimated gas budget expressed in debt-token units plus one smallest token unit.
- Exact `eth_estimateGas` and `eth_call` run against final calldata before signing.
- Actual receipt gas and token profit are used for realised net USD accounting.
- A transaction is counted toward the ten-profit milestone only if its canonical receipt and executor event prove positive realised net USD.

## 6. Transaction submission and reconciliation

- A configured Polygon private transaction endpoint is preferred.
- A private Polygon transaction endpoint is required by default. Public RPC submission is disabled unless `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=true` is explicitly set; this exposes the signed transaction to the public mempool and increases competition/front-running risk.
- Public fallback does not activate execution by itself. Morpho execution remains disabled until its separate feature flag is explicitly enabled.
- Every transaction hash is persisted immediately as `broadcast_pending`.
- The worker reconciles pending receipts before attempting another live Morpho transaction.
- Confirmed, confirmed-unprofitable, reverted, confirmed-unverified and submission-unknown outcomes are stored distinctly.
- A receipt timeout does not erase the transaction hash or silently create a second attempt.

## 7. Gas and RPC policy

- Morpho live execution has a hard 300 Gwei ceiling. Discovery, candidate revalidation and simulation continue above it, but no live execution or administrative transaction is eligible.
- Read-only discovery uses configured Polygon RPC first and keyless public Polygon endpoints as fallback.
- Multicall3 reduces the route-quote workload; a configurable priority pool is ranked by current debt USD and the largest candidates are evaluated first.
- Block polling fallback defaults to 5 seconds. Morpho market discovery runs every 120 seconds; independent planning runs every 30 seconds; the simulation/execution-readiness lane runs every 15 seconds. The market and event work per pass is bounded to avoid a full-universe scan blocking planning.
- No paid RPC key is required for the read-only Morpho pipeline.
- A private transaction endpoint is required for the default execution path; public fallback is a deliberate opt-in and carries mempool exposure.

## 8. Other active lanes

| Lane | Cadence | Role |
|---|---:|---|
| Morpho market/borrower discovery | 120 seconds | Up to 100 markets and 25 event histories per pass |
| Morpho planning and stale-candidate revalidation | 30 seconds | Independent of discovery pagination |
| Morpho simulation / execution-readiness lane | 15 seconds | Exact simulation; live broadcast remains disabled |
| Polygon Merkl wallet reward refresh | 180 seconds | Wallet-specific claimable value |
| Reward profitability refresh | 300 seconds | Claim gas versus net reward |
| Beefy harvest observations | Disabled | Explicitly outside active scope |
| Wallet diagnostics | 10 minutes | Signer/address/chain health |
| Aave liquidation discovery | 5 minutes | Secondary opportunity source; indexed Borrow events and pinned-block health rechecks |
| RNT Lend liquidation discovery | 5 minutes | Separate Aave V3-fork Pool, DataProvider and oracle; discovery only |
| Compound V3 liquidation discovery | 5 minutes | USDC and USDT Comet markets; absorb/buyCollateral model; discovery only |
| Fluid liquidation discovery | 5 minutes | Fluid VaultLiquidationResolver available-swap inventory; discovery only |
| Polygon RPC health | 2 minutes | Connectivity |
| Morpho core readiness | 6 hours | Contract code/block evidence |
| Routine scheduler summary artifacts | 5 minutes per layer | Errors retained immediately; unchanged evidence deduplicated |

No generic DEX-cycle scanner or cross-chain scan is scheduled.

## 9.1 Multi-protocol discovery boundaries

- Historical backfill note: the no-key public Polygon RPCs currently available to the worker rejected the 3-million-block log backfill (HTTP 400/403/429 or unavailable). The live scanner therefore uses a 9,000-block recent window and a larger per-cycle account recheck batch. This is not full historical borrower coverage; a reliable archive RPC or indexed borrower source is required to extend it safely.

- **Aave V3:** the existing adapter indexes `Borrow` events, then re-reads health, reserves, oracle values and liquidity at a pinned Polygon block. The Borrow event topic is encoded with an explicit `0x` prefix; the previous encoding caused repeated RPC `invalid argument` failures and prevented borrower indexing.
- **RNT Lend:** a separate Aave V3 fork. It has its own Pool (`0x67dC8037Db6309Dd5571D82c65F5f593F7da1505`), DataProvider (`0x5542ac41138f6a52a13c644f1db56bada71a4021`) and oracle (`0x9e313d8cda997dceea20bea444720702958cd0f3`). It must not be sent through the official Aave executor. Discovery only; separate security review required.
- **Compound V3:** both Polygon USDC and USDT Comet markets are indexed. Liquidation uses `isLiquidatable`, `absorb` and `buyCollateral`; it is not Aave's `liquidationCall`. The scanner records debt/collateral and oracle-derived USD values, but does not yet quote `buyCollateral` or execute.
- **Fluid:** the Polygon `VaultLiquidationResolver` is queried for available liquidation swaps. Resolver output is a liquidation lead, not verified net profit; exact execution quote, gas, token behaviour and transaction simulation are still required.
- Every new lane is read-only. Morpho flash-loan funding may be evaluated later, but it does not make the protocol-specific liquidation call interchangeable.


## 9. Deployment and activation gates

Render defaults:

- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=false`
- `KRATOS_MORPHO_AUTO_DEPLOY=false`
- `KRATOS_MORPHO_EXECUTION_ENABLED=false`
- `KRATOS_AAVE_EXECUTION_ENABLED=false`
- `REWARD_EXECUTION_ENABLED=false`
- `KRATOS_BEEFY_RESEARCH_ENABLED=false`
- `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=false`
- `POLYGON_PRIVATE_TX_RPC_URL` (secret private Polygon submission endpoint)
- `POLYGON_PRIVATE_TX_CHAIN_ID=137`
- `MORPHO_ALLOWED_ASSETS` and `MORPHO_ALLOWED_MARKETS` (explicit operator allowlists)

Deployment, token permissioning, market permissioning, unpausing and live execution are separate steps. The executor deploys paused. The worker verifies the derived signer against the deployed contract owner, bytecode and chain, on-chain market/token allowlists, router path, gas budget, private submission path and exact final simulation. CI never broadcasts or deploys.

Control endpoints (all require `Authorization: Bearer <CONTROL_TOKEN>`):

- `GET /contracts/deployment-readiness` and `POST /contracts/deploy` — preflight and explicit deployment.
- `GET /morpho/execution-readiness` — full execution gate report.
- `GET /morpho/market-allowlist` and `POST /morpho/market-allowlist` — inspect and explicitly change approved markets.
- `POST /morpho/executor-pause` — pause or unpause; unpause is refused until the other readiness checks pass.


**Executor compatibility:** the previously deployed Morpho V1 bytecode contains an immutable 300 Gwei check. The V2 source may not contain that immutable check, but the worker and every administrative transaction path enforce a hard 300 Gwei ceiling. Research and fork simulation may continue above the ceiling; live execution remains blocked. The old contract must remain paused until all separate execution-readiness requirements are satisfied.

## 10. Neon evidence tables

The Morpho lane uses:

- `morpho_market_inventory`
- `morpho_market_events`
- `morpho_liquidation_candidates`
- `morpho_market_allowlist`
- `morpho_scan_cursors`
- `morpho_known_borrowers`
- `morpho_liquidation_plans`
- `morpho_liquidation_simulations`
- `morpho_liquidation_attempts`
- `rnt_borrowers`, `rnt_liquidation_candidates`, `rnt_scan_state`
- `compound_v3_borrowers`, `compound_v3_liquidation_candidates`, `compound_v3_scan_state`
- `fluid_liquidation_swaps`
- `protocol_observations`
- `research_runs`
- `rewards.reward_observations`
- `rewards.claim_checks`
- `rewards.claim_profitability_assessments`

The attempt table preserves the transaction hash from broadcast through receipt reconciliation. Only `status='confirmed'` with positive `net_profit_usd` contributes to the realised-profit milestone.

## 11. Local validation

From this directory:

```bash
python3 -m py_compile runner.py morpho_liquidation.py morpho_event_indexer.py morpho_execution.py morpho_opportunity_planner.py polygon_rpc.py private_tx.py strategy_admin.py
python3 -m unittest discover -s tests -v
forge build
forge test
```

CI must pass before the branch is merged or deployed. Render auto-deploys only from the configured production branch.
