# Script Test research runner

The Render Docker web service runs four independent research clocks while the instance is running. Each layer writes its own UUID-linked run and evidence; a shared execution lock prevents overlap. It does not broadcast transactions.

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
- RPC_INTERVAL_SECONDS: critical RPC sampling; defaults to 120 seconds (2 minutes).
- DISCOVERY_INTERVAL_SECONDS: initial Beefy/DefiLlama catalogue scan; defaults to 600 seconds (10 minutes). After successful scans, the cadence adapts to 5 minutes when catalogue content changes and 30 minutes when stable (first successful scan establishes the baseline; adaptation is in-memory and resets on restart).
- ECONOMICS_INTERVAL_SECONDS: revalue the latest successful Beefy fork evidence; defaults to 900 seconds (15 minutes). It does not run a new simulation.
- DEEP_VERIFICATION_INTERVAL_SECONDS: Foundry fork verification suites; defaults to 1200 seconds (20 minutes), i.e. three deep-verification runs per hour.
- FORGE_TIMEOUT_SECONDS: suite timeout; defaults to 1800 seconds.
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
- GET /status: last layer state, database status, and configured schedule.
- GET /logs: recent runner logs.
- POST /run: manually queues a cycle only when CONTROL_TOKEN is configured; send Authorization: Bearer <token>.

## Local checks
From this directory:
    python3 -m unittest discover -s tests -v
    forge test --match-path test/BeefyHarvest.t.sol -vvvv
    forge test --match-path test/LiquityLiquidate.t.sol -vvvv

See RESEARCH_SPEC.md for the research standards, measurement model, limitations, and next-stage roadmap.
