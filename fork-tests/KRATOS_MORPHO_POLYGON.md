# KRATOS Morpho Blue — Polygon liquidation

## Scope

This adapter targets Morpho Blue on Polygon PoS (chain ID 137), at:

`0x1bF0c2541F820E775182832f06c0B7Fc27A25f67`

KRATOS no longer schedules Base, Ethereum, cross-chain or generic cross-DEX research. Morpho liquidation is the primary opportunity strategy.

## Discovery and evidence

Morpho's public Read API provides market and borrower-position pages, but a bounded API page is not a complete market-wide borrower health feed. KRATOS therefore combines:

- persistent market and borrower pagination;
- a persistent Morpho transaction/event indexer that discovers and remembers borrower addresses;
- current Polygon reads for market parameters, accrued debt, position shares/assets, IRM and oracle price;
- independent health recomputation at a verified Polygon block.

API health is never treated as authority to liquidate. The on-chain Morpho `liquidate` call is the final eligibility check.

## Economic planning

For each fresh unhealthy candidate, the planner evaluates multiple repay sizes, calculates seizure amounts using Morpho liquidation-incentive math, and quotes collateral-to-debt routes.

- Direct and two-hop routes are searched across configured fee tiers.
- A bounded three-hop search uses the configured stable/native intermediate assets.
- Quote calls are batched through Polygon Multicall3, with individual-call fallback.
- Slippage is applied to minimum output.
- Gas is priced at the current Polygon gas price and converted into debt-token units.
- Candidates are ranked first by current debt USD, then each repayment size is repriced with actual gas; only strictly positive post-gas outcomes qualify for execution.
- Live execution and administrative transactions are hard-capped at 300 Gwei. Research and fork simulation continue above the cap, but no transaction may be submitted.
- A positive plan never approves a market. Each market must be explicitly approved by the operator; KRATOS verifies its Morpho market ID, requires both assets to be allowlisted, and writes the market permission on-chain.

The planner is read-only. Its gas estimate is conservative but not an exact transaction estimate before the executor is deployed.

## Contract path

`KratosMorphoLiquidator.sol` uses Morpho Blue's native zero-fee flash loan:

1. Owner submits a market-parameter-bound liquidation plan.
2. The contract validates market ID/parameters, chain, loan and collateral tokens, route tokens, fee tiers, deadline and callback state.
3. Morpho transfers the debt asset and invokes `onMorphoFlashLoan`.
4. The callback authenticates Morpho, the active callback payload, loan asset and amount.
5. The executor liquidates by debt shares.
6. It swaps only the collateral balance delta through a validated one-, two- or three-hop Uniswap V3 exact-input path.
7. It enforces minimum output and a minimum debt-token surplus sufficient to cover the worker's gas budget plus one smallest token unit.
8. Morpho pulls back the flash-loan principal.
9. The remaining debt-token surplus is transferred to the configured executor owner.

The contract does not discover borrowers, compute health, quote routes, estimate USD gas or decide whether a trade is economically attractive. Those are worker responsibilities.

## Gas and profitability policy

- A hard 300 Gwei ceiling applies to live Polygon execution and administrative transactions. The configured environment value may lower, but never raise, this ceiling.
- Research and fork simulation continue above 300 Gwei; execution remains blocked until the live fee quote is at or below the ceiling.
- No arbitrary fixed-dollar minimum profit or percentage margin.
- No 1.5× profit-to-gas multiplier.
- No Morpho flash-loan fee buffer.
- The padded, transaction-specific gas estimate is reserved in the break-even calculation; it is not an extra profit multiple.
- Exact final calldata must pass `eth_estimateGas` and `eth_call`.
- Realised net USD is calculated from the canonical receipt's actual gas cost and the executor event's realised token surplus.
- Only positive realised net USD counts toward the ten-profit milestone.


**Deployment compatibility:** the registered Polygon V1 executor has an immutable 300 Gwei check. The V2 source may be uncapped at contract level, but the worker and administrative transaction paths enforce the same hard 300 Gwei ceiling. No new deployment is required or permitted merely to bypass that ceiling.

## Submission and receipt safety

A private Polygon transaction endpoint is required by default. Public Polygon RPC fallback is disabled unless `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=true` is explicitly set. Public fallback exposes signed transactions to the public mempool and increases liquidation competition/front-running risk.

Every broadcast transaction hash is stored immediately as `broadcast_pending`. The worker reconciles pending receipts before initiating another live Morpho transaction. A timeout does not discard the hash or permit an untracked retry.

## Deployment and activation

- No private key is committed to the repository.
- The owner address is derived from the configured Polygon execution key at runtime.
- Deployment requires the deployment feature flag, authenticated control request, exact confirmation, sufficient POL and Polygon chain verification.
- Live Morpho execution has a separate `KRATOS_MORPHO_EXECUTION_ENABLED` flag and defaults to false.
- The contract deploys paused. The owner must allowlist loan, collateral and route assets and explicitly allowlist each market on-chain before unpausing.
- The planner never auto-approves markets. A positive estimate is evidence for operator review, not authorization.

No contract has been deployed or live transaction submitted by the forensic remediation branch.
