# Script Test research runner

The Render Docker web service starts a research cycle and repeats at the configured interval while the instance is running. It does not broadcast transactions.

## Required environment
- DATABASE_URL: Neon PostgreSQL connection string.
- BEEFY_RPC_URL and BEEFY_STRATEGY: Beefy harvest fork test.
- MAINNET_RPC_URL: Ethereum mainnet RPC for Liquity V2 fork test.

Optional chain RPCs:
- ARBITRUM_RPC_URL (42161)
- BASE_RPC_URL (8453)
- OPTIMISM_RPC_URL (10)
- POLYGON_RPC_URL (137)

Optional controls:
- SIM_GAS_PRICE_WEI: explicit gas-price override for the Beefy simulation.
- RUN_INTERVAL_SECONDS: cycle interval; defaults to 21600 seconds.
- FORGE_TIMEOUT_SECONDS: suite timeout; defaults to 1800 seconds.
- CONTROL_TOKEN: enables authenticated POST /run.

## Data collection
Each run writes a UUID-linked record to Neon. The schema stores RPC observations, protocol catalog observations, fork simulation results, immutable source/Forge artifacts, historical price observations, and economic estimates. Beefy WETH rewards are priced historically at the fork block and cross-checked against Chainlink ETH/USD; any USD net is explicitly an upper bound because transaction intrinsic/outer gas overhead is not yet measured.

Current public catalog sources:
- Beefy API: /vaults, /apy, /tvl.
- DefiLlama protocol directory: /protocols.

DefiLlama protocol TVL is contextual protocol-level data. It is not pool liquidity, quote depth, or executable capital capacity. Beefy APY is advertised yield, not proof of net profit.

## Endpoints
- GET /ping: lightweight keepalive; does not query Neon.
- GET /health: verifies database connectivity.
- GET /status: last cycle state and database status.
- GET /logs: recent runner logs.
- POST /run: manually queues a cycle only when CONTROL_TOKEN is configured; send Authorization: Bearer <token>.

## Local checks
From this directory:
    python3 -m unittest discover -s tests -v
    forge test --match-path test/BeefyHarvest.t.sol -vvvv
    forge test --match-path test/LiquityLiquidate.t.sol -vvvv

See RESEARCH_SPEC.md for the research standards, measurement model, limitations, and next-stage roadmap.
