# KRATOS flash-loan executor

## Current capability

- `KratosFlashLoanExecutor.sol` is a reusable owner-operated executor.
- It supports Morpho Blue `flashLoan(address,uint256,bytes)` and Aave V3 `flashLoanSimple(address,address,uint256,bytes,uint16)`.
- It enforces owner-only initiation, token and target allowlists, authenticated provider callbacks, atomic repayment, minimum-profit checks, and owner-only token recovery.
- It does not discover or construct profitable routes. KRATOS must supply a pre-simulated list of allowlisted calls.
- The Python readiness scanner checks Polygon chain identity and provider bytecode only. It does not claim liquidity, profitability, or executor deployment. A separate live fork test now checks real Aave and Morpho callback/repayment behavior.

## Polygon provider policy

The Aave V3 Polygon Pool is configured as `0x794a61358D6845594F94dc1DB02A252b5b4814aD`.
Morpho Blue Polygon is configured to the official deployment `0x1bF0c2541F820E775182832f06c0B7Fc27A25f67`, and can be overridden with `MORPHO_BLUE_ADDRESS_POLYGON`. The scanner still checks live bytecode before marking the provider contract as present.

## Build and test

From `fork-tests/`:

```bash
forge build
forge test --match-path test/KratosFlashLoanExecutor.t.sol -vvv
python3 -m unittest discover -s tests -v
```

The mocked Solidity tests verify callback authentication, repayment, premiums, allowlists, owner gating, and atomic failure on insufficient profit. `test/PolygonFlashLoanFork.t.sol` separately forks Polygon mainnet through PublicNode and verifies an Aave V3 USDC flash loan plus Morpho Blue when sufficient idle USDC exists. The test is local to the fork and never broadcasts a transaction. Aave's current Polygon flash-loan premium is read from `FLASHLOAN_PREMIUM_TOTAL()` and checked against the executor's balance deduction; the fee is routed to Aave's treasury rather than retained by the Pool.

## Deploy (manual authorization required)

Do not place a deployer private key in source control. Configure these values only in a secure shell or secret manager:

- `KRATOS_DEPLOYER_PRIVATE_KEY`
- `KRATOS_EXECUTOR_OWNER`
- `AAVE_V3_POOL_ADDRESS`
- `MORPHO_BLUE_ADDRESS` (optional; only for a chain with a verified official deployment)

Then run a chain-specific Foundry deployment with `--broadcast` after checking the RPC chain ID and reviewing the deployment transaction. KRATOS currently does not deploy or broadcast automatically; its default remains read-only.
