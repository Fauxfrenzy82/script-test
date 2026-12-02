# Beefy harvest fork test

This service runs the Beefy strategy harvest test against a throwaway local Ethereum mainnet fork. It does **not** submit a transaction to mainnet.

## Render web service

Create a Docker web service from this repository with:
- Root directory: `fork-tests`
- Dockerfile: `./Dockerfile`
- Health check path: `/health`
- Plan: Free is sufficient for the HTTP wrapper and one-off test run (subject to Render's current free-service limits).

Required environment:
- `BEEFY_RPC_URL`: Ethereum mainnet RPC URL
- `BEEFY_STRATEGY`: strategy contract address (default in `render.yaml` is USDf/USDC Convex)
- `WARP_SECONDS`: optional, defaults to 3600 in the Solidity test

The process starts the test once when the container boots, then remains available as a normal web service. A redeploy/restart runs the test again.

## HTTP endpoints

- `GET /health`: Render health check
- `GET /status`: test state, timestamps and exit code
- `GET /logs`: captured Forge trace and Solidity harvest log

The detailed Solidity log is written to `logs/beefy-harvest.log`; Forge stdout/stderr is written to `logs/forge-output.log`.

## Local run

```bash
export BEEFY_RPC_URL=...
export BEEFY_STRATEGY=0x3b7434ecaedD847fE2eF872dAf18094F4f386031
forge test --match-path test/BeefyHarvest.t.sol -vvvv
```
