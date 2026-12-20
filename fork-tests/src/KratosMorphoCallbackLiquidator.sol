// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Polygon Morpho Blue liquidation executor using Morpho's liquidation callback.
/// @dev No flash loan or debt-principal borrowing. Morpho transfers collateral, calls
///      onMorphoLiquidate, then pulls the exact repayment atomically. Any shortfall reverts.
interface IERC20KratosCallback {
    function balanceOf(address) external view returns (uint256);
    function approve(address,uint256) external returns (bool);
    function transfer(address,uint256) external returns (bool);
}

interface IMorphoKratosCallback {
    struct MarketParams { address loanToken; address collateralToken; address oracle; address irm; uint256 lltv; }
    function liquidate(MarketParams calldata,address,uint256,uint256,bytes calldata)
        external returns (uint256 assetsSeized,uint256 assetsRepaid);
    function idToMarketParams(bytes32) external view returns (address,address,address,address,uint256);
    function market(bytes32) external view returns (uint128,uint128,uint128,uint128,uint128,uint128);
}

interface IUniV3KratosCallback {
    struct ExactInputSingleParams {
        address tokenIn; address tokenOut; uint24 fee; address recipient;
        uint256 deadline; uint256 amountIn; uint256 amountOutMinimum; uint160 sqrtPriceLimitX96;
    }
    struct ExactInputParams { bytes path; address recipient; uint256 deadline; uint256 amountIn; uint256 amountOutMinimum; }
    function exactInputSingle(ExactInputSingleParams calldata) external payable returns (uint256);
    function exactInput(ExactInputParams calldata) external payable returns (uint256);
}

contract KratosMorphoCallbackLiquidator {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 120;
    IMorphoKratosCallback public immutable morpho;
    IUniV3KratosCallback public immutable router;
    address public owner;
    bool public paused = true;
    uint256 private guard = 1;
    bytes32 private activeHash;
    uint256 private nonce;
    uint256 private baselineDebt;
    uint256 private baselineCollateral;
    address private activeDebt;
    address private activeCollateral;

    mapping(address => bool) public allowedAsset;
    mapping(bytes32 => bool) public allowedMarket;

    struct Plan {
        IMorphoKratosCallback.MarketParams market;
        address borrower;
        uint256 repaidShares;
        uint256 amountOutMinimum;
        uint256 minProfit;
        uint24 fee;
        uint256 deadline;
        bytes swapPath;
    }

    error Unauthorized(); error InvalidPlan(); error Paused(); error Busy();
    error InvalidMarket(); error InvalidAsset(); error InvalidCallback();
    error NoLiquidation(); error NoCollateral(); error InsufficientOutput();
    error InsufficientProfit(); error CollateralDust(); error TokenFailure();
    error UnsupportedChain(); error ProfitTransferFailure();

    event CallbackLiquidationExecuted(bytes32 indexed marketId,address indexed borrower,
        address indexed debtToken,uint256 repaidAssets,uint256 collateralSeized,
        uint256 swapOutput,uint256 netTokenProfit);
    event PermissionChanged(address indexed asset,bool allowed);
    event MarketPermissionChanged(bytes32 indexed marketId,bool allowed);
    event PauseChanged(bool paused);

    modifier onlyOwner() { if(msg.sender!=owner) revert Unauthorized(); _; }

    constructor(address morphoAddress,address routerAddress,address ownerAddress) {
        if(morphoAddress==address(0)||routerAddress==address(0)||ownerAddress==address(0)
            ||morphoAddress.code.length==0||routerAddress.code.length==0) revert InvalidPlan();
        morpho=IMorphoKratosCallback(morphoAddress);
        router=IUniV3KratosCallback(routerAddress);
        owner=ownerAddress;
    }

    function setPaused(bool value) external onlyOwner { paused=value; emit PauseChanged(value); }
    function setAssetAllowed(address asset,bool allowed) external onlyOwner {
        if(asset==address(0)||(allowed&&asset.code.length==0)) revert InvalidAsset();
        allowedAsset[asset]=allowed; emit PermissionChanged(asset,allowed);
    }
    function setMarketAllowed(bytes32 id,bool allowed) external onlyOwner {
        if(allowed) {
            (address loan,address collateral,address oracle,address irm,uint256 lltv)=morpho.idToMarketParams(id);
            if(loan==address(0)||collateral==address(0)||oracle==address(0)||irm==address(0)
                ||loan==collateral||lltv==0||id!=keccak256(abi.encode(
                    IMorphoKratosCallback.MarketParams(loan,collateral,oracle,irm,lltv)))) revert InvalidMarket();
        }
        allowedMarket[id]=allowed; emit MarketPermissionChanged(id,allowed);
    }

    function executeLiquidation(Plan calldata plan) external onlyOwner {
        if(block.chainid!=POLYGON_CHAIN_ID) revert UnsupportedChain();
        if(paused) revert Paused();
        if(guard!=1) revert Busy();
        _validate(plan);
        address debt=plan.market.loanToken; address collateral=plan.market.collateralToken;
        baselineDebt=IERC20KratosCallback(debt).balanceOf(address(this));
        baselineCollateral=IERC20KratosCallback(collateral).balanceOf(address(this));
        if(baselineDebt!=0||baselineCollateral!=0) revert InvalidPlan();
        bytes memory data=abi.encode(plan,nonce,baselineDebt,baselineCollateral);
        activeHash=keccak256(data); activeDebt=debt; activeCollateral=collateral; guard=2;

        (uint256 seized,uint256 repaid)=morpho.liquidate(plan.market,plan.borrower,0,plan.repaidShares,data);
        if(repaid==0||seized==0) revert NoLiquidation();
        if(guard!=2) revert InvalidCallback();
        uint256 finalDebt=IERC20KratosCallback(debt).balanceOf(address(this));
        if(finalDebt<baselineDebt+plan.minProfit) revert InsufficientProfit();
        uint256 profit=finalDebt-baselineDebt;
        guard=1; activeHash=bytes32(0); activeDebt=address(0); activeCollateral=address(0);
        baselineDebt=0; baselineCollateral=0; nonce++;
        _safeTransfer(debt,owner,profit);
        if(IERC20KratosCallback(debt).balanceOf(address(this))!=baselineDebt) {
            // The executor is intentionally inventory-free; unexpected residuals fail closed.
            revert ProfitTransferFailure();
        }
        emit CallbackLiquidationExecuted(keccak256(abi.encode(plan.market)),plan.borrower,
            debt,repaid,seized,profit,profit);
    }

    /// @notice Called by Morpho after collateral transfer and before Morpho pulls loan-token repayment.
    function onMorphoLiquidate(uint256 repaidAssets,bytes calldata data) external {
        if(msg.sender!=address(morpho)||guard!=2||activeHash!=keccak256(data)
            ||activeDebt==address(0)||repaidAssets==0) revert InvalidCallback();
        (Plan memory plan,uint256 expectedNonce,uint256 debtBase,uint256 collateralBase)=
            abi.decode(data,(Plan,uint256,uint256,uint256));
        if(expectedNonce!=nonce||debtBase!=baselineDebt||collateralBase!=baselineCollateral
            ||plan.market.loanToken!=activeDebt||plan.market.collateralToken!=activeCollateral) revert InvalidCallback();

        uint256 collateralBalance=IERC20KratosCallback(activeCollateral).balanceOf(address(this));
        if(collateralBalance<=collateralBase) revert NoCollateral();
        uint256 received=collateralBalance-collateralBase;
        uint256 debtBeforeSwap=IERC20KratosCallback(activeDebt).balanceOf(address(this));
        _safeApprove(activeCollateral,address(router),received);
        uint256 output;
        if(plan.swapPath.length==0) {
            if(plan.fee!=100&&plan.fee!=500&&plan.fee!=3000&&plan.fee!=10000) revert InvalidPlan();
            output=router.exactInputSingle(IUniV3KratosCallback.ExactInputSingleParams({
                tokenIn:activeCollateral,tokenOut:activeDebt,fee:plan.fee,recipient:address(this),
                deadline:plan.deadline,amountIn:received,amountOutMinimum:plan.amountOutMinimum,
                sqrtPriceLimitX96:0
            }));
        } else {
            _validatePath(plan.swapPath,activeCollateral,activeDebt);
            output=router.exactInput(IUniV3KratosCallback.ExactInputParams({
                path:plan.swapPath,recipient:address(this),deadline:plan.deadline,
                amountIn:received,amountOutMinimum:plan.amountOutMinimum
            }));
        }
        _safeApprove(activeCollateral,address(router),0);
        uint256 debtBalance=IERC20KratosCallback(activeDebt).balanceOf(address(this));
        if(debtBalance<debtBeforeSwap||debtBalance-debtBeforeSwap!=output
            ||debtBalance<debtBase||output<plan.amountOutMinimum
            ||debtBalance<debtBase+repaidAssets+plan.minProfit) revert InsufficientOutput();
        if(IERC20KratosCallback(activeCollateral).balanceOf(address(this))!=collateralBase) revert CollateralDust();
        // Morpho pulls exactly repaidAssets after this callback returns. No flash loan is used.
        _safeApprove(activeDebt,address(morpho),repaidAssets);
    }

    function _validate(Plan calldata p) private view {
        if(p.borrower==address(0)||p.borrower==address(this)||p.repaidShares==0
            ||p.amountOutMinimum==0||p.minProfit==0||p.market.loanToken==p.market.collateralToken
            ||p.market.loanToken==address(0)||p.market.collateralToken==address(0)
            ||p.market.oracle.code.length==0||p.market.irm.code.length==0) revert InvalidPlan();
        if(!allowedAsset[p.market.loanToken]||!allowedAsset[p.market.collateralToken]) revert InvalidAsset();
        bytes32 id=keccak256(abi.encode(p.market));
        if(!allowedMarket[id]) revert InvalidMarket();
        (address loan,address collateral,address oracle,address irm,uint256 lltv)=morpho.idToMarketParams(id);
        if(loan!=p.market.loanToken||collateral!=p.market.collateralToken||oracle!=p.market.oracle
            ||irm!=p.market.irm||lltv!=p.market.lltv) revert InvalidMarket();
        (,,uint128 borrowAssets,uint128 borrowShares,,)=morpho.market(id);
        if(borrowAssets==0||borrowShares==0) revert InvalidMarket();
        if(p.deadline<block.timestamp||p.deadline>block.timestamp+MAX_DEADLINE_WINDOW) revert InvalidPlan();
        if(p.swapPath.length==0) {
            if(p.fee!=100&&p.fee!=500&&p.fee!=3000&&p.fee!=10000) revert InvalidPlan();
        } else _validatePath(p.swapPath,p.market.collateralToken,p.market.loanToken);
    }

    function _validatePath(bytes memory path,address first,address last) private pure {
        if(path.length<43||(path.length-20)%23!=0||(path.length-20)/23>3) revert InvalidPlan();
        address a; address b;
        assembly { a := shr(96,mload(add(path,32))) b := shr(96,mload(add(add(path,32),sub(mload(path),20)))) }
        if(a!=first||b!=last) revert InvalidPlan();
        for(uint256 i=20;i<path.length;i+=23) {
            uint24 fee;
            assembly { fee := shr(232,mload(add(add(path,32),sub(i,0)))) }
            if(fee!=100&&fee!=500&&fee!=3000&&fee!=10000) revert InvalidPlan();
        }
    }
    function _safeApprove(address token,address spender,uint256 amount) private {
        (bool ok,bytes memory ret)=token.call(abi.encodeWithSelector(IERC20KratosCallback.approve.selector,spender,amount));
        if(!ok||(ret.length!=0&&!abi.decode(ret,(bool)))) revert TokenFailure();
    }
    function _safeTransfer(address token,address to,uint256 amount) private {
        (bool ok,bytes memory ret)=token.call(abi.encodeWithSelector(IERC20KratosCallback.transfer.selector,to,amount));
        if(!ok||(ret.length!=0&&!abi.decode(ret,(bool)))) revert TokenFailure();
    }
}
