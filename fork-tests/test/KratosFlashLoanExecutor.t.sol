// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosFlashLoanExecutor.sol";

contract MockERC20 {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    function mint(address to, uint256 amount) external { balanceOf[to] += amount; }
    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount; balanceOf[to] += amount; return true;
    }
    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount; return true;
    }
    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        require(balanceOf[from] >= amount && allowance[from][msg.sender] >= amount, "allowance");
        allowance[from][msg.sender] -= amount; balanceOf[from] -= amount; balanceOf[to] += amount; return true;
    }
}

contract MockMorpho {
    function flashLoan(address token, uint256 assets, bytes calldata data) external {
        MockERC20(token).transfer(msg.sender, assets);
        IMorphoFlashLoanCallback(msg.sender).onMorphoFlashLoan(assets, data);
        MockERC20(token).transferFrom(msg.sender, address(this), assets);
    }
}

contract MockAavePool {
    uint256 public premium = 1;
    function flashLoanSimple(address receiver, address asset, uint256 amount, bytes calldata params, uint16) external {
        MockERC20(asset).transfer(receiver, amount);
        require(IAaveFlashLoanSimpleReceiver(receiver).executeOperation(asset, amount, premium, receiver, params));
        MockERC20(asset).transferFrom(receiver, address(this), amount + premium);
    }
}

contract KratosFlashLoanExecutorTest is Test {
    MockERC20 token;
    MockMorpho morpho;
    MockAavePool aave;
    KratosFlashLoanExecutor executor;

    function setUp() public {
        vm.chainId(137);
        token = new MockERC20();
        morpho = new MockMorpho();
        aave = new MockAavePool();
        executor = new KratosFlashLoanExecutor(address(this), address(morpho), address(aave));
        executor.setAllowedToken(address(token), true);
        executor.setAllowedTarget(address(token), true);
        token.mint(address(morpho), 1_000);
        token.mint(address(aave), 1_000);
    }

    function _profitCall(uint256 amount) internal view returns (KratosFlashLoanExecutor.Call[] memory calls) {
        calls = new KratosFlashLoanExecutor.Call[](1);
        calls[0] = KratosFlashLoanExecutor.Call({
            target: address(token), value: 0,
            data: abi.encodeWithSelector(MockERC20.mint.selector, address(executor), amount)
        });
    }

    function testMorphoFlashLoanCallbackRepaysAndReturnsProfit() public {
        executor.executeMorphoFlashLoan(address(token), 100, address(token), 5, _profitCall(105));
        assertEq(token.balanceOf(address(morpho)), 1_000);
        assertEq(token.balanceOf(address(this)), 105);
    }

    function testAaveFlashLoanSimpleCallbackRepaysPremiumAndReturnsProfit() public {
        executor.executeAaveFlashLoanSimple(address(token), 100, address(token), 10, _profitCall(11));
        assertEq(token.balanceOf(address(aave)), 1_001);
        assertEq(token.balanceOf(address(this)), 10);
    }

    function testConstructorRejectsWrongChain() public {
        vm.chainId(1);
        vm.expectRevert(
            abi.encodeWithSelector(KratosFlashLoanExecutor.UnsupportedChain.selector, uint256(1))
        );
        new KratosFlashLoanExecutor(address(this), address(morpho), address(aave));
    }

    function testConstructorRejectsProviderWithoutCode() public {
        vm.expectRevert(
            abi.encodeWithSelector(KratosFlashLoanExecutor.InvalidProvider.selector, address(0x1234))
        );
        new KratosFlashLoanExecutor(address(this), address(0x1234), address(aave));
    }

    function testConstructorRequiresAtLeastOneProvider() public {
        vm.expectRevert(KratosFlashLoanExecutor.InvalidConfiguration.selector);
        new KratosFlashLoanExecutor(address(this), address(0), address(0));
    }

    function testAllowedTargetsAndTokensMustHaveCode() public {
        vm.expectRevert(KratosFlashLoanExecutor.InvalidConfiguration.selector);
        executor.setAllowedTarget(address(0x1234), true);
        vm.expectRevert(KratosFlashLoanExecutor.InvalidConfiguration.selector);
        executor.setAllowedToken(address(0x1234), true);
    }

    function testPauseBlocksExecution() public {
        executor.setPaused(true);
        vm.expectRevert(KratosFlashLoanExecutor.PausedExecution.selector);
        executor.executeMorphoFlashLoan(address(token), 100, address(token), 1, _profitCall(2));
    }

    function testOwnerGateBlocksOtherCallers() public {
        vm.prank(address(0xBEEF));
        vm.expectRevert(KratosFlashLoanExecutor.NotOwner.selector);
        executor.executeMorphoFlashLoan(address(token), 100, address(token), 1, _profitCall(2));
    }

    function testDisallowedTargetCannotBeExecuted() public {
        executor.setAllowedTarget(address(token), false);
        vm.expectRevert(abi.encodeWithSelector(KratosFlashLoanExecutor.DisallowedTarget.selector, address(token)));
        executor.executeMorphoFlashLoan(address(token), 100, address(token), 1, _profitCall(2));
    }

    function testInsufficientProfitRevertsAtomicLoan() public {
        vm.expectRevert(abi.encodeWithSelector(KratosFlashLoanExecutor.InsufficientProfit.selector, 0, 1));
        executor.executeMorphoFlashLoan(address(token), 100, address(token), 1, new KratosFlashLoanExecutor.Call[](0));
        assertEq(token.balanceOf(address(morpho)), 1_000);
    }

    function testSpoofedMorphoCallbackIsRejected() public {
        vm.expectRevert(KratosFlashLoanExecutor.UnauthorizedCallback.selector);
        executor.onMorphoFlashLoan(1, "");
    }

    function testSpoofedAaveCallbackIsRejected() public {
        vm.expectRevert(KratosFlashLoanExecutor.UnauthorizedCallback.selector);
        executor.executeOperation(address(token), 1, 0, address(executor), "");
    }
}
