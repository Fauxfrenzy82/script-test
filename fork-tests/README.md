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
- Secret `BEEFY_RPC_URL`: RPC for the chain your Beefy,µÉÑä¥Ì½