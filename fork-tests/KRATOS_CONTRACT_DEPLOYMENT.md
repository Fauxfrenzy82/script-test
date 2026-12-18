# KRATOS contract deployment controller

## Purpose

KRATOS can deploy its own reviewed execution contracts through an authenticated control endpoint. The first supported targets are the Polygon Aave V3 executor and Polygon Morpho Blue executor. This controller is deliberately separate from the research loop: research cycles never deploy contracts.

## Runtime configuration

Set these values on the Render worker:

- `POLYGON_RPC_URL`: Polygon RPC endpoint (chain ID must be 137).
- `POLYGON_EXECUTION_PRIVATE_KEY`: dedicated deployer EOA key. Keep it in Render secrets only; never commit it.
- `EXECUTOR_OWNER`: reviewed owner address for the deployed executor. Prefer a hardware-backed multisig; do not point this at an ephemeral worker address.
- `CONTROL_TOKEN`: strong secret protecting control endpoints.
- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=true`: explicit deployment feature switch. The blueprint default is false.
- `KRATOS_EXECUTION_ENABLED` remains a separate switch and must stay false until the liquidation pipeline is fully integrated and audited.

The deployer EOA must hold enough POL for deployment gas. Deployment readiness reports the wallet address and native balance, never the key.

## Endpoints

All control endpoints require `Authorization: Bearer $CONTROL_TOKEN`.

- `GET /contracts/deployment-readiness`: RPC, chain, deployer, owner, funding and feature-flag checks for both supported contracts.
- `GET /contracts/deployments`: verified contract registry.
- `POST /contracts/deploy` with `{"contract":"morpho","mode":"preflight"}`: read-only preflight; does not compile or broadcast.
- `POST /contracts/deploy` with `{"contract":"morpho","confirmation":"DEPLOY_POLYGON_MAINNET"}`: compiles, reruns the target unit tests, verifies Polygon chain ID, broadcasts the deployment, checks the receipt and deployed runtime bytecode, then registers the address and bytecode hash in Neon. Use `"aave"` for the Aave executor.

The exact confirmation phrase, feature switch, authenticated request, funded deployer, valid owner, and Polygon chain check are all mandatory. A process-local lock prevents two simultaneous deployment requests.

## Safety boundaries

- CI only compiles and tests; it never broadcasts.
- Render starts with deployments disabled.
- Research does not autonomously deploy or execute liquidations.
- Deploying an executor is not the same as enabling it to trade. `KRATOS_EXECUTION_ENABLED=false` remains independent.
- Contract deployment is a real Polygon transaction and spends POL. Do not enable the deployment switch or send the confirmation request until the owner, wallet, bytecode, tests and gas budget have been reviewed.
- This is a guarded first deployment controller, not a timelocked on-chain governance system or an audited custody solution.
