# KRATOS Polygon contract deployment controller

## Purpose

KRATOS supports controlled deployment of its Polygon Aave V3 and Morpho Blue liquidation contracts. Generic Morpho cross-DEX arbitrage is not an active deployment target.

Deployment is separate from research and separate from live execution.

## Runtime configuration

- `POLYGON_EXECUTION_PRIVATE_KEY`: deployer/signer secret stored in Render only.
- `CONTROL_TOKEN`: protects deployment and control endpoints.
- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=false`: deployment feature switch; defaults off.
- `KRATOS_MORPHO_AUTO_DEPLOY=false`: automatic Morpho deployment remains off.
- `POLYGON_PRIVATE_TX_RPC_URL` plus `POLYGON_PRIVATE_TX_CHAIN_ID=137`: required for default live liquidation submission.
- `KRATOS_ALLOW_PUBLIC_TX_FALLBACK=false`: public-mempool fallback is disabled by default.
- `KRATOS_MORPHO_EXECUTION_ENABLED=false`: Morpho live execution remains a separate switch.
- `KRATOS_AAVE_EXECUTION_ENABLED=false`: Aave live execution remains separately gated.
- Morpho V2 has no fixed transaction Gwei ceiling; liquidation must remain strictly profitable after the full live gas charge. Deployment still requires wallet funding and a valid network fee quote.

The owner address is derived from the configured Polygon execution key at runtime and checked against the contract owner. No separate manually supplied owner address is required. The private key is never returned by readiness endpoints or written to evidence.

The deployer wallet is a privileged contract owner. Anyone obtaining its key can control owner-only functions and recoverable assets. A dedicated, low-balance deployer wallet or multisig is safer than reusing a wallet with substantial funds.

## Endpoints

Control endpoints require `Authorization: Bearer $CONTROL_TOKEN`.

- `GET /contracts/deployment-readiness`: RPC, chain, derived owner/deployer address, funding and feature-flag checks.
- `GET /contracts/deployments`: verified deployment registry.
- `GET /morpho/execution-readiness`: full execution preflight, including private submission, owner, bytecode, on-chain allowlists and paused state.
- `GET /morpho/market-allowlist` and authenticated `POST /morpho/market-allowlist`: inspect or explicitly approve/revoke Morpho markets on-chain.
- Authenticated `POST /morpho/executor-pause` with `{"paused":true|false}`: pause or unpause; unpause is blocked until all other readiness gates pass.
- `POST /contracts/deploy` with `{"contract":"morpho","mode":"preflight"}`: read-only preflight.
- `POST /contracts/deploy` with `{"contract":"morpho","confirmation":"DEPLOY_POLYGON_MAINNET"}`: uses the prebuilt CI artifact, estimates deployment gas, checks wallet balance and gas ceiling, broadcasts, parses Foundry's broadcast record, waits for canonical confirmations, verifies runtime bytecode/owner/router/Morpho address, then records the deployment in Neon.
- Use `"aave"` for the Aave V3 liquidation executor.

The deployment feature flag, exact confirmation phrase, authenticated request, funded deployer and Polygon chain check are mandatory. A process-local lock prevents simultaneous deployment requests.

## Morpho activation sequence

1. Run the read-only Morpho event indexer and borrower discovery; inspect the current market and borrower evidence.
2. Dry-run candidate sizes and routes. A positive estimate is evidence, not market approval or a guarantee of realised profit.
3. Deploy the Morpho liquidation executor only after source review, CI, fork tests, deployment gas preflight and owner verification.
4. Configure the loan, collateral and route-token allowlists on-chain.
5. Explicitly approve each Morpho market on-chain after its market ID and both assets are verified.
6. Configure and verify the private Polygon transaction endpoint; public-mempool fallback remains off by default.
7. Keep the executor paused until all signer, owner, bytecode, market, token and submission checks pass; then use `POST /morpho/executor-pause` with `{"paused":false}` to unpause.
8. Enable `KRATOS_MORPHO_EXECUTION_ENABLED=true` only after readiness is green.
9. For every candidate, re-read live state, run exact `eth_estimateGas` and final `eth_call`, and broadcast only when conservative estimated net profit is positive.

The existing V1 executor still has its 300 Gwei check in deployed bytecode. The V2 source removes it, but a new contract address must be explicitly deployed and verified. Morpho's native flash loan has no protocol fee; transaction gas is paid in POL and must be covered by conservative liquidation proceeds.

## Safety boundaries

- CI only compiles and tests; it never broadcasts or deploys.
- Render starts with deployment and live execution disabled.
- Research does not autonomously deploy or execute liquidations.
- Deploying an executor does not enable trading.
- Every live transaction must be tracked from broadcast hash through canonical receipt reconciliation.
- Public RPC submission fallback is disabled by default. It can be explicitly enabled, but exposes signed transactions to the public mempool and may increase front-running risk.
- Deployment and execution are real Polygon actions and spend POL. This controller is not a timelocked governance system or audited custody solution.
