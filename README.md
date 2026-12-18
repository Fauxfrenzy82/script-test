# KRATOS — Polygon-first DeFi Profit Engine

KRATOS is a Polygon-first DeFi profit engine. It discovers wallet-specific rewards and other executable value, verifies eligibility and transaction economics, then executes only through explicit safety gates. Research collectors remain evidence sources—not the product's objective.

## Network model

- Polygon (chain ID 137) is the default active research network.
- Ethereum (chain ID 1) remains available through the persistent network selector.
- The active network is stored in Neon and survives worker restarts.
- Historical observations and artifacts from both networks remain preserved; switching never deletes or rewrites evidence.
- The active network controls the Beefy fork-test target and its economic valuation. Broad catalogue discovery remains multi-chain.
- Ethereum-specific Liquity V2 tests are explicitly skipped while Polygon is active.
- A chain-specific Beefy strategy is mandatory for simulation. Polygon resolves it from a chain-validated active vault or an explicit Polygon strategy; an Ethereum strategy is never reused on Polygon. Automatic selection is a test target, not a profitability claim.

## Runtime architecture

- Render worker: Polygon WebSocket newHeads stream drives reward scans. Merkl reconciliation defaults to 15 seconds, profitability checks to 30 seconds, Beefy caller-reward reassessment to 45 seconds, and wallet diagnostics to 5 minutes. WebSocket reconnects automatically; HTTP eth_blockNumber polling every 2 seconds is the fallback.
- Neon PostgreSQL: append-only evidence store, including persistent system settings.
- Foundry: isolated fork simulations only. No live transaction submission or wallet private keys.
- KRATOS Research Atlas: Vercel dashboard with live active-network status and an authenticated Polygon/Ethereum switch.
- GitHub Actions: repository workflows validate code and provide best-effort Render keepalive pings; keepalive is not a research clock. Continuous scan health and latest Polygon block are exposed through /status.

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


## Profit engine execution boundary

- Wallet income, not campaign budgets or arbitrary DEX notional, is the primary output.
- The current live-execution adapter is Polygon Merkl wallet rewards (chain ID 137). It fetches wallet-specific amounts and Merkle proofs, simulates the distributor claim from the earning wallet, estimates gas, prices reward tokens and POL, and checks net value before a claim can be broadcast.
- A claim is sent by the earning wallet itself. Claimed reward tokens remain in that same execution wallet; no treasury sweep is performed in this phase. Treasury separation is deferred until realised profit exceeds $200 and is explicitly approved.
- Live execution is OFF by default. Required live variables: `POLYGON_EXECUTION_PRIVATE_KEY` and `KRATOS_EXECUTION_ENABLED=true`. `REWARD_WALLET_ADDRESS` is optional; if blank, the worker derives the public address locally from the key. If provided, it must match. The private key remains only in Render secrets.
- Additional controls: `KRATOS_MIN_NET_CLAIM_USD` (default $0.05), `KRATOS_MAX_CLAIM_GAS_USD` (default $0.10), `KRATOS_MAX_PRIORITY_FEE_WEI`, and `KRATOS_TX_RECEIPT_TIMEOUT_SECONDS`.
- The executor verifies RPC chain ID, signer/wallet equality, distributor and token bytecode, Merkle proof shape, exact claim simulation, gas affordability, and profitability. Claimed tokens remain in the execution wallet. Missing price, stale price, missing proof, unknown token, insufficient gas or non-positive net value fails closed.
- Reward execution has its own 5-minute scheduler and shares a lock with reward discovery. It writes transaction receipts and received token deltas as run artifacts.
- Merkl is the first execution adapter, not universal execution coverage. Other reward protocols, airdrop claim contracts, staking distributions, harvesters, liquidations and cross-chain delivery need source-specific adapters and transaction simulations before they can execute.


## Continuous Polygon rewards stream

The worker subscribes to Polygon eth_subscribe(newHeads) over POLYGON_WSS_RPC_URL (default public WebSocket endpoint). Every new block updates the stream heartbeat and drives independently debounced reward lanes: Merkl wallet/opportunity reconciliation every 15 seconds, claim profitability re-assessment every 30 seconds, Beefy permissionless-harvest re-assessment every 45 seconds, and wallet diagnostics every 5 minutes. If WebSocket connectivity is unavailable, the watcher falls back to POLYGON_RPC_URL eth_blockNumber checks every 2 seconds and reconnects with exponential backoff. This is continuous block-triggered processing, not a minute-based cron. Merkl itself publishes indexed reward roots on its own cadence, so KRATOS cannot force upstream Merkl data to change faster; it detects newly published data on the next reconciliation. The stream is read-only and does not sign or broadcast transactions.


## Morpho Blue on Polygon

The worker now includes public Morpho Blue market intelligence on Polygon (chain ID 137), separately from the existing Base market research. It verifies the official Polygon Morpho Blue core bytecode, samples market state/liquidity/realized APY and token valuation, and records indexer lag and quality flags. The public Morpho Read API does not expose market-wide borrower health lists without private API access, so this research lane does not claim complete borrower discovery or enable liquidation execution.

A separate Polygon Morpho executor uses Morpho Blue's native zero-fee flash loan, validates market parameters against the core contract, liquidates by debt shares, swaps only the collateral balance delta through one Uniswap V3 hop, and enforces minimum output and minimum realised token profit. The worker still needs a persistent on-chain borrower event indexer, fresh accrued position/oracle reads, seize-exact sizing, route quotes, exact transaction simulation, and receipt reconciliation before it can submit a liquidation plan.

See [fork-tests/KRATOS_MORPHO_POLYGON.md](fork-tests/KRATOS_MORPHO_POLYGON.md). The executor is not deployed, live execution remains gated off, and no Polygon transaction is broadcast by this integration.

## Autonomous contract deployment

KRATOS includes an authenticated Polygon deployment controller for its Aave V3 and Morpho Blue execution contracts. It runs a fresh build and target unit tests, checks chain ID and deployer/owner configuration, broadcasts only after an explicit deployment confirmation, verifies deployed bytecode, and records the verified address in Neon. The deployment feature is disabled by default and separate from live execution. See [the deployment controller guide](fork-tests/KRATOS_CONTRACT_DEPLOYMENT.md).
