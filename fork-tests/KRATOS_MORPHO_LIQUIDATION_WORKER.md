# KRATOS Polygon Morpho Blue liquidation worker

## Discovery

- Cursor-paginates the chain-wide Polygon Morpho Blue market feed (listed and unlisted) across all LLTV values, then pages borrower positions per market.
- Treats indexed API positions as candidate hints only.
- Re-reads market parameters, current borrower position, market debt totals, IRM rate and oracle price on Polygon.
- Reconstructs accrued debt with Morpho's Taylor-compounded interest approximation, evaluates LLTV health, validates both token symbols/decimals and prices distinct debt assets into USD.
- Persists candidate evidence, indexed block and verification block in Neon.
- The planner revalidates unhealthy candidates observed within the last seven days against current Polygon state before planning; stale evidence is only a priority hint, never current health authority.
- Runs on the independent `CONTINUOUS_MORPHO_REFRESH_SECONDS` schedule (default 120 seconds).

## Independent scheduler lanes

- Discovery scans up to 100 markets per pass and up to 25 event histories, using persisted cursors to rotate through the full Polygon market inventory.
- Discovery runs every 120 seconds by default; borrower pages can contain up to 1,000 positions per market.
- Planning reads the latest persisted candidates every 30 seconds by default, independently of discovery pagination.
- Exact simulation/execution checks existing plans every 15 seconds by default.
- Each lane has its own lock. A slow market/borrower pagination pass cannot prevent new plans from being generated.

## Evidence retention

- Research runs and domain tables retain the underlying scan and plan history.
- Routine scheduled-layer summary artifacts are sampled at five-minute intervals per layer; failures are retained immediately.
- Morpho planner artifacts are content-deduplicated so unchanged per-block evaluations do not create a new evidence object.
- Identical empty Merkl claim checks are heartbeated at most every five minutes; identical reward summaries deduplicate by content.

## Execution path

When `KRATOS_MORPHO_EXECUTION_ENABLED=true`, the worker:
1. Re-reads each candidate's position and current market state from Polygon.
2. Rejects positions that are no longer unhealthy.
3. Sizes a bounded partial repayment by debt shares and rounds assets up.
4. Computes the Morpho liquidation incentive factor and estimated seized collateral.
5. Tests repayment sizes and quotes collateral-to-debt and native POL-to-debt swaps across the currently supported Uniswap V3 fee tiers using Polygon QuoterV2.
6. Requires explicit USD token prices, slippage bounds, exact final gas estimation and strictly positive conservative net profit after gas. Live execution is hard-capped at 300 Gwei; discovery and fork simulation continue above the cap. No arbitrary USD profit floor or minimum margin applies.
7. Estimates gas, checks wallet funding, simulates the exact final calldata with `eth_call`, then signs and submits.
8. Waits for a receipt, parses the executor event, calculates realized net USD P/L after actual POL gas, and stores the transaction audit.
9. Counts only confirmed receipts with positive realized net USD profit toward the ten-transaction milestone.

The contract itself also checks Morpho market parameters, allowlisted assets, flash-loan callback authenticity, swap minimum output and minimum debt-token profit.

## Configuration required before live execution

- `POLYGON_RPC_URL`, `POLYGON_EXECUTION_PRIVATE_KEY`
- `KRATOS_MORPHO_EXECUTOR_ADDRESS` (may be resolved from the verified Neon deployment registry).
- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=true` and `KRATOS_MORPHO_AUTO_DEPLOY=true` enable the guarded one-time startup deployment path. The manager runs Foundry build/tests, verifies the signer/owner and POL funding, broadcasts, checks the receipt/bytecode, and records the deployment. It skips deployment if a verified registry record already exists.
- `MORPHO_ALLOWED_ASSETS`: comma-separated token addresses; startup sync is disabled unless `KRATOS_MORPHO_ALLOWLIST_SYNC_ENABLED=true`.
- `MORPHO_ALLOWED_MARKETS`: comma-separated market IDs; startup sync is disabled unless `KRATOS_MORPHO_ALLOWLIST_SYNC_ENABLED=true`.
- `KRATOS_MORPHO_ALLOWLIST_SYNC_ENABLED` (defaults false): explicit permission for startup allowlist transactions.
- `KRATOS_MORPHO_EXECUTION_ENABLED` (defaults false)
- `MORPHO_MAX_GAS_PRICE_WEI` defaults to 300,000,000,000 wei (300 Gwei). It may lower the cap but cannot raise it. The live fee quote and exact padded gas estimate are still fully priced into each transaction.
- `MORPHO_MAX_SLIPPAGE_BPS` and `MORPHO_REPAY_BPS`. Morpho Blue's native flash loan is fee-free; KRATOS adds no flash-loan fee buffer.
- Each loan and collateral token must be owner-allowlisted using authenticated `POST /morpho/allowlist` with JSON `{"assets":["0x..."]}`.
- Each market must be explicitly approved in the Neon market allowlist using authenticated `POST /morpho/market-allowlist` with JSON `{"market_ids":["0x..."],"enabled":true}`. Execution ignores all markets not explicitly approved.

## Authenticated operations

- `GET /morpho/execution-readiness` — control-token protected, checks chain, signer/owner, deployed bytecode, protocol/router addresses, gas limits and enable flag.
- `POST /morpho/allowlist` — control-token protected; sends owner-authorized token allowlist transactions and records them.
- `GET /morpho/market-allowlist` — control-token protected market approvals.
- `POST /morpho/market-allowlist` — control-token protected enable/disable of approved market IDs.
- `GET /morpho/profit-milestone` — counts canonical confirmed transactions with positive realized net USD P/L.
- `GET /morpho/candidates` — recent unhealthy discovery candidates.


**Executor compatibility:** the deployed Morpho V1 bytecode contains an immutable 300 Gwei check. The V2 contract may not have that immutable check, but the worker and every administrative transaction path enforce a hard 300 Gwei ceiling. No deployment may be used to bypass the worker-level cap.

## Safety boundary

No trade is sent unless the dedicated Morpho flag is true and every readiness check passes, including a verified executor registry record, an explicitly approved market, and both market tokens being allowlisted on the contract. An unhealthy candidate is not itself a profitable opportunity. A missing quote, stale USD price, unsupported token, non-allowlisted asset, insufficient POL, failed simulation, or unhealthy-state change causes a skip. Discord remains intentionally unconfigured until ten confirmed profitable transactions.
