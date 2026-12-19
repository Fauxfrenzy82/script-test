# KRATOS Morpho Blue — Polygon integration

## Scope

This adapter targets Morpho Blue on Polygon PoS (chain ID 137), not Morpho Midnight and not the Base deployment. The official Morpho address registry lists the Polygon Blue core at `0x1bF0c2541F820E775182832f06c0B7Fc27A25f67`.

## Contract path

`KratosMorphoLiquidator.sol` uses Morpho Blue's native zero-fee flash loan:

1. Owner submits a market-parameter-bound liquidation plan.
2. The contract verifies the market ID against `idToMarketParams`, checks market borrow state, chain ID, token allowlists, fee tier and short deadline.
3. Morpho transfers the debt asset and invokes `onMorphoFlashLoan`.
4. The callback authenticates Morpho, the active callback payload, loan asset and amount.
5. The executor liquidates by debt shares, swaps only the collateral balance delta through one Uniswap V3 hop, and enforces minimum output and minimum net token profit.
6. Morpho pulls back the flash-loan principal after the callback. Any remaining loan-token balance is transferred to the configured executor owner after repayment. This is gross token surplus; the worker separately deducts actual receipt gas cost to calculate realised net USD profit.

The contract never discovers borrowers, computes health, quotes routes, estimates USD gas, or decides whether a trade is economically attractive. Those are worker responsibilities. Morpho's on-chain `liquidate` remains the final eligibility check.

## Worker integration boundary

Morpho's public Read API supports Polygon market listing and market/token/oracle reads without an API key. The public docs state that market-wide positions health is private-API-only. KRATOS therefore must not treat a small market sample or indexed position snapshot as complete borrower coverage. A production no-key liquidator needs a persistent Polygon event indexer for borrower discovery, then fresh on-chain market/position/oracle reads and an exact final transaction simulation before submitting any plan.

The first deployment stage is detection and read-only economic planning. The planner tests multiple repayment sizes, quotes direct and two-hop routes, applies slippage, and records a gas estimate explicitly labelled as non-exact until an executor is deployed and exact eth_estimateGas/eth_call checks can run. No wallet key is required for this planner and it never broadcasts.

## Safety

- No private key is committed to the repository.
- Deployment requires `DEPLOYER_PRIVATE_KEY` and `EXECUTOR_OWNER` at runtime.
- Keep `KRATOS_EXECUTION_ENABLED=false` until borrower discovery, seize-exact sizing, live route quoting, exact transaction simulation, receipt reconciliation, and contract review all pass.
- Do not deploy to Polygon until the fork tests, code review, market configuration checks, and owner address review pass.
- The owner must explicitly allowlist loan and collateral tokens before execution.
