# KRATOS — DeFi Capital Intelligence Research

KRATOS is an evidence-first DeFi research system. It discovers protocol and vault candidates, measures chain conditions, runs isolated fork simulations, and evaluates economics without disguising missing evidence as certainty.

## Network model

- Polygon (chain ID 137) is the default active research network.
- Ethereum (chain ID 1) remains available through the persistent network selector.
- The active network is stored in Neon and survives worker restarts.
- Historical observations and artifacts from both networks remain preserved; switching never deletes or rewrites evidence.
- The active network controls the Beefy fork-test target and its economic valuation. Broad catalogue discovery remains multi-chain.
- Ethereum-specific Liquity V2 tests are explicitly skipped while Polygon is active.
- A chain-specific Beefy strategy is mandatory for simulation. Polygon resolves it from a chain-validated active vault or an explicit Polygon strategy; an Ethereum strategy is never reused on Polygon. Automatic selection is a test target, not a profitability claim.

## Runtime architecture

- Render worker: four independent clocks — RPC sampling (2m), discovery (adaptive 5–30m), economics (15m), and deep fork verification (20m).
- Neon PostgreSQL: append-only evidence store, including persistent system settings.
- Foundry: isolated fork simulations only. No live transaction submission or wallet private keys.
- KRATOS Research Atlas: Vercel dashboard with live active-network status and an authenticated Polygon/Ethereum switch.
- GitHub Actions: repository workflows validate code and provide best-effort Render keepalive pings; keepalive is not a research clock.

## Required Render variables

- `DATABASE_URL`: Neon PostgreSQL connection string.
- `POLYGON_RPC_URL`: Polygon RPC, used by default.
- Optional `BEEFY_STRATEGY_POLYGON`: explicit Polygon Beefy strategy override. Otherwise the worker automatically selects an active Polygon Beefy vault by highest reported TVL and resolves its `strategy()` on the fork. Optional `BEEFY_VAULT_ID_POLYGON` pins a specific vault ID.
- `MAINNET_RPC_URL`: Ethereum RPC for Ethereum fork tests and Liquity V2.
- `BEEFY_STRATEGY` or `BEEFY_STRATEGY_ETHEREUM`: Ethereum Beefy strategy address.
- `CONTROL_TOKEN`: protects worker network switching and manual research execution.
- Optional: `BEEFY_RPC_URL_POLYGON`, `BEEFY_RPC_URL_ETHEREUM`, `ARBITRUM_RPC_URL`, `BASE_RPC_URL`, `OPTIMISM_RPC_URL`, `SIM_GAS_PRICE_WEI`, `FORGE_TIMEOUT_SECONDS`.

## Network control

- `GET /network`: active chain, chain ID, RPC readiness, and Beefy strategy readiness.
- `POST /network`: switch with JSON `{"chain":"polygon"}` or `{"chain":"ethereum"}`, authenticated using `Authorization: Bearer <CONTROL_TOKEN>`.
- KRATOS Atlas exposes the same switch. It asks for the control token at the time of switching and does not save it.
- Every operation captures its network at start; a switch does not change an in-flight simulation.

## Worker endpoints

- `GET /ping`: lightweight keepalive.
- `GET /health`: verifies Neon connectivity.
- `GET /status`: worker state and independent schedule.
- `GET /logs`: recent worker logs.
- `POST /run`: authenticated manual research cycle.

## Local validation

From `fork-tests`:

```bash
python3 -m py_compile runner.py research_store.py collectors.py advanced_research.py
python3 -m unittest discover -s tests -v
forge build
forge test --match-path test/BeefyHarvest.t.sol -vvvv
forge test --match-path test/LiquityLiquidate.t.sol -vvvv
```

See [fork-tests/README.md](fork-tests/README.md) and [fork-tests/RESEARCH_SPEC.md](fork-tests/RESEARCH_SPEC.md) for implementation details, measurement standards, and limitations.


## Advanced research layer

The worker includes read-only 0x Swap API v2 route-price sampling, independent Base pool discovery, current Morpho Blue and Blue Bundles V1 bytecode verification, Merkl opportunity and campaign analysis, and RPC latency baselines. ZEROX_API_KEY activates 0x requests; otherwise the worker records the missing-key state and continues. Fiat conversion is outside the research scope. No transactions are signed or broadcast.


The Base research track now includes Morpho's public Read API for bounded Blue market sampling (state, liquidity, utilization, historical APY averages and token valuation context), alongside current contract verification and Merkl reward campaign analysis. Legacy Morpho GraphQL is not used.

Market observations include quality flags for anomalous valuation, low liquidity, high utilization, missing APY history and indexer lag; the dashboard exposes the underlying evidence rather than treating every Morpho market as an opportunity.

Merkl campaign evidence distinguishes priced tokens from unpriced points, preserves cross-chain reward delivery, and values raw campaign budgets only when token decimals and provider price are available.


Storage controls now defer full catalog snapshots near the Neon project limit and deduplicate identical raw artifact content while preserving per-run references. No historical evidence is deleted by this change.
