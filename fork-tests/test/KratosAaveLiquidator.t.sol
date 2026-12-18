// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Test} from "forge-std/Test.sol";
import {KratosAaveLiquidator} from "../src/KratosAaveLiquidator.sol";

contract MockERC20Kratos {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transfer(address recipient, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount;
        balanceOf[recipient] += amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 permitted = allowance[from][msg.sender];
        require(permitted >= amount, "allowance");
        require(balanceOf[from] >= amount, "balance");
        if (permitted != type(uint256).max) allowance[from][msg.sender] = permitted - amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

contract MockAavePoolKratos {
    uint256 public premiumBps = 9;
    uint256 public collateralOut = 100_000;

    function setPremiumBps(uint256 value) external {
        premiumBps = value;
    }

    function setCollateralOut(uint256 value) external {
        collateralOut = value;
    }

    function flashLoanSimple(
        address receiverAddress,
        address asset,
        uint256 amount,
        bytes calldata params,
        uint16
    ) external {
        require(MockERC20Kratos(asset).transfer(receiverAddress, amount), "flash transfer");
        uint256 premium = (amount * premiumBps) / 10_000;
        bool accepted = KratosAaveLiquidator(receiverAddress).executeOperation(
            asset, amount, premium, msg.sender, params
        );
        require(accepted, "callback rejected");
        require(
            MockERC20Kratos(asset).transferFrom(receiverAddress, address(this), amount + premium),
            "flash repayment"
        );
    }

    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address,
        uint256 debtToCover,
        bool receiveAToken
    ) external {
        require(!receiveAToken, "must receive underlying");
        require(
            MockERC20Kratos(debtAsset).transferFrom(msg.sender, address(this), debtToCover),
            "liquidation debt"
        );
        require(
            MockERC20Kratos(collateralAsset).transfer(msg.sender, collateralOut),
            "liquidation collateral"
        );
    }

    function getReservesList() external pure returns (address[] memory) {
        return new address[](0);
    }
}

contract MockAaveProviderKratos {
    address public pool;

    constructor(address pool_) {
        pool = pool_;
    }

    function getPool() external view returns (address) {
        return pool;
    }

    function setPool(address pool_) external {
        pool = pool_;
    }
}

contract MockUniswapRouterKratos {
    uint256 public outputAmount = 110_000;

    function setOutputAmount(uint256 value) external {
        outputAmount = value;
    }

    function exactInputSingle(
        KratosAaveLiquidatorRouterParams calldata params
    ) external payable returns (uint256 amountOut) {
        require(block.timestamp <= params.deadline, "expired");
        require(
            MockERC20Kratos(params.tokenIn).transferFrom(msg.sender, address(this), params.amountIn),
            "swap input"
        );
        amountOut = outputAmount;
        require(amountOut >= params.amountOutMinimum, "TooLittleReceived");
        require(
            MockERC20Kratos(params.tokenOut).transfer(params.recipient, amountOut),
            "swap output"
        );
    }
}

struct KratosAaveLiquidatorRouterParams {
    address tokenIn;
    address tokenOut;
    uint24 fee;
    address recipient;
    uint256 deadline;
    uint256 amountIn;
    uint256 amountOutMinimum;
    uint160 sqrtPriceLimitX96;
}

contract KratosAaveLiquidatorTest is Test {
    MockERC20Kratos internal debt;
    MockERC20Kratos internal collateral;
    MockAavePoolKratos internal pool;
    MockAaveProviderKratos internal provider;
    MockUniswapRouterKratos internal router;
    KratosAaveLiquidator internal executor;

    address internal owner = address(0xA11CE);
    address internal borrower = address(0xB0B);

    function setUp() public {
        vm.chainId(137);

        debt = new MockERC20Kratos();
        collateral = new MockERC20Kratos();
        pool = new MockAavePoolKratos();
        provider = new MockAaveProviderKratos(address(pool));
        router = new MockUniswapRouterKratos();

        executor = new KratosAaveLiquidator(address(provider), address(router), owner);
        vm.prank(owner);
        executor.setAssetAllowed(address(debt), true);
        vm.prank(owner);
        executor.setAssetAllowed(address(collateral), true);

        debt.mint(address(pool), 1_000_000);
        collateral.mint(address(pool), 1_000_000);
        debt.mint(address(router), 1_000_000);

        // Existing balances are dust, not liquidation proceeds.
        debt.mint(address(executor), 1_234);
        collateral.mint(address(executor), 5_678);
    }

    function testOwnerCanBatchAllowlistAaveAssets() public {
        MockERC20Kratos extra = new MockERC20Kratos();
        address[] memory assets = new address[](2);
        assets[0] = address(extra);
        assets[1] = address(debt);
        vm.prank(owner);
        executor.setAssetsAllowed(assets, true);
        assertTrue(executor.allowedAsset(address(extra)));
        assertTrue(executor.allowedAsset(address(debt)));
    }

    function testLiquidationPaysOnlyRealisedProfitAndPreservesDust() public {
        uint256 profit = _execute(_plan(5_000));

        assertEq(profit, 9_910, "profit must include flash-loan premium");
        assertEq(debt.balanceOf(owner), 9_910, "owner receives realised profit only");
        assertEq(debt.balanceOf(address(executor)), 1_234, "debt dust is preserved");
        assertEq(collateral.balanceOf(address(executor)), 5_678, "collateral dust is not swapped");
        assertEq(debt.allowance(address(executor), address(pool)), 0, "pool allowance reset");
        assertEq(collateral.allowance(address(executor), address(router)), 0, "router allowance reset");
    }

    function testFuzzNetProfitIncludesFlashLoanPremium(uint256 amount, uint256 premiumBps) public {
        vm.assume(amount >= 10_000 && amount <= 100_000);
        vm.assume(premiumBps >= 1 && premiumBps <= 100);

        pool.setPremiumBps(premiumBps);
        uint256 premium = (amount * premiumBps) / 10_000;
        uint256 minProfit = 1_000;
        uint256 output = amount + premium + minProfit + 1;
        router.setOutputAmount(output);

        KratosAaveLiquidator.LiquidationPlan memory plan = _plan(minProfit);
        plan.debtToCover = amount;
        plan.amountOutMinimum = output;

        vm.prank(owner);
        uint256 profit = executor.executeLiquidation(plan);

        assertEq(profit, minProfit + 1);
        assertEq(debt.balanceOf(owner), minProfit + 1);
        assertEq(debt.balanceOf(address(executor)), 1_234);
    }

    function testRevertsWhenMinimumProfitIsNotMet() public {
        vm.prank(owner);
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.InsufficientProfit.selector, 9_910, 9_911)
        );
        executor.executeLiquidation(_plan(9_911));
    }

    function testRevertsWhenSwapMinimumIsNotMet() public {
        KratosAaveLiquidator.LiquidationPlan memory plan = _plan(1);
        plan.amountOutMinimum = 120_000;

        vm.prank(owner);
        vm.expectRevert(bytes("TooLittleReceived"));
        executor.executeLiquidation(plan);
    }

    function testOnlyOwnerCanExecute() public {
        vm.prank(address(0xBAD));
        vm.expectRevert(KratosAaveLiquidator.Unauthorized.selector);
        executor.executeLiquidation(_plan(1));
    }

    function testDisallowedCollateralAssetIsRejected() public {
        vm.prank(owner);
        executor.setAssetAllowed(address(collateral), false);

        vm.prank(owner);
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.AssetNotAllowed.selector, address(collateral))
        );
        executor.executeLiquidation(_plan(1));
    }

    function testUnsupportedFeeTierIsRejected() public {
        KratosAaveLiquidator.LiquidationPlan memory plan = _plan(1);
        plan.uniswapFee = 2_500;

        vm.prank(owner);
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.UnsupportedFeeTier.selector, uint24(2_500))
        );
        executor.executeLiquidation(plan);
    }

    function testDeadlineCannotBeExtendedFarIntoFuture() public {
        KratosAaveLiquidator.LiquidationPlan memory plan = _plan(1);
        plan.deadline = block.timestamp + 181;

        vm.prank(owner);
        vm.expectRevert(KratosAaveLiquidator.InvalidDeadline.selector);
        executor.executeLiquidation(plan);
    }

    function testPausedExecutorRejectsExecution() public {
        vm.prank(owner);
        executor.setPaused(true);

        vm.prank(owner);
        vm.expectRevert(KratosAaveLiquidator.PausedExecution.selector);
        executor.executeLiquidation(_plan(1));
    }

    function testWrongChainIsRejected() public {
        vm.chainId(1);

        vm.prank(owner);
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.UnsupportedChain.selector, uint256(1))
        );
        executor.executeLiquidation(_plan(1));
    }

    function testCallbackCannotBeSpoofed() public {
        vm.expectRevert(KratosAaveLiquidator.UnauthorizedCallback.selector);
        executor.executeOperation(address(debt), 100_000, 90, address(executor), bytes(""));
    }

    function testConstructorRejectsWrongChain() public {
        vm.chainId(1);
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.UnsupportedChain.selector, uint256(1))
        );
        new KratosAaveLiquidator(address(provider), address(router), owner);
    }

    function testConstructorRejectsProviderWithoutCode() public {
        vm.expectRevert(KratosAaveLiquidator.InvalidConfiguration.selector);
        new KratosAaveLiquidator(address(0x1234), address(router), owner);
    }

    function testConstructorRejectsRouterWithoutCode() public {
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.InvalidRouter.selector, address(0x1234))
        );
        new KratosAaveLiquidator(address(provider), address(0x1234), owner);
    }

    function testConstructorRejectsPoolWithoutCode() public {
        MockAaveProviderKratos invalidProvider = new MockAaveProviderKratos(address(0x1234));
        vm.expectRevert(
            abi.encodeWithSelector(KratosAaveLiquidator.InvalidPool.selector, address(0x1234))
        );
        new KratosAaveLiquidator(address(invalidProvider), address(router), owner);
    }

    function testAaveReceiverInterfaceGetters() public {
        assertEq(address(executor.ADDRESSES_PROVIDER()), address(provider));
        assertEq(address(executor.POOL()), address(pool));
    }

    function testOwnerCanRescueStrandedDustWhenIdle() public {
        vm.prank(owner);
        executor.rescueToken(address(debt), 1_000);
        assertEq(debt.balanceOf(owner), 1_000);
        assertEq(debt.balanceOf(address(executor)), 234);
    }

    function testNonOwnerCannotRescueTokens() public {
        vm.prank(address(0xBAD));
        vm.expectRevert(KratosAaveLiquidator.Unauthorized.selector);
        executor.rescueToken(address(debt), 1);
    }

    function testOwnershipCanBeTransferred() public {
        address nextOwner = address(0xCAFE);
        vm.prank(owner);
        executor.transferOwnership(nextOwner);
        assertEq(executor.owner(), nextOwner);
    }

    function _execute(KratosAaveLiquidator.LiquidationPlan memory plan)
        internal
        returns (uint256 profit)
    {
        vm.prank(owner);
        profit = executor.executeLiquidation(plan);
    }

    function _plan(uint256 minProfit)
        internal
        view
        returns (KratosAaveLiquidator.LiquidationPlan memory)
    {
        return KratosAaveLiquidator.LiquidationPlan({
            collateralAsset: address(collateral),
            debtAsset: address(debt),
            borrower: borrower,
            debtToCover: 100_000,
            uniswapFee: 3_000,
            amountOutMinimum: 100_000,
            minProfit: minProfit,
            deadline: block.timestamp + 60
        });
    }
}
