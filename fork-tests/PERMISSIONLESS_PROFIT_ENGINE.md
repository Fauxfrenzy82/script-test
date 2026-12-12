# KRATOS Permissionless Profit Engine

## Purpose

Extend KRATOS from wallet-specific reward discovery into a Polygon-first engine that discovers, evaluates, simulates, and (only after explicit enablement) executes protocol-authorized public tasks that pay the caller.

The objective is **realized net profit**, not gross bounty volume. The engine must never treat protocol TVL, APR, campaign rewards, or an unverified preview as earned income.

## Scope and exclusions

- Initial production chain: Polygon PoS (chain ID 137).
- Keep Merkl wallet claims as a separate adapter and accounting lane.
- Keep permissionless harvests, keeper tasks, liquidation opportunities, and wallet-claim rewards separate in storage and UI.
- Do not restore cross-chain or cross-DEX arbitrage, bridges, or broad speculative pool scanning.
- A DEX swap may be considered only as a bounded settlement leg inside a separately approved atomic liquidation/harvest route; it is not an arbitrage strategy.
- Discovery and simulation are read-only. Live execution remains disabled until explicit operator configuration and per-lane safety checks pass.

## Opportunity lanes

### 1. Permissionless harvest caller fees (first priority)

Beefy is the first adapter because its strategy interface documents public `harvest()` and `harvest(address)` entrypoints, a `callReward()` preview on many strategies, and a fee split for the harvest caller. These properties are strategy-specific and must be verified against deployed bytecode and live state.

For each Polygon vault:
1. Discover active vault and resolve `strategy()`.
2. Verify chain ID, vault/strategy code, strategy-to-vault relationship, implementation/proxy details, and known strategy family.
3. Read `paused()`, `lastHarvest()`, `callReward()`, `native()`, token decimals, fee configuration, and relevant harvest constraints where available.
4. Verify caller-recipient semantics. Do not assume `msg.sender`, `tx.origin`, or an explicit recipient parameter are interchangeable.
5. Simulate the exact calldata from the configured execution account at latest state.
6. Estimate full transaction gas (including intrinsic/outer overhead), apply a conservative gas-price bound, value the exact payout token, and calculate net.
7. Reject no-op harvests, stale prices, unverified tokens, paused strategies, unsupported variants, and any candidate with uncertain recipient or payout semantics.
8. After a confirmed transaction, verify the actual reward-token balance delta and persist the receipt/log evidence.

Never use a fixed caller-fee percentage as a payout estimate. Prefer on-chain `callReward()` and decode actual fee events / balance changes.

### 2. Other keeper and maintenance bounties

Add protocol adapters only when primary documentation and deployed contracts establish all of:
- permissionless caller access;
- an explicit caller payment or economically valuable caller entitlement;
- on-chain preconditions that can be checked before submission;
- a verifiable payout recipient and amount.

Candidate task families:
- order execution and expiry settlement;
- stale-state refreshes and protocol maintenance;
- auction/settlement finalization;
- expired position cleanup where a caller bounty is explicitly paid;
- public reward distribution / fee processing tasks.

A public function without a caller payment is not a bounty. A protocol's general TVL or APR is not evidence of keeper income. Maintain a per-adapter allowlist of contract addresses, ABI signatures, deployment/proxy provenance, supported versions, and source URLs. No arbitrary contract calls.

### 3. Liquidation incentives (separate, capital-aware lane)

Monitor Polygon lending protocols for positions that become liquidatable. A liquidation is permissionless, but the liquidator generally must repay debt and receives discounted collateral; this is not a free claim.

Evaluate two modes:
- **Prefunded mode:** use only explicitly capped available wallet capital.
- **Atomic flash-liquidity mode:** consider only if a reputable, supported flash-liquidity source can fund repayment and the entire repayment, seizure, conversion, and loan repayment sequence is atomic.

For every candidate, calculate seized collateral at protocol oracle rules, liquidation bonus, protocol fee, debt repayment, swap/settlement costs, flash-loan premium, full gas, price impact, slippage, and conservative unwind value. Simulate the exact transaction. Do not submit if any leg can leave unhedged debt or inventory, if oracle freshness is uncertain, or if net after all costs is below threshold. No cross-chain liquidations.

### 4. Wallet-claim and campaign rewards

Keep Merkl and future direct-claim adapters distinct from keeper/harvest income:
- verify wallet-specific eligibility and proof;
- verify claim contract, chain, token, amount, expiry, and claimed state;
- simulate the exact claim;
- compare claim value against gas;
- verify actual token receipt after confirmation.

Quest points, protocol catalogues, campaign budgets, and generic user reward totals are not claimable wallet balances.

### 5. Protocol fee / public distribution tasks

Investigate fee-claim, reward-distribution, and batch-processing functions only where the contract explicitly allocates a share to the caller. Exclude functions that merely forward protocol revenue to a treasury or pay a fixed operator.

## Profitability model

For every opportunity, persist the raw inputs and compute:

```
gross_value_usd = verified_payout_amount * conservative_token_price
network_gas_usd = gas_limit * max_fee_per_gas * POL_USD
flash_fee_usd = verified_flash_principal * verified_flash_fee
swap_cost_usd = price_impact + pool_fee + slippage_bound
other_costs_usd = explicit adapter costs
net_expected_usd = gross_value_usd
                   - network_gas_usd
                   - flash_fee_usd
                   - swap_cost_usd
                   - other_costs_usd
```

Use conservative executable prices, not last-trade or untrusted API spot prices. If the payout token is illiquid, unpriced, transfer-restricted, or cannot be sold within a defined impact bound, classify it as unpriced and do not auto-execute.

Require:
- positive net after a configurable absolute minimum profit;
- a configurable net/gas multiple;
- fresh quote and oracle data;
- simulation success at the latest state;
- a gas ceiling and daily spend cap;
- a per-transaction loss cap;
- duplicate prevention and nonce management;
- cooldowns and bounded retry policy;
- a kill switch and execution pause on anomalous revert rates.

Do not optimize for maximum gross reward. Rank by conservative expected net, probability of successful inclusion, competition/latency, capital lock-up, and downside.

## Execution architecture

Create an isolated subsystem with adapter boundaries:

- `harvest_intelligence.py`: discover and score public harvest opportunities.
- `keeper_intelligence.py`: protocol-specific keeper task discovery.
- `liquidation_intelligence.py`: health-factor monitoring and liquidation simulation.
- `permissionless_execution.py`: shared simulation, signing, submission, receipt verification, and limits.
- `profitability.py`: common conservative cost and payout model.
- `tests/`: deterministic unit tests and fork tests per adapter.

The shared executor must not accept arbitrary target/calldata from discovery. It accepts only typed opportunities emitted by an enabled adapter and checked against an allowlist.

## Persistence model

Create dedicated records rather than overloading APR estimates or Merkl claims:

- `rewards.permissionless_opportunities`: adapter, protocol, chain, target, function, recipient semantics, raw preview, source evidence, state and freshness.
- `rewards.permissionless_assessments`: gross, gas, other costs, expected net, confidence, simulation result, rejection reason and source block.
- `rewards.permissionless_executions`: tx hash, nonce, submitted/confirmed/reverted state, receipt gas, emitted payout, actual wallet token delta, realized net and confirmation block.
- `rewards.permissionless_adapter_health`: last success, last error, schema/version changes, supported contract count and stale-data status.

Use unique keys for chain + protocol + target + function + block/state fingerprint to prevent duplicate submissions. Keep the raw evidence payload for auditability.

## Scheduler and UI

Add independent scheduler lanes with locks and bounded intervals:
- harvest discovery and assessment;
- keeper discovery and assessment;
- liquidation monitoring;
- execution receipt reconciliation.

Do not run a simulation or execution in the same worker lock as wallet claims. Do not add live execution to the schedule until the adapter has passed fork tests and operator enablement.

The Rewards interface should expose:
- available opportunities (not earnings);
- expected gross, gas, expected net and confidence;
- eligibility / permissionless status;
- simulation verdict and exact rejection reason;
- execution state;
- realized payout and realized net after confirmation.

The headline earnings metric must use confirmed realized net only. Pending transactions, expected rewards, and unpriced tokens must never be counted as profit.

## Delivery gates

1. Read-only discovery and evidence persistence.
2. Unit tests for fee math, decimals, token identity, recipient semantics, and rejection conditions.
3. Polygon fork tests against multiple live strategy variants and no-op / paused / reverted cases.
4. Verify actual caller balance delta and receipt accounting in tests.
5. Render staging with execution disabled; inspect DB rows and Rewards UI.
6. Enable live execution only after operator review of tested adapters, wallet balance, spend caps, and explicit execution configuration.

## Evidence references

- Beefy strategy interface and caller reward description: https://docs.beefy.finance/developer-documentation/strategy-contract
- Beefy fee breakdown: https://docs.beefy.finance/ecosystem/beefy-bulletins/beefy-finance-fees-breakdown
- Beefy API fee fields: https://docs.beefy.finance/developer-documentation/beefy-api
- Aave liquidation mechanics: https://aave.com/faq
- Aave V3 liquidation overview: https://aave.com/docs/aave-v3/overview
