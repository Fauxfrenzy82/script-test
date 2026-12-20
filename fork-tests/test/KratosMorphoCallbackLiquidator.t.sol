// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosMorphoCallbackLiquidator.sol";

contract CallbackToken {
    mapping(address=>uint256) public balanceOf;
    mapping(address=>mapping(address=>uint256)) public allowance;
    function mint(address to,uint256 n) external { balanceOf[to]+=n; }
    function approve(address s,uint256 n) external returns(bool){allowance[msg.sender][s]=n;return true;}
    function transfer(address to,uint256 n) external returns(bool){
        require(balanceOf[msg.sender]>=n,"balance");balanceOf[msg.sender]-=n;balanceOf[to]+=n;return true;
    }
    function transferFrom(address from,address to,uint256 n) external returns(bool){
        require(allowance[from][msg.sender]>=n,"allowance");require(balanceOf[from]>=n,"balance");
        allowance[from][msg.sender]-=n;balanceOf[from]-=n;balanceOf[to]+=n;return true;
    }
}
contract CallbackDependency {}
contract CallbackRouter {
    CallbackToken public debt;
    CallbackToken public collateral;
    uint256 public output=115;
    constructor(address d,address c){debt=CallbackToken(d);collateral=CallbackToken(c);}
    function exactInputSingle(ExactInputSingleParams calldata p) external payable returns(uint256){
        require(collateral.transferFrom(msg.sender,address(this),p.amountIn));
        require(output>=p.amountOutMinimum);debt.mint(p.recipient,output);return output;
    }
    function exactInput(ExactInputParams calldata) external payable returns(uint256){revert("unused");}
}
contract CallbackMorpho {
    struct MarketParams {address loanToken;address collateralToken;address oracle;address irm;uint256 lltv;}
    CallbackToken public debt; CallbackToken public collateral; address public executor;
    MarketParams private params;
    constructor(address d,address c,address o,address i){debt=CallbackToken(d);collateral=CallbackToken(c);params=MarketParams(d,c,o,i,8e17);}
    function setExecutor(address e) external {executor=e;}
    function idToMarketParams(bytes32) external view returns(address,address,address,address,uint256){
        return(params.loanToken,params.collateralToken,params.oracle,params.irm,params.lltv);
    }
    function market(bytes32) external pure returns(uint128,uint128,uint128,uint128,uint128,uint128){return(1,1,1,1,1,0);}
    function liquidate(MarketParams calldata p,address borrower,uint256,uint256,bytes calldata data)
        external returns(uint256,uint256){
        require(msg.sender==executor&&borrower!=address(0));
        require(p.loanToken==params.loanToken);
        collateral.mint(msg.sender,110);
        (bool ok,)=msg.sender.call(abi.encodeWithSignature("onMorphoLiquidate(uint256,bytes)",100,data));
        require(ok,"callback failed");
        require(debt.transferFrom(msg.sender,address(this),100),"repayment failed");
        return(110,100);
    }
}

contract KratosMorphoCallbackLiquidatorTest is Test {
    CallbackToken debt; CallbackToken collateral; CallbackMorpho morpho;
    CallbackRouter router; KratosMorphoCallbackLiquidator executor;
    address owner=address(0xBEEF); address borrower=address(0xCAFE);
    function setUp() public {
        debt=new CallbackToken(); collateral=new CallbackToken();
        CallbackDependency oracle=new CallbackDependency(); CallbackDependency irm=new CallbackDependency();
        morpho=new CallbackMorpho(address(debt),address(collateral),address(oracle),address(irm));
        router=new CallbackRouter(address(debt),address(collateral));
        executor=new KratosMorphoCallbackLiquidator(address(morpho),address(router),owner);
        morpho.setExecutor(address(executor));
        bytes32 id=keccak256(abi.encode(IMorphoKratosCallback.MarketParams(
            address(debt),address(collateral),address(oracle),address(irm),8e17)));
        vm.startPrank(owner);
        executor.setAssetAllowed(address(debt),true);
        executor.setAssetAllowed(address(collateral),true);
        executor.setMarketAllowed(id,true);
        executor.setPaused(false);
        vm.stopPrank();
    }
    function _plan(uint256 minProfit) internal view returns(KratosMorphoCallbackLiquidator.Plan memory p){
        p.market=IMorphoKratosCallback.MarketParams(address(debt),address(collateral),
            address(morpho.idToMarketParams(bytes32(0))[2]),address(0),8e17);
    }
    function testNoBorrowCallbackSettlesAndPaysProfit() public {
        // Construct exact market parameters used by the mock.
        (address l,address c,address o,address i,uint256 ll)=morpho.idToMarketParams(bytes32(0));
        KratosMorphoCallbackLiquidator.Plan memory p;
        p.market=IMorphoKratosCallback.MarketParams(l,c,o,i,ll);
        p.borrower=borrower;p.repaidShares=1;p.amountOutMinimum=110;p.minProfit=10;
        p.fee=3000;p.deadline=block.timestamp+60;
        vm.prank(owner);executor.executeLiquidation(p);
        assertEq(debt.balanceOf(owner),15);
        assertEq(debt.balanceOf(address(executor)),0);
        assertEq(collateral.balanceOf(address(executor)),0);
    }
    function testRevertsWhenSaleCannotCoverRepaymentAndProfit() public {
        router; // Router output is fixed at 115; require more than available.
        (address l,address c,address o,address i,uint256 ll)=morpho.idToMarketParams(bytes32(0));
        KratosMorphoCallbackLiquidator.Plan memory p;
        p.market=IMorphoKratosCallback.MarketParams(l,c,o,i,ll);
        p.borrower=borrower;p.repaidShares=1;p.amountOutMinimum=110;p.minProfit=20;
        p.fee=3000;p.deadline=block.timestamp+60;
        vm.prank(owner);vm.expectRevert();
        executor.executeLiquidation(p);
    }
}
