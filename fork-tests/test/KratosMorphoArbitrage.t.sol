// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "forge-std/Test.sol";
import "../src/KratosMorphoArbitrage.sol";

contract ArbToken {
    mapping(address=>uint256) public balanceOf;
    mapping(address=>mapping(address=>uint256)) public allowance;
    function mint(address to,uint256 amount) external {balanceOf[to]+=amount;}
    function approve(address spender,uint256 amount) external returns(bool){allowance[msg.sender][spender]=amount;return true;}
    function transfer(address to,uint256 amount) external returns(bool){require(balanceOf[msg.sender]>=amount,"balance");balanceOf[msg.sender]-=amount;balanceOf[to]+=amount;return true;}
    function transferFrom(address from,address to,uint256 amount) external returns(bool){
        require(allowance[from][msg.sender]>=amount,"allowance");require(balanceOf[from]>=amount,"balance");
        allowance[from][msg.sender]-=amount;balanceOf[from]-=amount;balanceOf[to]+=amount;return true;
    }
}
contract ArbMorpho {
    function flashLoan(address token,uint256 amount,bytes calldata data) external {
        ArbToken(token).transfer(msg.sender,amount);
        KratosMorphoArbitrage(msg.sender).onMorphoFlashLoan(amount,data);
        ArbToken(token).transferFrom(msg.sender,address(this),amount);
    }
}
contract ArbV2Router {
    uint256 public numerator; uint256 public denominator;
    constructor(uint256 n,uint256 d){numerator=n;denominator=d;}
    function swapExactTokensForTokens(uint256 amountIn,uint256 minOut,address[] calldata path,address to,uint256)
        external returns(uint256[] memory amounts) {
        ArbToken(path[0]).transferFrom(msg.sender,address(this),amountIn);
        uint256 out=amountIn*numerator/denominator;
        require(out>=minOut,"minimum");
        ArbToken(path[1]).mint(to,out);
        amounts=new uint256[](2);amounts[0]=amountIn;amounts[1]=out;
    }
}
contract KratosMorphoArbitrageTest is Test {
    ArbToken a; ArbToken b; ArbMorpho morpho; ArbV2Router buy; ArbV2Router sell; KratosMorphoArbitrage executor;
    address owner=address(0xA11CE);
    function setUp() public {
        vm.chainId(137);vm.warp(1_800_000_000);
        a=new ArbToken();b=new ArbToken();morpho=new ArbMorpho();
        buy=new ArbV2Router(2,1);sell=new ArbV2Router(3,5);
        executor=new KratosMorphoArbitrage(address(morpho),owner);
        a.mint(address(morpho),1_000_000);
        vm.startPrank(owner);
        executor.setTokenAllowed(address(a),true);executor.setTokenAllowed(address(b),true);
        executor.setRouterAllowed(address(buy),1);executor.setRouterAllowed(address(sell),1);
        vm.stopPrank();
    }
    function _plan(uint256 minimum) internal view returns(KratosMorphoArbitrage.ArbitragePlan memory p) {
        p.flashAsset=address(a);p.flashAmount=100;p.minProfit=minimum;p.deadline=block.timestamp+60;
        p.hops=new KratosMorphoArbitrage.Hop[](2);
        p.hops[0]=KratosMorphoArbitrage.Hop(address(buy),address(a),address(b),0,0,190);
        p.hops[1]=KratosMorphoArbitrage.Hop(address(sell),address(b),address(a),0,0,110);
    }
    function testOwnerCanBatchAllowlistTokensAndRouters() public {
        vm.startPrank(owner);
        address[] memory tokens = new address[](2);
        tokens[0] = address(a); tokens[1] = address(b);
        executor.setTokensAllowed(tokens, true);
        address[] memory routers = new address[](2);
        uint8[] memory venues = new uint8[](2);
        routers[0] = address(buy); routers[1] = address(sell);
        venues[0] = 1; venues[1] = 1;
        executor.setRoutersAllowed(routers, venues);
        vm.stopPrank();
        assertTrue(executor.allowedToken(address(a)));
        assertTrue(executor.allowedToken(address(b)));
        assertEq(executor.allowedRouterVenue(address(buy)), 1);
        assertEq(executor.allowedRouterVenue(address(sell)), 1);
    }

    function testProfitableCycleRepaysMorphoAndTransfersOnlyProfit() public {
        vm.prank(owner);executor.executeArbitrage(_plan(10));
        assertEq(a.balanceOf(owner),20);
        assertEq(a.balanceOf(address(executor)),0);
        assertEq(a.balanceOf(address(morpho)),1_000_000);
        assertEq(a.allowance(address(executor),address(morpho)),0);
        assertEq(a.allowance(address(executor),address(buy)),0);
        assertEq(b.allowance(address(executor),address(sell)),0);
    }
    function testRejectsCycleBelowMinimumProfit() public {
        vm.prank(owner);vm.expectRevert(abi.encodeWithSelector(KratosMorphoArbitrage.Unprofitable.selector,uint256(20),uint256(21)));
        executor.executeArbitrage(_plan(21));
    }
    function testRejectsUnapprovedRouter() public {
        vm.prank(owner);executor.setRouterAllowed(address(sell),0);
        vm.prank(owner);vm.expectRevert(abi.encodeWithSelector(KratosMorphoArbitrage.RouterNotAllowed.selector,address(sell)));
        executor.executeArbitrage(_plan(1));
    }
    function testRejectsNonCycleRoute() public {
        KratosMorphoArbitrage.ArbitragePlan memory p=_plan(1);
        p.hops[1].tokenOut=address(b);
        vm.prank(owner);vm.expectRevert(KratosMorphoArbitrage.InvalidPlan.selector);
        executor.executeArbitrage(p);
    }
    function testRejectsFakeCallback() public {
        vm.expectRevert(KratosMorphoArbitrage.UnauthorizedCallback.selector);
        executor.onMorphoFlashLoan(100,bytes("fake"));
    }
}
