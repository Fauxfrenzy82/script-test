# Fork tests: Liquity v2 `batchLiquidateTroves` + Beefy `strategy.harvest`

Foundry fork tests with verbose logging. Tests run against throwaway local forks; they do not submit transactions to mainnet.

## Required GitHub Actions secrets and variables

- Secret `MAINNET_RPC_URL`: archive-capable Ethereum mainnet RPC.
- Secret `BEEFY_RPC_URL`: RPC for the chain hosting the Beefy strategy.
- Variable `BEEFY_STRATEGY`: Beefy strategy contract address.

## Run locally

```bash
forge install foundry-rs/forge-std
export MAINNET_RPC_URL=...
forge test --match-path test/LiquityLiquidate.t.sol -vvvv

export BEEFY_RPC_URL=... BEEFY_STRATEGY=0x...
forge test --match-path test/BeefyHarvest.t.sol -vvvv
```

## Deployment

`render.yaml` defines an optional Render cron job. GitHub Actions is the primary workflow; use the Actions tab to run `fork-tests` manually or on its configured six-hour schedule.

## Configuration

Liquity: `FORK_BLOCK`, `LIQ_BRANCH`, `MAX_SCAN`, `START_DROP_BPS`, `DROP_STEP_BPS`, `MAX_DROP_BPS`.
Beefy: `BEEFY_FORK_BLOCK`, `WARP_SECONDS`, `BLOCK_TIME`.
