# KRATOS — Polygon Morpho-first DeFi worker

KRATOS is a Polygon-only research and execution system. Its primary strategy is **Morpho Blue liquidation**: discover borrowers, verify their current on-chain health, calculate seize/repay sizes, quote collateral-to-debt routes, account for gas, simulate the exact transaction, and only then permit a guarded broadcast.

The system is designed to distinguish four things that must never be conflated:

1. **Observed data** — API, event, market and RPC observations.
2. **Verified candidate** — current position and market state re-read on Polygon.
3. **Profitable estimate** — conservative quote and gas model predicts positive net value.
4. **Realised profit** — a canonical receipt, decoded executor event and actual gas cost prove positive net USD profit.

A scan, unhealthy position, quote, simulation, broadcast or successful receipt is not automatically a profitable transaction.

## Active network and strategy scope

- Polygon PoS only (chain ID 137).
- Morpho Blue liquidation is the primary opportunity engine.
- Morpho uses its native zero-fee flash-loan callback; transaction gas is still paid in POL.
- The liquidation executor supports validated one-, two- and three-hop Uniswap V3 exact-input routes.
- The route planner searches direct and multi-hop paths, batches quote calls through Polygon Multicall3, and evaluates several repayment sizes.
- A persistent Morpho event indexer complements the public Read API; every candidate is rechecked against current on-chain market, position, IRM and oracle state.
- Aave V2 and V3 liquidation discovery are secondary Polygon lanes.
- The current Polygon protocol catalogue contains 59 targets. Thirteen adapters have borrower discovery enabled (including Morpho, Aave V2/V3, RNT Lend, Compound V3, Fluid and additional Polygon lending protocols); all thirteen remain marked partial, and zero are execution-approved. Metadata presence is not full integration.
- Polygon Merkl wallet rewards are supplementary and read-only. Beefy harvest research is disabled by scope; legacy Beefy records remain historical only.
- Generic cross-DEX cycle arbitrage, Base, Ethereum, Arbitrum, Optimism, multi-chain gas intelligence and capital-universe scans are not active KRATOS runtime features.

The network selector is intentionally locked to Polygon. Historical records are retained, but the active worker does not switch to other chains.

## Economic and execution rules

- Polygon Morpho execution has a hard 300 Gwei gas-price ceiling. The ceiling only gates execution: discovery, research and simulation continue above it, while every candidate is still priced at the full live gas cost.
- The environment setting `MORPHO_MAX_GAS_PRICE_WEI` may lower the ceiling but cannot raise it above 300 Gwei.
- No arbitrary fixed-dollar Morpho profit floor or minimum margin.
- No 1.5× profit-to-gas multiplier.
- No Morpho flash-loan fee buffer: Morpho Blue's native flash loan is fee-free.
- The exact padded gas limit is reserved in the break-even calculation; this is a transaction gas ceiling, not an extra profit multiplier.
- A Morpho liquidation is eligible only when conservative estimated net profit is positive, the final transaction passes gas estimation and exact `eth_call`, the executor and owner are verified, required market/token/router controls pass, and the transaction fits the live block/transaction constraints and the wallet can cover the actual gas cost.
- The contract enforces a minimum debt-token surplus covering the gas budget plus one smallest token unit.
- Actual receipt gas and realised token profit are reconciled separately. Only positive realised net USD profit counts toward the ten-profit milestone.

Gas above 300 Gwei is retained and priced for research, but it is never eligible for live execution. Below the ceiling, the final conservative net return must still be positive.

## Runtime architecture

- **Render:** long-lived Polygon worker; WebSocket new-head stream where configured, with HTTP polling fallback.
- **Neon PostgreSQL:** research runs, market/borrower cursors, event evidence, candidate states, opportunity plans, execution attempts, deployment registry and realised-profit accounting.
- **Polygon RPC:** configured endpoint preferred; keyless public Polygon endpoints are used as fallback. No paid RPC key is required for read-only discovery.
- **Transaction submission:** a configured private Polygon endpoint is required by default. Public RPC submission fallback is disabled unless `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=true` is explicitly set; opting in exposes signed liquidations to the public mempool and increases competition/front-running risk.
- **GitHub Actions:** CI and one Render keepalive workflow. Keepalive is not evidence that research lanes are healthy.
- **Research Atlas:** Polygon-only dashboard for Morpho markets, liquidation candidates/plans/simulations, historical liquidators, Merkl claim economics, live gas and protocol-adapter coverage. It is an observation layer, not the source of truth for execution or realised profit.

## Continuous cadence

| Lane | Default cadence |
|---|---:|
| Morpho market/borrower discovery | 120 seconds |
| Morpho candidate planning and stale-candidate revalidation | 30 seconds |
| Morpho exact simulation / execution-readiness lane | 15 seconds |
| Polygon Merkl reward refresh | 180 seconds |
| Reward profitability refresh | 300 seconds |
| Wallet diagnostics | 600 seconds |
| Beefy harvest research | Disabled by scope |
| Polygon block polling fallback | 5 seconds |
| RPC health | 120 seconds |
| Morpho core readiness evidence | 6 hours |
| Routine scheduler summary artifacts | 300 seconds per layer |

The Morpho scanner processes up to 100 markets and 25 event histories per pass, using persisted cursors to rotate through the full Polygon inventory (currently 699 markets). At a 120-second cadence, a complete market rotation takes about 14 minutes. Planning runs independently every 30 seconds, so slow pagination cannot block evaluation. Unhealthy candidates observed within the last seven days are re-read at the current Polygon block before a plan can be created; stale evidence is never accepted as current health.

## Live-execution safety state

The repository contains a Morpho liquidation executor and guarded execution pipeline, but **live execution and contract deployment remain disabled by default**.

Current safety gates include:

- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=false`
- `KRATOS_MORPHO_AUTO_DEPLOY=false`
- `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=false`
- Morpho executor starts paused and requires a separate authenticated unpause after all readiness gates pass.
- `KRATOS_MORPHO_EXECUTION_ENABLED=false`
- `KRATOS_AAVE_EXECUTION_ENABLED=false`
- `REWARD_EXECUTION_ENABLED=false`
- `KRATOS_BEEFY_RESEARCH_ENABLED=false`
- owner derived from the configured Polygon execution key and checked against the deployed contract;
- markets are never auto-approved by a positive estimate; an operator must explicitly approve each verified market on-chain after its loan/collateral assets are allowlisted;
- final calldata simulation and a strictly positive post-gas net-profit check;
- immediate persistence of every transaction hash as `broadcast_pending`;
- receipt reconciliation before another live transaction is submitted;
- positive realised net USD required for the ten-profit milestone.

No contract deployment, live transaction, reward claim or wallet setting is performed by CI. Deployment and live execution are separate real Polygon actions that spend POL.


**Executor compatibility:** the deployed Morpho V1 contract has an immutable 300 Gwei check. The V2 contract source does not add a second immutable gas-price check, but the worker and all administrative transaction paths enforce the same hard 300 Gwei ceiling. No deployment or configuration may bypass that off-chain ceiling.

## Important endpoints

- `GET /health` — database-backed health.
- `GET /ping` — lightweight keepalive.
- `GET /status` — worker and continuous-lane status.
- `GET /network` — active Polygon-only scope.
- `GET /morpho/candidates` — current unhealthy candidates.
- `GET /morpho/profit-milestone` — realised positive-net transaction milestone.
- `GET /morpho/execution-readiness` — authenticated execution preflight.
- `GET /contracts/deployment-readiness` — authenticated deployment preflight.
- `GET /contracts/deployments` — deployment registry.
- `POST /contracts/deploy` — authenticated, confirmation-gated deployment.
- `POST /run` — authenticated manual research cycle.

All control endpoints require `Authorization: Bearer <CONTROL_TOKEN>`.

## Validation

From `fork-tests`:

```bash
python3 -m py_compile runner.py morpho_liquidation.py morpho_event_indexer.py morpho_execution.py morpho_opportunity_planner.py polygon_rpc.py private_tx.py strategy_admin.py
python3 -m unittest discover -s tests -v
forge build
forge test
```

See:

- [Worker architecture and operations](fork-tests/README.md)
- [Morpho Polygon liquidation design](fork-tests/KRATOS_MORPHO_POLYGON.md)
- [Contract deployment controller](fork-tests/KRATOS_CONTRACT_DEPLOYMENT.md)
