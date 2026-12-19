// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosMorphoLiquidator.sol";

contract MockMorphoDependency {}

contract MockMorphoToken {
    string public name;
    string public symbol;
    uint8 public decimals = 18;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    constructor(string memory n) { name = n; symbol = n; }
    function mint(address to, uint256 amount) external { balanceOf[to] += amount; }
    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount; return true;
    }
    function transfer(address to, uint256 amount) external returns (bool) {
        require(balanceOf[msg.sender] >= amount, "balance");
        balanceOf[msg.sender] -= amount; balanceOf[to] += amount; return true;
    }
    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        require(allowed >= amount, "allowance");
        require(balanceOf[from] >= amount, "balance");
        if (allowed != type(uint256).max) allowance[from][msg.sender] = allowed - amount;
        balanceOf[from] -= amount; balanceOf[to] += amount; return true;
    }
}

contract MockMorphoBlue {
    struct MarketParams { address loanToken; address collateralToken; address oracle; address irm; uint256 lltv; }
    MarketParams private _params;
    uint128 private _borrowAssets = 1_000_000;
    uint128 private _borrowShares = 1_000_000;

    function setMarket(MarketParams memory params) external { _params = params; }
    function idToMarketParams(bytes32) external view returns(address,address,address,address,uint256) {
        return (_params.loanToken,_params.collateralToken,_params.oracle,_params.irm,_params.lltv);
    }
    function market(bytes32) external view returns(uint128,uint128,uint128,uint128,uint128,uint128) {
        return (1_000_000,1_000_000,_borrowAssets,_borrowShares,1,0);
    }
    function flashLoan(address token, uint256 assets, bytes calldata data) external {
        MockMorphoToken(token).transfer(msg.sender, assets);
        KratosMorphoLiquidator(msg.sender).onMorphoFlashLoan(assets, data);
        MockMorphoToken(token).transferFrom(msg.sender,address(this),assets);
    }
    function liquidate(MarketParams calldata params,address,uint256,uint256 repaidShares,bytes calldata)
        external returns(uint256 assetsSeized,uint256 assetsRepaid)
    {
        assetsRepaid = repaidShares * 2;
        assetsSeized = repaidShares * 3;
        MockMorphoToken(params.loanToken).transferFrom(msg.sender,address(this),assetsRepaid);
        MockMorphoToken(params.collateralToken).transfer(msg.sender,assetsSeized);
    }
}

contract MockMorphoRouter {
    uint256 public rate = 2;
    function setRate(uint256 value) external { rate = value; }
    function exactInputSingle(ExactInputSingleParams calldata p) external payable returns(uint256 out) {
        MockMorphoToken(p.tokenIn).transferFrom(msg.sender,address(this),p.amountIn);
        out = p.amountIn * rate;
        require(out >= p.amountOutMinimum, "min out");
        MockMorphoToken(p.tokenOut).mint(p.recipient,out);
    }
    struct ExactInputParams { bytes path; address recipient; uint256 deadline; uint256 amountIn; uint256 amountOutMinimum; }
    function exactInput(ExactInputParams calldata p) external payable returns(uint256 out) {
        address tokenIn=_pathAddress(p.path,0);
        address tokenOut=_pathAddress(p.path,p.path.length-20);
        MockMorphoToken(tokenIn).transferFrom(msg.sender,address(this),p.amountIn);
        out=p.amountIn*rate;
        require(out>=p.amountOutMinimum,"min out");
        MockMorphoToken(tokenOut).mint(p.recipient,out);
    }
    function _pathAddress(bytes calldata path,uint256 offset) internal pure returns(address token) {
        assembly { token := shr(96, calldataload(add(path.offset,offset))) }
    }
    struct ExactInputSingleParams {
        address tokenIn; address tokenOut; uint24 fee; address recipient;
        uint256 deadline; uint256 amountIn; uint256 amountOutMinimum; uint160 sqrtPriceLimitX96;
    }
}

contract KratosMorphoLiquidatorTest is Test {
    MockMorphoToken loan;
    MockMorphoToken collateral;
    MockMorphoBlue morpho;
    MockMorphoRouter router;
    MockMorphoDependency oracle;
    MockMorphoDependency irm;
    KratosMorphoLiquidator executor;

    address owner = address(0xA11CE);
    address borrower = address(0xB0B);

    function setUp() public {
        vm.chainId(137);
        vm.warp(1_800_000_000);
        loan = new MockMorphoToken("LOAN");
        collateral = new MockMorphoToken("COLL");
        morpho = new MockMorphoBlue();
        router = new MockMorphoRouter();
        oracle = new MockMorphoDependency();
        irm = new MockMorphoDependency();
        executor = new KratosMorphoLiquidator(address(morpho),address(router),owner);

        morpho.setMarket(MockMorphoBlue.MarketParams({
            loanToken:address(loan), collateralToken:address(collateral),
            oracle:address(oracle), irm:address(irm), lltv:0.86e18
        }));
        loan.mint(address(morpho),1_000_000);
        collateral.mint(address(morpho),1_000_000);
        vm.startPrank(owner);
        executor.setAssetAllowed(address(loan),true);
        executor.setAssetAllowed(address(collateral),true);
        executor.setMarketAllowed(_marketId(),true);
        executor.setPaused(false);
        vm.stopPrank();
    }

    function _marketId() internal view returns(bytes32) {
        IMorphoBlueKratos.MarketParams memory params = IMorphoBlueKratos.MarketParams({
            loanToken:address(loan),collateralToken:address(collateral),
            oracle:address(oracle),irm:address(irm),lltv:0.86e18
        });
        return keccak256(abi.encode(params));
    }

    function _plan() internal view returns(KratosMorphoLiquidator.LiquidationPlan memory p) {
        p.market = IMorphoBlueKratos.MarketParams({
            loanToken:address(loan),collateralToken:address(collateral),
            oracle:address(oracle),irm:address(irm),lltv:0.86e18
        });
        p.borrower = borrower;
        p.repaidShares = 20;
        p.flashLoanAmount = 100;
        p.amountOutMinimum = 100;
        p.minProfit = 10;
        p.uniswapFee = 3000;
        p.deadline = block.timestamp + 60;
    }

    function testNewExecutorStartsPaused() public {
        KratosMorphoLiquidator fresh = new KratosMorphoLiquidator(
            address(morpho),address(router),owner
        );
        assertTrue(fresh.paused());
    }

    function testOwnerCanBatchAllowlistMorphoAssets() public {
        MockMorphoToken extra = new MockMorphoToken("EXTRA");
        address[] memory assets = new address[](2);
        assets[0] = address(loan); assets[1] = address(extra);
        vm.prank(owner);
        executor.setAssetsAllowed(assets,true);
        assertTrue(executor.allowedAsset(address(loan)));
        assertTrue(executor.allowedAsset(address(extra)));
    }

    function testMarketMustBeExplicitlyAllowlisted() public {
        vm.prank(owner);
        executor.setMarketAllowed(_marketId(),false);
        vm.prank(owner);
        vm.expectRevert(KratosMorphoLiquidator.InvalidMarket.selector);
        executor.executeLiquidation(_plan());
    }

    function testOwnerCanAllowlistOnlyAResolvedMorphoMarket() public {
        bytes32 unknownMarket = bytes32(uint256(123));
        vm.prank(owner);
        vm.expectRevert(KratosMorphoLiquidator.InvalidMarket.selector);
        executor.setMarketAllowed(unknownMarket,true);
    }

    function testHardCapsTransactionGasPriceAt300Gwei() public {
        vm.txGasPrice(300 gwei + 1);
        vm.expectRevert(KratosMorphoLiquidator.GasPriceTooHigh.selector);
        vm.prank(owner);
        executor.executeLiquidation(_plan());
    }

    function testExecutesMorphoFlashLoanLiquidationAndRepaysPrincipal() public {
        vm.prank(owner);
        executor.executeLiquidation(_plan());
        assertEq(loan.balanceOf(address(executor)),0);
        assertEq(loan.balanceOf(owner),80);
        assertEq(collateral.balanceOf(address(executor)),0);
        assertEq(loan.allowance(address(executor),address(morpho)),0);
        assertEq(collateral.allowance(address(executor),address(router)),0);
    }

    function testRejectsDirectFakeCallback() public {
        vm.expectRevert(KratosMorphoLiquidator.UnauthorizedCallback.selector);
        executor.onMorphoFlashLoan(100,bytes("fake"));
    }

    function testRejectsUnapprovedAsset() public {
        vm.prank(owner);
        executor.setAssetAllowed(address(collateral),false);
        vm.prank(owner);
        vm.expectRevert(abi.encodeWithSelector(KratosMorphoLiquidator.AssetNotAllowed.selector,address(collateral)));
        executor.executeLiquidation(_plan());
    }

    function testRejectsInsufficientProfit() public {
        router.setRate(1);
        KratosMorphoLiquidator.LiquidationPlan memory p = _plan();
        p.amountOutMinimum = 1;
        p.minProfit = 50;
        vm.prank(owner);
        vm.expectRevert(abi.encodeWithSelector(KratosMorphoLiquidator.InsufficientProfit.selector,uint256(20),uint256(50)));
        executor.executeLiquidation(p);
    }

    function testPauseStopsExecution() public {
        vm.prank(owner);
        executor.setPaused(true);
        vm.prank(owner);
        vm.expectRevert(KratosMorphoLiquidator.Paused.selector);
        executor.executeLiquidation(_plan());
    }

    function testMultiHopSwapPathUsesExactInputAndPaysOwner() public {
        MockMorphoToken intermediate = new MockMorphoToken("MID");
        vm.prank(owner);
        executor.setAssetAllowed(address(intermediate),true);
        KratosMorphoLiquidator.LiquidationPlan memory p = _plan();
        p.swapPath = abi.encodePacked(
            address(collateral), uint24(3000), address(intermediate),
            uint24(500), address(loan)
        );
        vm.prank(owner);
        executor.executeLiquidation(p);
        assertEq(loan.balanceOf(owner),80);
        assertEq(loan.balanceOf(address(executor)),0);
    }

    function testRejectsWrongChain() public {
        vm.chainId(1);
        vm.prank(owner);
        vm.expectRevert(abi.encodeWithSelector(KratosMorphoLiquidator.UnsupportedChain.selector,uint256(1)));
        executor.executeLiquidation(_plan());
    }

    function testOwnershipRequiresAcceptance() public {
        vm.prank(owner);
        executor.transferOwnership(address(0xCAFE));
        vm.prank(address(0xCAFE));
        executor.acceptOwnership();
        assertEq(executor.owner(),address(0xCAFE));
    }
}
