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
- Aave V3 liquidation discovery is a secondary Polygon lane.
- Merkl wallet rewards and Beefy harvest observations are supplementary, not substitutes for Morpho liquidation opportunities.
- Generic cross-DEX cycle arbitrage, Base, Ethereum, Arbitrum, Optimism, multi-chain gas intelligence and capital-universe scans are not active KRATOS runtime features.

The network selector is intentionally locked to Polygon. Historical records are retained, but the active worker does not switch to other chains.

## Economic and execution rules

- Hard gas-price ceiling: **300 Gwei** across supported transaction paths.
- No fixed $5 Morpho profit floor.
- No 1.5× profit-to-gas multiplier.
- No Morpho flash-loan fee buffer: Morpho Blue's native flash loan is fee-free.
- The exact padded gas limit is reserved in the break-even calculation; this is a transaction gas ceiling, not an extra profit multiplier.
- A Morpho liquidation is eligible only when conservative estimated net profit is positive, the final transaction passes gas estimation and exact `eth_call`, the executor and owner are verified, required market/token/router controls pass, and the transaction stays under gas and size caps.
- The contract enforces a minimum debt-token surplus covering the gas budget plus one smallest token unit.
- Actual receipt gas and realised token profit are reconciled separately. Only positive realised net USD profit counts toward the ten-profit milestone.

The 300 Gwei ceiling is not a recommendation to pay 300 Gwei. KRATOS uses the current Polygon gas price and skips work above the ceiling.

## Runtime architecture

- **Render:** long-lived Polygon worker; WebSocket new-head stream where configured, with HTTP polling fallback.
- **Neon PostgreSQL:** research runs, market/borrower cursors, event evidence, candidate states, opportunity plans, execution attempts, deployment registry and realised-profit accounting.
- **Polygon RPC:** configured endpoint preferred; keyless public Polygon endpoints are used as fallback. No paid RPC key is required for read-only discovery.
- **Transaction submission:** a configured private Polygon endpoint is required by default. Public RPC submission fallback is disabled unless `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=true` is explicitly set; opting in exposes signed liquidations to the public mempool and increases competition/front-running risk.
- **GitHub Actions:** CI and one Render keepalive workflow. Keepalive is not evidence that research lanes are healthy.
- **Research Atlas:** dashboard/observation layer; it is not the source of truth for execution or realised profit.

## Continuous cadence

| Lane | Default cadence |
|---|---:|
| Morpho market/borrower discovery and verification | 30 seconds |
| Merkl reward refresh | 15 seconds |
| Profitability refresh | 30 seconds |
| Beefy harvest observations | 45 seconds |
| Wallet diagnostics | 5 minutes |
| Polygon block polling fallback | 5 seconds |
| RPC health | 2 minutes |
| Morpho core readiness evidence | 6 hours |

The Morpho planner is deliberately bounded to one candidate per refresh to keep public-RPC use sustainable. It tests multiple repayment sizes and uses Multicall3 to batch quote calls.

## Live-execution safety state

The repository contains a Morpho liquidation executor and guarded execution pipeline, but **live execution and contract deployment remain disabled by default**.

Current safety gates include:

- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=false`
- `KRATOS_MORPHO_AUTO_DEPLOY=false`
- `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=false`
- Morpho executor starts paused and requires a separate authenticated unpause after all readiness gates pass.
- `KRATOS_MORPHO_EXECUTION_ENABLED=false`
- `KRATOS_AAVE_EXECUTION_ENABLED=false`
- owner derived from the configured Polygon execution key and checked against the deployed contract;
- markets are never auto-approved by a positive estimate; an operator must explicitly approve each verified market on-chain after its loan/collateral assets are allowlisted;
- final calldata simulation and gas-price/units checks;
- immediate persistence of every transaction hash as `broadcast_pending`;
- receipt reconciliation before another live transaction is submitted;
- positive realised net USD required for the ten-profit milestone.

No contract deployment, live transaction or wallet setting is performed by CI. Deployment and live execution are separate real Polygon actions that spend POL.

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
