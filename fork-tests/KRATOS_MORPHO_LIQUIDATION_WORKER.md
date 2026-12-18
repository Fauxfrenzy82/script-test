# KRATOS Polygon Morpho Blue liquidation worker

## Current implementation

- Polls the public Morpho Blue Read API for Polygon markets and each market's non-zero borrow positions.
- Re-reads each candidate position and market parameters against Polygon Morpho Blue.
- Calls Morpho's on-chain `isHealthy` check; indexed API rows are discovery hints, never liquidation authorization.
- Persisting candidate evidence, indexed block, verified block, and current health state in Neon.
- Scheduler runs independently at `MORPHO_SCAN_INTERVAL_SECONDS` (default 120 seconds).
- `GET /morpho/candidates` returns recent unhealthy candidates.
- Authenticated `GET /morpho/execution-readiness` reports missing live-execution prerequisites.

## Critical execution boundary

This worker is currently a discovery and verification service. It deliberately does not sign or broadcast liquidations. The existing Solidity executor is not enough to create a profitable liquidation: a production adapter still needs seize-exact sizing, a live executable swap quote compatible with the executor's Uniswap V3 router, a conservative debt-token minimum-profit calculation that includes native POL gas, final calldata simulation, nonce coordination, transaction submission, and receipt/reorg reconciliation.

Do not set `KRATOS_MORPHO_EXECUTION_ENABLED=true` until those gates are implemented and tested. The legacy `KRATOS_EXECUTION_ENABLED` flag is not used by this Morpho worker. The first ten success counter must only count canonical Polygon receipts with positive realized net USD profit after gas and swap costs.

## Configuration

- `POLYGON_RPC_URL`: Polygon RPC with reliable current-state reads.
- `MORPHO_READ_API_URL`: optional public Read API override; defaults to `https://api.morpho.org`.
- `MORPHO_SCAN_MARKET_LIMIT`: maximum markets per scan (default 25).
- `MORPHO_SCAN_BORROWERS_PER_MARKET`: maximum borrowers per market (default 100).
- `MORPHO_SCAN_INTERVAL_SECONDS`: scan cadence (default 120).
- `KRATOS_MORPHO_EXECUTOR_ADDRESS`: deployed executor address for readiness checks only.

No API key is required for the public borrower-position endpoint. Market health must still be revalidated on-chain immediately before any future transaction.
