# KRATOS Polygon Morpho Blue liquidation worker

## Discovery

- Lists Polygon Morpho Blue markets and paginates the public borrower-position endpoint.
- Treats indexed API positions as candidate hints only.
- Re-reads market parameters, current borrower position, market debt totals, IRM rate and oracle price on Polygon.
- Reconstructs accrued debt with Morpho's Taylor-compounded interest approximation and evaluates LLTV health.
- Persists candidate evidence, indexed block and verification block in Neon.
- Runs on the independent `MORPHO_SCAN_INTERVAL_SECONDS` schedule (default 120 seconds).

## Execution path

When `KRATOS_MORPHO_EXECUTION_ENABLED=true`, the worker:
1. Re-reads each candidate's position and current market state from Polygon.
2. Rejects positions that are no longer unhealthy.
3. Sizes a bounded partial repayment by debt shares and rounds assets up.
4. Computes the Morpho liquidation incentive factor and estimated seized collateral.
5. Quotes collateral-to-debt and native POL-to-debt swaps across Uniswap V3 fee tiers using Polygon QuoterV2.
6. Requires explicit USD token prices, minimum net profit, gas price/units/USD caps, and slippage bounds.
7. Estimates gas, checks wallet funding, simulates the exact final calldata with `eth_call`, then signs and submits.
8. Waits for a receipt, parses the executor event, calculates realized net USD P/L after actual POL gas, and stores the transaction audit.
9. Counts only confirmed receipts with positive realized net USD profit toward the ten-transaction milestone.

The contract itself also checks Morpho market parameters, allowlisted assets, flash-loan callback authenticity, swap minimum output and minimum debt-token profit.

## Configuration required before live execution

- `POLYGON_RPC_URL`, `POLYGON_EXECUTION_PRIVATE_KEY`
- `KRATOS_MORPHO_EXECUTOR_ADDRESS` (may be resolved from the verified Neon deployment registry).
- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=true` and `KRATOS_MORPHO_AUTO_DEPLOY=true` enable the guarded one-time startup deployment path. The manager runs Foundry build/tests, verifies the signer/owner and POL funding, broadcasts, checks the receipt/bytecode, and records the deployment. It skips deployment if a verified registry record already exists.
- `MORPHO_ALLOWED_ASSETS`: comma-separated token addresses to sync into the executor's owner-controlled token allowlist after deployment.
- `MORPHO_ALLOWED_MARKETS`: comma-separated market IDs to sync into the Neon market allowlist.
- `KRATOS_MORPHO_EXECUTION_ENABLED` (defaults false)
- `MORPHO_MAX_GAS_PRICE_WEI`, `MORPHO_MAX_GAS_UNITS`, `MORPHO_MAX_GAS_USD`
- `MORPHO_MIN_NET_PROFIT_USD` (defaults to $5 in the execution planner, but set explicitly for readiness)
- `MORPHO_MAX_SLIPPAGE_BPS`, `MORPHO_REPAY_BPS`, `MORPHO_FLASH_BUFFER_BPS` (1-50 bps; default 10 bps to cover interest accrued between simulation and inclusion)
- Each loan and collateral token must be owner-allowlisted using authenticated `POST /morpho/allowlist` with JSON `{"assets":["0x..."]}`.
- Each market must be explicitly approved in the Neon market allowlist using authenticated `POST /morpho/market-allowlist` with JSON `{"market_ids":["0x..."],"enabled":true}`. Execution ignores all markets not explicitly approved.

## Authenticated operations

- `GET /morpho/execution-readiness` — control-token protected, checks chain, signer/owner, deployed bytecode, protocol/router addresses, gas limits and enable flag.
- `POST /morpho/allowlist` — control-token protected; sends owner-authorized token allowlist transactions and records them.
- `GET /morpho/market-allowlist` — control-token protected market approvals.
- `POST /morpho/market-allowlist` — control-token protected enable/disable of approved market IDs.
- `GET /morpho/profit-milestone` — counts canonical confirmed transactions with positive realized net USD P/L.
- `GET /morpho/candidates` — recent unhealthy discovery candidates.

## Safety boundary

No trade is sent unless the dedicated Morpho flag is true and every readiness check passes, including a verified executor registry record, an explicitly approved market, and both market tokens being allowlisted on the contract. An unhealthy candidate is not itself a profitable opportunity. A missing quote, stale USD price, unsupported token, non-allowlisted asset, gas cap breach, insufficient POL, failed simulation, or unhealthy-state change causes a skip. Discord remains intentionally unconfigured until ten confirmed profitable transactions.
