# Script Test — DeFi Capital Intelligence Research

This repository is evolving from isolated Foundry fork tests into an evidence-first DeFi research system.

## Runtime
- Render Docker web service: starts a research cycle, exposes ping/health/status/log endpoints, and repeats every six hours while running.
- Neon PostgreSQL: append-only evidence store. DATABASE_URL is read only by the server; credentials are never written to logs or repository files.
- Foundry: isolated fork simulations only. No live transaction submission or wallet private keys.
- Historical WETH pricing from DefiLlama is cross-checked against Chainlink ETH/USD at the fork block; only fresh, agreeing prices produce a preliminary upper-bound USD estimate.
- GitHub Actions: root-level workflows under .github/workflows validate fork tests and ping the lightweight Render endpoint every ten minutes. This is best-effort protection against free-instance idle shutdown; scheduled actions can be delayed.

## Required Render variables
- DATABASE_URL — Neon PostgreSQL connection string.
- BEEFY_RPC_URL and BEEFY_STRATEGY — enable the Beefy harvest fork test.
- MAINNET_RPC_URL — Ethereum mainnet RPC for Liquity V2 fork test.
- Optional ARBITRUM_RPC_URL, BASE_RPC_URL, OPTIMISM_RPC_URL, POLYGON_RPC_URL — add RPC health and chain-state measurements.
- Optional SIM_GAS_PRICE_WEI, RUN_INTERVAL_SECONDS (default 21600), FORGE_TIMEOUT_SECONDS (default 1800), CONTROL_TOKEN.

## Runtime endpoints
- GET /ping — lightweight keepalive; does not query Neon.
- GET /health — process and database health.
- GET /status — latest cycle state.
- GET /logs — recent runner logs.
- POST /run — queue a manual cycle; requires CONTROL_TOKEN and Authorization: Bearer <token>.

## Local validation
From fork-tests:
    python3 -m unittest discover -s tests -v
    forge test --match-path test/BeefyHarvest.t.sol -vvvv
    forge test --match-path test/LiquityLiquidate.t.sol -vvvv

See fork-tests/RESEARCH_SPEC.md for the measurement model, database evidence model, economic definitions, next research stages, and acceptance gates.
