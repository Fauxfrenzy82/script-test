# KRATOS contract deployment controller

## Purpose

KRATOS can deploy its reviewed Polygon Aave V3 and Morpho Blue execution contracts through an authenticated control endpoint. Deployment is deliberately separate from the research loop.

## Runtime configuration

- `POLYGON_RPC_URL`: Polygon RPC endpoint (chain ID must be 137).
- `POLYGON_EXECUTION_PRIVATE_KEY`: deployer EOA key. Keep it in Render secrets only; never commit it.
- `CONTROL_TOKEN`: strong secret protecting control endpoints.
- `KRATOS_CONTRACT_DEPLOYMENTS_ENABLED=true`: explicit deployment feature switch. It defaults to false.
- `KRATOS_EXECUTION_ENABLED` remains a separate switch and must stay false until the liquidation pipeline is fully integrated and audited.

**Owner policy:** KRATOS derives the public address from `POLYGON_EXECUTION_PRIVATE_KEY` at runtime and uses that same address as `EXECUTOR_OWNER`. No separate owner variable or manually supplied address is needed. The private key itself is never returned or logged by the readiness endpoint.

This makes the deployer wallet the contract's privileged owner. Anyone who obtains that key can control the contract's owner-only functions and any assets recoverable by them. A dedicated deployer/owner wallet limits exposure; a multisig is safer but is not the current configured policy. The wallet must hold enough POL for deployment gas.

## Endpoints

Control endpoints require `Authorization: Bearer $CONTROL_TOKEN`.

- `GET /contracts/deployment-readiness`: RPC, chain, derived owner/deployer address, funding and feature-flag checks.
- `GET /contracts/deployments`: verified contract registry.
- `POST /contracts/deploy` with `{"contract":"morpho","mode":"preflight"}`: read-only preflight.
- `POST /contracts/deploy` with `{"contract":"morpho","confirmation":"DEPLOY_POLYGON_MAINNET"}`: rebuilds, reruns target unit tests, broadcasts, verifies receipt and runtime bytecode, then records the deployment in Neon. Use `"aave"` for Aave.

The deployment feature flag, exact confirmation phrase, authenticated request, funded deployer, and Polygon chain check are mandatory. A process-local lock prevents simultaneous deployment requests.

## Safety boundaries

- CI only compiles and tests; it never broadcasts.
- Render starts with deployments disabled.
- Research does not autonomously deploy or execute liquidations.
- Deploying an executor is not the same as enabling it to trade. `KRATOS_EXECUTION_ENABLED=false` remains independent.
- Deployment is a real Polygon transaction and spends POL. This controller is not a timelocked governance system or an audited custody solution.
