# KRATOS Aave V3 liquidation executor (Polygon)

## Purpose

`src/KratosAaveLiquidator.sol` is a narrowly scoped execution contract for one atomic Aave V3 liquidation on Polygon PoS (chain ID 137).

It does not discover borrowers, calculate health factors, quote routes, or decide whether a liquidation is profitable. Those remain off-chain KRATOS responsibilities. The contract enforces the final on-chain constraints and reverts atomically if the liquidation, swap, flash-loan repayment, or minimum-profit condition fails.

## Verified protocol entrypoints

The deployment constants below are sourced from the maintained Aave address book and Uniswap's official Polygon deployment page:

| Component | Polygon address |
|---|---|
| Aave V3 PoolAddressesProvider | `0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb` |
| Aave V3 Pool (resolved from provider) | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` |
| Uniswap V3 SwapRouter | `0xE592427A0AEce92De3Edee1F18E0157C05861564` |

Sources:
- Aave maintained address book: https://github.com/aave-dao/aave-address-book/blob/main/src/ts/AaveV3Polygon.ts
- Aave Pool and flash-loan documentation: https://aave.com/docs/aave-v3/smart-contracts/pool
- Aave flash-loan flow: https://aave.com/docs/aave-v3/guides/flash-loans
- Uniswap official Polygon deployments: https://developers.uniswap.org/docs/protocols/v3/deployments/v3-polygon-deployments

The constructor takes the provider and router as explicit arguments. It checks Polygon chain ID and verifies that the provider, currently resolved pool, and router have deployed bytecode. It does not silently assume that an address from another chain is valid.

## Atomic execution

1. The owner submits a borrower, collateral asset, debt asset, debt amount, Uniswap fee tier, minimum swap output, minimum net profit, and a short deadline.
2. The contract checks the chain, asset allowlists, plan, deadline, fee tier, and active-pool state.
3. It resolves the current Aave Pool from the PoolAddressesProvider and requests `flashLoanSimple`.
4. The callback verifies the caller is the active Pool, the initiator is this contract, the asset and amount match, and the callback payload hash matches the active plan.
5. The contract calls Aave `liquidationCall` and receives underlying collateral (not aTokens).
6. It swaps only the collateral balance delta produced by this liquidation through the immutable Uniswap V3 router.
7. It checks that the actual debt-token balance covers principal, the callback-provided flash-loan premium, and the configured minimum profit.
8. Aave pulls principal plus premium. After the flash loan returns, the contract transfers only the realised debt-token profit to the owner and preserves pre-existing token dust.

## Security boundaries

- Polygon-only: chain ID 137 is checked at construction and execution.
- No arbitrary calldata, arbitrary target, delegatecall, or configurable router.
- Only the owner can execute, pause, change the asset allowlist, or transfer ownership.
- Only allowlisted collateral and debt tokens can be used.
- Only Uniswap V3 fee tiers 100, 500, 3000, and 10000 are accepted.
- Single-hop collateral-to-debt swaps only.
- A maximum 180-second execution deadline.
- Explicit minimum swap output and minimum debt-token surplus in base units, excluding transaction gas.
- Aave callback is bound to the active Pool, initiator, asset, amount, and exact payload hash.
- Token approvals are reset after use.
- Owner-only ERC-20 dust recovery is available only while no execution is active.
- Pre-existing debt and collateral balances are excluded from the liquidation proceeds and are preserved.
- Any failed step reverts the complete flash-loan transaction.

## What is deliberately not included

- No private key or signing logic is stored in Solidity.
- No automatic liquidation discovery or borrower enumeration.
- No public keeper rewards or permissionless third-party execution.
- No multi-hop route support, arbitrary router, bridge, or cross-chain call.
- No deployment, verification, or live transaction is performed by CI.

## Tests

The Foundry suite uses mock ERC-20, Aave Pool, PoolAddressesProvider, and Uniswap router contracts, including fuzzed amounts and flash-loan premium rates. It checks token surplus after the flash-loan premium (before transaction gas), preservation and owner recovery of pre-existing balances, approvals, owner restrictions, allowlists, pause state, fee tiers, deadline bounds, chain ID, callback authentication, and swap slippage.

`test/AavePolygonDeploymentFork.t.sol` checks the official Polygon addresses, deploys the executor on a local fork, and executes a one-USDC Aave flash-loan callback/repayment round trip against each listed reserve until one succeeds. It is skipped when `POLYGON_RPC_URL` is absent. These are simulated fork calls only; nothing is broadcast to Polygon. CI supplies the free, shared PublicNode HTTPS RPC endpoint, which is rate-limited and used only for latest-state reads.

Run from `fork-tests/`:

```bash
forge test --match-path 'test/KratosAaveLiquidator.t.sol' -vvv
POLYGON_RPC_URL=https://polygon-bor-rpc.publicnode.com forge test --match-path 'test/AavePolygonDeploymentFork.t.sol' -vvv
```

## Deployment gate

A deployment script is included at `script/DeployKratosAaveLiquidator.s.sol`. It requires `DEPLOYER_PRIVATE_KEY` and `EXECUTOR_OWNER` to be supplied at runtime, hard-checks Polygon chain ID 137, and uses the official Aave provider and Uniswap V3 router constants. No key is committed, and CI never invokes the script.

Example after the discovery and simulation gates below are satisfied:

```bash
cd fork-tests
export POLYGON_RPC_URL='https://polygon-bor-rpc.publicnode.com'
export DEPLOYER_PRIVATE_KEY='(supply securely in your shell; do not commit)'
export EXECUTOR_OWNER='(dedicated owner wallet or multisig address)'
forge script script/DeployKratosAaveLiquidator.s.sol:DeployKratosAaveLiquidator \\
  --rpc-url "$POLYGON_RPC_URL" --broadcast
```

The script only deploys the contract; it does not configure token allowlists, fund gas, or execute a liquidation. Do not run it until the discovery and simulation gates below are satisfied.

This is not approved for mainnet deployment merely because the unit tests pass. Before deployment, KRATOS must also provide:

1. A current Polygon borrower discovery source with an explicit freshness and completeness grade.
2. On-chain confirmation that the borrower's health factor is below 1 at the target block.
3. Exact collateral/debt pair, close-factor-aware debt amount, reserve flags, and available flash liquidity.
4. A fresh Uniswap quote and a route-specific `amountOutMinimum`.
5. A full fork simulation of the exact encoded plan and a conservative net-profit estimate after subtracting transaction gas and all protocol fees from the contract's pre-gas token surplus.
6. A dedicated execution wallet, token allowlist review, owner custody plan, and explicit human approval of the deployed bytecode and deployment transaction.

Aave positions are only liquidatable when their health factor is below 1; the condition must be rechecked at execution time. A positive off-chain estimate is not a guarantee that a transaction will succeed or be profitable.
