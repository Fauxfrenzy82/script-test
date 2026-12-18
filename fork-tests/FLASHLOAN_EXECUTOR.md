# KRATOS flash-loan executor and Aave liquidation module

## Contract architecture

- `KratosFlashLoanExecutor.sol` is the single Polygon-only flash-loan engine. It supports Morpho Blue and Aave V3.
- `KratosAaveLiquidationModule.sol` is a strategy module, not a second flash-loan receiver. It can only be called by the configured executor.
- The executor supplies debt tokens to the module through an explicit ERC-20 approval.
- The module calls Aave `liquidationCall`, receives underlying collateral, swaps only the collateral balance delta through the immutable Uniswap V3 router, and returns the complete debt-token balance delta to the executor.
- The executor checks the flash-loan repayment and minimum profit, approves the provider, and transfers realised surplus to its owner.

This separation keeps flash-loan provider settlement in one contract while allowing strategy-specific modules to be added without creating competing flash-loan engines.

## Executor protections

- Polygon chain ID 137 is checked at construction and execution.
- Configured Morpho and Aave providers must have deployed bytecode.
- Owner-only initiation, target/token allowlists, pause control, and owner-only token recovery.
- Reentrancy guard covers the complete flash-loan callback and target-call sequence.
- Callback caller, provider kind, initiator, asset, amount, and exact callback payload hash are authenticated.
- Token and target allowlists require deployed contract code.
- ERC-20 approvals are reset before and after use.
- Pre-existing profit-token balances are protected. When the profit token differs from the borrowed asset, the borrowed asset balance must independently cover principal and premium.
- The configured minimum profit is measured in token base units after flash-loan repayment but before the external transaction's gas cost.

## Aave liquidation module protections

- Constructor binds the module to the exact Aave Pool configured in the executor and to the executor's owner.
- Only the executor may invoke liquidation.
- Separate collateral/debt token allowlist.
- Aave receives underlying collateral, not aTokens.
- Only the collateral received during the current liquidation is swapped; pre-existing collateral dust is preserved.
- Only Uniswap V3 single-hop fee tiers 100, 500, 3000, and 10000 are accepted.
- Short execution deadline (maximum 180 seconds) and explicit minimum swap output.
- Actual swap output is verified using debt-token balance deltas rather than trusting only the router's return value.
- Any unused flash-loan principal caused by Aave's close-factor cap is returned to the executor.
- Token approvals are reset and module dust is preserved.

## Required owner configuration

For an Aave liquidation, the executor owner must configure:

1. `allowedToken[debtAsset] = true` on the executor.
2. `allowedTarget[debtAsset] = true` and `allowedTarget[liquidationModule] = true` on the executor.
3. `allowedAsset[debtAsset] = true` and `allowedAsset[collateralAsset] = true` on the module.

The off-chain planner must build this exact call sequence:

1. Call `debtAsset.approve(liquidationModule, debtToCover)` from the executor.
2. Call `liquidationModule.executeLiquidation(plan)` from the executor.

Then call `executeAaveFlashLoanSimple(debtAsset, debtToCover, debtAsset, minProfit, calls)`.

The module returns all debt-token proceeds and unused principal to the executor. The executor performs final flash-loan settlement. The planner must account for gas separately; the contract's token-profit threshold is not a guarantee of positive net profit after gas.

## Provider readiness and current limits

The Python readiness scanner checks Polygon chain identity and provider bytecode only. It does not enumerate Aave borrowers, calculate health factors, determine close factors, quote liquidation routes, or establish liquidity/profitability. Provider presence is not proof of an executable opportunity.

The next off-chain layer must:
- Build a borrower registry from a reliable source and disclose historical scan coverage.
- Re-read each candidate's current health factor and reserve configuration at the target block.
- Respect Aave close-factor rules, eMode, reserve flags, and actual available flash liquidity.
- Simulate the exact executor call sequence against a Polygon fork.
- Quote the exact Uniswap route and subtract flash-loan premium, swap fees, gas, and failure risk.
- Persist evidence and keep broadcast disabled until a candidate is independently verified.

## Polygon deployments

- Aave V3 Pool: `0x794a61358D6845594F94dc1DB02A252b5b4814aD`
- Morpho Blue: `0x1bF0c2541F820E775182832f06c0B7Fc27A25f67`
- Uniswap V3 SwapRouter: `0xE592427A0AEce92De3Edee1F18E0157C05861564`
- Native USDC: `0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359`

## Build and test

From `fork-tests/`:

```bash
forge build
forge test --match-path test/KratosFlashLoanExecutor.t.sol -vvv
forge test --match-path test/KratosAaveLiquidationModule.t.sol -vvv
POLYGON_RPC_URL=https://polygon-bor-rpc.publicnode.com forge test --match-path test/PolygonFlashLoanFork.t.sol -vvv
python3 -m unittest discover -s tests -v
```

The Polygon fork tests are local simulations only. They verify live provider callbacks and module deployment, and never broadcast transactions.

## Deployment

The deployment script requires:
- `KRATOS_DEPLOYER_PRIVATE_KEY`
- `KRATOS_EXECUTOR_OWNER`
- `AAVE_V3_POOL_ADDRESS`
- Optional `MORPHO_BLUE_ADDRESS`
- Optional `UNISWAP_V3_SWAP_ROUTER_ADDRESS` (defaults to the official Polygon router)

It deploys the universal executor and, when an Aave Pool is configured, the liquidation module. It automatically allowlists the module only if the deployer is also the configured owner. Otherwise, the owner must explicitly allowlist the module and configure token permissions.

No deployment or transaction broadcast has been performed. Keep the owner as a dedicated Safe/multisig where practical.
