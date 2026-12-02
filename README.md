# Fork tests: Liquity v2 `batchLiquidateTroves` + Beefy `strategy.harvest`

Foundry fork tests with very verbose logging. Everything runs against a throwaway local fork, nothing is sent on-chain.

## Setup (once)

```bash
git init && forge install foundry-rs/forge-std
git add . && git commit -m "fork tests"
# push to GitHub
```

GitHub repo -> Settings -> Secrets and variables -> Actions:
- Secret `MAINNET_RPC_URL`: archive-capable Ethereum mainnet RPC (Alchemy/Infura/etc.)
- Secret `BEEFY_RPC_URL`: RPC for the chain your Beefy strategy is on
- Variable `BEEFY_STRATEGY`: strategy contract address

Actions tab -> `fork-tests` -> Run workflow. Logs are printed (forge `-vvvv` traces) and uploaded as an artifact (`logs/`).

## Local run

```bash
export MAINNET_RPC_URL=...
forge test --match-path test/LiquityLiquidate.t.sol -vvvv

export BEEFY_RPC_URL=... BEEFY_STRATEGY=0x...
forge test --match-path test/BeefyHarvest.t.sol -vvvv
```

## Render

`render.yaml` defines a cron job built from the `Dockerfile`. Create a Blueprint from the GitHub repo, then fill in the env vars in the dashboard. Render logs show the forge output. GitHub Actions is the simpler path; Render is only worth it if you want it on Render's schedule.

## Knobs

Liquity: `FORK_BLOCK`, `LIQ_BRANCH` (0 ETH, 1 wstETH, 2 rETH), `MAX_SCAN`, `START_DROP_BPS`, `DROP_STEP_BPS`, `MAX_DROP_BPS`.
Beefy: `BEEFY_FORK_BLOCK`, `WARP_SECONDS`, `BLOCK_TIME`.

## GitHub integration write test

README updated through the connected GitHub integration on 2026-12-02.
