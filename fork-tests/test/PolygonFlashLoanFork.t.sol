// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosFlashLoanExecutor.sol";

interface IPolygonTokenBalance {
    function balanceOf(address account) external view returns (uint256);
}

/// @notice Live, read-only-fork validation of real Polygon provider callbacks.
/// @dev No transaction is broadcast. Aave premium is funded only inside the fork.
contract PolygonFlashLoanForkTest is Test {
    address constant AAVE_POOL = 0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address constant MORPHO_BLUE = 0x1bF0c2541F820E775182832f06c0B7Fc27A25f67;
    address constant USDC = 0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359;
    uint256 constant LOAN_AMOUNT = 10_000_000; // 10 native USDC (6 decimals)
    uint256 constant PREMIUM_BUFFER = 100_000; // 0.10 USDC, fork-only

    event ProviderTest(string indexed provider, uint256 loanAmount, uint256 liquidityBefore, uint256 liquidityAfter);
    event ProviderUnavailable(string indexed provider, uint256 availableLiquidity);

    function testLivePolygonFlashLoanCallbacksAndRepayment() public {
        string memory rpc = vm.envOr("POLYGON_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);

        vm.createSelectFork(rpc);
        assertEq(block.chainid, 137, "wrong chain");
        assertGt(AAVE_POOL.code.length, 0, "Aave Pool bytecode missing");
        assertGt(MORPHO_BLUE.code.length, 0, "Morpho Blue bytecode missing");
        assertGt(USDC.code.length, 0, "native USDC bytecode missing");

        KratosFlashLoanExecutor executor = new KratosFlashLoanExecutor(
            address(this), MORPHO_BLUE, AAVE_POOL
        );
        executor.setAllowedToken(USDC, true);

        IPolygonTokenBalance token = IPolygonTokenBalance(USDC);
        uint256 aaveBefore = token.balanceOf(AAVE_POOL);
        require(aaveBefore >= LOAN_AMOUNT, "Aave native USDC liquidity below test amount");

        // The executor must pay the Aave premium. This balance exists only on the
        // ephemeral fork and is included in the executor's pre-loan baseline.
        deal(USDC, address(executor), PREMIUM_BUFFER);
        uint256 executorBefore = token.balanceOf(address(executor));
        KratosFlashLoanExecutor.Call[] memory noOp = new KratosFlashLoanExecutor.Call[](0);
        executor.executeAaveFlashLoanSimple(USDC, LOAN_AMOUNT, USDC, 0, noOp);

        uint256 aaveAfter = token.balanceOf(AAVE_POOL);
        uint256 executorAfter = token.balanceOf(address(executor));
        assertGt(aaveAfter, aaveBefore, "Aave premium was not collected");
        assertLt(executorAfter, executorBefore, "Aave premium was not paid");
        emit ProviderTest("Aave V3 Polygon", LOAN_AMOUNT, aaveBefore, aaveAfter);

        // Morpho Blue flash loans are fee-free, but only lend tokens already
        // held by the Morpho Blue contract. Report unavailable liquidity rather
        // than misrepresenting provider deployment as usable liquidity.
        uint256 morphoBefore = token.balanceOf(MORPHO_BLUE);
        if (morphoBefore >= LOAN_AMOUNT) {
            executor.executeMorphoFlashLoan(USDC, LOAN_AMOUNT, USDC, 0, noOp);
            uint256 morphoAfter = token.balanceOf(MORPHO_BLUE);
            assertEq(morphoAfter, morphoBefore, "Morpho principal not repaid");
            emit ProviderTest("Morpho Blue Polygon", LOAN_AMOUNT, morphoBefore, morphoAfter);
        } else {
            emit ProviderUnavailable("Morpho Blue Polygon", morphoBefore);
        }
    }
}
