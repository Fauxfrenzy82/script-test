// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosFlashLoanExecutor.sol";
import "../src/KratosAaveLiquidationModule.sol";

interface IPolygonTokenBalance {
    function balanceOf(address account) external view returns (uint256);
}

interface IAavePolygonPremium {
    function FLASHLOAN_PREMIUM_TOTAL() external view returns (uint128);
}

/// @notice Live, read-only-fork validation of real Polygon provider callbacks.
/// @dev No transaction is broadcast. Aave premium is funded only inside the ephemeral fork.
contract PolygonFlashLoanForkTest is Test {
    address constant AAVE_POOL = 0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address constant MORPHO_BLUE = 0x1bF0c2541F820E775182832f06c0B7Fc27A25f67;
    address constant USDC = 0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359;
    address constant UNISWAP_V3_ROUTER = 0xE592427A0AEce92De3Edee1F18E0157C05861564;
    uint256 constant LOAN_AMOUNT = 10_000_000; // 10 native USDC (6 decimals)
    uint256 constant PREMIUM_BUFFER = 100_000; // 0.10 USDC, fork-only

    event ProviderTest(string indexed provider, uint256 loanAmount, uint256 feePaid, uint256 providerBalanceBefore, uint256 providerBalanceAfter);

    function _forkAndDeploy() internal returns (KratosFlashLoanExecutor executor) {
        string memory rpc = vm.envOr("POLYGON_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);

        vm.createSelectFork(rpc);
        assertEq(block.chainid, 137, "wrong chain");
        assertGt(AAVE_POOL.code.length, 0, "Aave Pool bytecode missing");
        assertGt(MORPHO_BLUE.code.length, 0, "Morpho Blue bytecode missing");
        assertGt(USDC.code.length, 0, "native USDC bytecode missing");

        executor = new KratosFlashLoanExecutor(address(this), MORPHO_BLUE, AAVE_POOL);
        executor.setAllowedToken(USDC, true);
        KratosAaveLiquidationModule module = new KratosAaveLiquidationModule(
            address(executor), AAVE_POOL, UNISWAP_V3_ROUTER, address(this)
        );
        executor.setAllowedTarget(address(module), true);
        assertGt(address(module).code.length, 0, "Aave liquidation module deployment failed");
    }

    function testLiveAaveFlashLoanCallbackAndRepayment() public {
        KratosFlashLoanExecutor executor = _forkAndDeploy();
        IPolygonTokenBalance token = IPolygonTokenBalance(USDC);
        uint256 aaveBefore = token.balanceOf(AAVE_POOL);
        require(aaveBefore >= LOAN_AMOUNT, "Aave native USDC liquidity below test amount");

        // Aave's current Polygon fee is routed to its treasury, not retained
        // by the Pool. The executor therefore loses exactly the quoted premium.
        deal(USDC, address(executor), PREMIUM_BUFFER);
        uint256 executorBefore = token.balanceOf(address(executor));
        uint256 premium = LOAN_AMOUNT * IAavePolygonPremium(AAVE_POOL).FLASHLOAN_PREMIUM_TOTAL() / 10_000;
        KratosFlashLoanExecutor.Call[] memory noOp = new KratosFlashLoanExecutor.Call[](0);
        executor.executeAaveFlashLoanSimple(USDC, LOAN_AMOUNT, USDC, 0, noOp);

        uint256 aaveAfter = token.balanceOf(AAVE_POOL);
        uint256 executorAfter = token.balanceOf(address(executor));
        assertEq(aaveAfter, aaveBefore, "Aave principal was not returned to the Pool");
        assertEq(executorBefore - executorAfter, premium, "Aave premium deduction mismatch");
        emit ProviderTest("Aave V3 Polygon", LOAN_AMOUNT, premium, aaveBefore, aaveAfter);
    }

    function testLiveMorphoFlashLoanWhenIdleLiquidityExists() public {
        KratosFlashLoanExecutor executor = _forkAndDeploy();
        IPolygonTokenBalance token = IPolygonTokenBalance(USDC);
        uint256 available = token.balanceOf(MORPHO_BLUE);
        if (available < LOAN_AMOUNT) vm.skip(true);

        uint256 executorBefore = token.balanceOf(address(executor));
        KratosFlashLoanExecutor.Call[] memory noOp = new KratosFlashLoanExecutor.Call[](0);
        executor.executeMorphoFlashLoan(USDC, LOAN_AMOUNT, USDC, 0, noOp);

        assertEq(token.balanceOf(MORPHO_BLUE), available, "Morpho principal not repaid");
        assertEq(token.balanceOf(address(executor)), executorBefore, "Morpho flash loan changed executor balance");
        emit ProviderTest("Morpho Blue Polygon", LOAN_AMOUNT, 0, available, token.balanceOf(MORPHO_BLUE));
    }
}
