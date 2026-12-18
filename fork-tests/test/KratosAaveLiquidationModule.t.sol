// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import {KratosFlashLoanExecutor, IERC20Minimal, IAaveV3Pool, IAaveFlashLoanSimpleReceiver} from "../src/KratosFlashLoanExecutor.sol";
import {
    KratosAaveLiquidationModule,
    IERC20LiquidationModule,
    IAaveLiquidationPool,
    IUniswapV3LiquidationRouter
} from "../src/KratosAaveLiquidationModule.sol";

contract MockTokenModule is IERC20Minimal, IERC20LiquidationModule {
    mapping(address => uint256) public override(IERC20Minimal, IERC20LiquidationModule) balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function approve(address spender, uint256 amount)
        external
        override(IERC20Minimal, IERC20LiquidationModule)
        returns (bool)
    {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transfer(address recipient, uint256 amount)
        external
        override(IERC20Minimal, IERC20LiquidationModule)
        returns (bool)
    {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount;
        balanceOf[recipient] += amount;
        return true;
    }

    function transferFrom(address sender, address recipient, uint256 amount)
        external
        override
        returns (bool)
    {
        require(balanceOf[sender] >= amount, "balance");
        uint256 permitted = allowance[sender][msg.sender];
        require(permitted >= amount, "allowance");
        if (permitted != type(uint256).max) allowance[sender][msg.sender] = permitted - amount;
        balanceOf[sender] -= amount;
        balanceOf[recipient] += amount;
        return true;
    }
}

contract MockAaveLiquidationPool is IAaveV3Pool, IAaveLiquidationPool {
    uint256 public premiumBps = 9;
    uint256 public actualDebtToRepay = 100_000;
    uint256 public collateralOut = 100_000;

    function setPremiumBps(uint256 value) external {
        premiumBps = value;
    }

    function setActualDebtToRepay(uint256 value) external {
        actualDebtToRepay = value;
    }

    function setCollateralOut(uint256 value) external {
        collateralOut = value;
    }

    function flashLoanSimple(
        address receiver,
        address asset,
        uint256 amount,
        bytes calldata params,
        uint16
    ) external override {
        require(MockTokenModule(asset).transfer(receiver, amount), "loan transfer");
        uint256 premium = (amount * premiumBps) / 10_000;
        bool accepted = IAaveFlashLoanSimpleReceiver(receiver).executeOperation(
            asset, amount, premium, msg.sender, params
        );
        require(accepted, "callback rejected");
        require(
            MockTokenModule(asset).transferFrom(receiver, address(this), amount + premium),
            "loan repayment"
        );
    }

    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address,
        uint256 debtToCover,
        bool receiveAToken
    ) external override {
        require(!receiveAToken, "underlying required");
        uint256 repay = actualDebtToRepay < debtToCover ? actualDebtToRepay : debtToCover;
        require(MockTokenModule(debtAsset).transferFrom(msg.sender, address(this), repay), "debt repay");
        require(MockTokenModule(collateralAsset).transfer(msg.sender, collateralOut), "collateral transfer");
    }
}

contract MockUniswapV3RouterModule is IUniswapV3LiquidationRouter {
    uint256 public outputAmount = 110_000;

    function setOutputAmount(uint256 value) external {
        outputAmount = value;
    }

    function exactInputSingle(ExactInputSingleParams calldata params)
        external
        payable
        override
        returns (uint256 amountOut)
    {
        require(block.timestamp <= params.deadline, "expired");
        require(
            MockTokenModule(params.tokenIn).transferFrom(msg.sender, address(this), params.amountIn),
            "swap input"
        );
        amountOut = outputAmount;
        require(amountOut >= params.amountOutMinimum, "TooLittleReceived");
        require(
            MockTokenModule(params.tokenOut).transfer(params.recipient, amountOut),
            "swap output"
        );
    }
}

contract KratosAaveLiquidationModuleTest is Test {
    MockTokenModule internal debt;
    MockTokenModule internal collateral;
    MockAaveLiquidationPool internal pool;
    MockUniswapV3RouterModule internal router;
    KratosFlashLoanExecutor internal executor;
    KratosAaveLiquidationModule internal module;

    address internal borrower = address(0xB0B);

    function setUp() public {
        vm.chainId(137);

        debt = new MockTokenModule();
        collateral = new MockTokenModule();
        pool = new MockAaveLiquidationPool();
        router = new MockUniswapV3RouterModule();

        executor = new KratosFlashLoanExecutor(address(this), address(0), address(pool));
        module = new KratosAaveLiquidationModule(
            address(executor), address(pool), address(router), address(this)
        );

        executor.setAllowedToken(address(debt), true);
        executor.setAllowedTarget(address(debt), true);
        executor.setAllowedTarget(address(module), true);
        module.setAssetAllowed(address(debt), true);
        module.setAssetAllowed(address(collateral), true);

        debt.mint(address(pool), 1_000_000);
        collateral.mint(address(pool), 1_000_000);
        debt.mint(address(router), 1_000_000);

        // Existing module dust must not be consumed or counted as liquidation proceeds.
        debt.mint(address(module), 1_234);
        collateral.mint(address(module), 5_678);
    }

    function testIntegratedAaveLiquidationReturnsProfitAndPreservesDust() public {
        uint256 profit = _execute(_plan(100_000, 5_000));

        assertEq(profit, 9_910, "profit must deduct the Aave premium");
        assertEq(debt.balanceOf(address(this)), 9_910, "owner receives realised surplus");
        assertEq(debt.balanceOf(address(executor)), 0, "executor repays the flash loan");
        assertEq(debt.balanceOf(address(module)), 1_234, "module debt dust preserved");
        assertEq(collateral.balanceOf(address(module)), 5_678, "module collateral dust preserved");
        assertEq(debt.allowance(address(executor), address(module)), 0, "module funding allowance consumed");
        assertEq(debt.allowance(address(module), address(pool)), 0, "Aave allowance reset");
        assertEq(collateral.allowance(address(module), address(router)), 0, "router allowance reset");
    }

    function testPartialAaveRepaymentReturnsUnusedFlashLoanPrincipal() public {
        pool.setActualDebtToRepay(50_000);

        uint256 profit = _execute(_plan(100_000, 5_000));

        assertEq(profit, 59_910, "unused principal must return to executor");
        assertEq(debt.balanceOf(address(this)), 59_910);
        assertEq(debt.balanceOf(address(module)), 1_234);
    }

    function testExecutorMinimumProfitRejectsUnprofitableLiquidation() public {
        vm.expectRevert(
            abi.encodeWithSelector(KratosFlashLoanExecutor.InsufficientProfit.selector, 9_910, 10_000)
        );
        _execute(_plan(100_000, 10_000));
        assertEq(debt.balanceOf(address(this)), 0, "failed transaction must roll back");
        assertEq(debt.balanceOf(address(module)), 1_234, "module dust survives revert");
    }

    function testModuleRejectsDirectCallOutsideExecutor() public {
        vm.expectRevert(KratosAaveLiquidationModule.Unauthorized.selector);
        module.executeLiquidation(_plan(100_000, 1));
    }

    function testModuleRejectsDisallowedCollateral() public {
        module.setAssetAllowed(address(collateral), false);

        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidationModule.AssetNotAllowed.selector, address(collateral))
        );
        _execute(_plan(100_000, 1));
    }

    function testModuleRejectsExpiredDeadline() public {
        KratosAaveLiquidationModule.LiquidationPlan memory plan = _plan(100_000, 1);
        plan.deadline = block.timestamp - 1;

        vm.expectRevert(KratosAaveLiquidationModule.InvalidDeadline.selector);
        _execute(plan);
    }

    function testModuleEnforcesSwapMinimum() public {
        router.setOutputAmount(90_000);

        vm.expectRevert(bytes("TooLittleReceived"));
        _execute(_plan(100_000, 1));
    }

    function testFuzzIntegratedProfitAfterVariableAavePremium(uint256 amount, uint256 premiumBps) public {
        vm.assume(amount >= 10_000 && amount <= 100_000);
        vm.assume(premiumBps >= 1 && premiumBps <= 100);

        pool.setPremiumBps(premiumBps);
        pool.setActualDebtToRepay(amount);
        uint256 premium = (amount * premiumBps) / 10_000;
        uint256 minProfit = 1_000;
        uint256 output = amount + premium + minProfit + 1;
        router.setOutputAmount(output);

        uint256 profit = _execute(_plan(amount, minProfit, output));
        assertEq(profit, minProfit + 1);
    }

    function _execute(KratosAaveLiquidationModule.LiquidationPlan memory plan)
        internal
        returns (uint256)
    {
        KratosFlashLoanExecutor.Call[] memory calls = new KratosFlashLoanExecutor.Call[](2);
        calls[0] = KratosFlashLoanExecutor.Call({
            target: address(debt),
            value: 0,
            data: abi.encodeWithSelector(MockTokenModule.approve.selector, address(module), plan.debtToCover)
        });
        calls[1] = KratosFlashLoanExecutor.Call({
            target: address(module),
            value: 0,
            data: abi.encodeWithSelector(KratosAaveLiquidationModule.executeLiquidation.selector, plan)
        });

        executor.executeAaveFlashLoanSimple(
            address(debt),
            plan.debtToCover,
            address(debt),
            plan.amountOutMinimum == 0 ? 0 : plan.amountOutMinimum / 20,
            calls
        );
        return debt.balanceOf(address(this));
    }

    function _plan(uint256 amount, uint256 minProfit)
        internal
        view
        returns (KratosAaveLiquidationModule.LiquidationPlan memory)
    {
        return _plan(amount, minProfit, 100_000);
    }

    function _plan(uint256 amount, uint256 minProfit, uint256 minOut)
        internal
        view
        returns (KratosAaveLiquidationModule.LiquidationPlan memory)
    {
        return KratosAaveLiquidationModule.LiquidationPlan({
            collateralAsset: address(collateral),
            debtAsset: address(debt),
            borrower: borrower,
            debtToCover: amount,
            uniswapFee: 3_000,
            amountOutMinimum: minOut,
            deadline: block.timestamp + 60
        });
    }
}
