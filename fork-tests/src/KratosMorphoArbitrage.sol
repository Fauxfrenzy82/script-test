// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

interface IERC20KratosArb {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
    function transfer(address to, uint256 amount) external returns (bool);
}
interface IMorphoFlashLoanKratosArb {
    function flashLoan(address token, uint256 assets, bytes calldata data) external;
}
interface IV2RouterKratosArb {
    function swapExactTokensForTokens(uint256 amountIn,uint256 amountOutMin,address[] calldata path,address to,uint256 deadline)
        external returns (uint256[] memory amounts);
}
interface IV3RouterKratosArb {
    struct ExactInputSingleParams {
        address tokenIn; address tokenOut; uint24 fee; address recipient;
        uint256 deadline; uint256 amountIn; uint256 amountOutMinimum; uint160 sqrtPriceLimitX96;
    }
    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}

/// @title KRATOS Morpho flash-loan cycle arbitrage executor
/// @notice Polygon-only, owner-operated atomic 2-4 hop cycle executor.
/// @dev No arbitrary calls. Only explicitly approved V2/V3 routers and tokens are callable.
contract KratosMorphoArbitrage {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 120;
    uint8 public constant VENUE_V2 = 0;
    uint8 public constant VENUE_UNISWAP_V3 = 1;

    IMorphoFlashLoanKratosArb public immutable morpho;
    address public owner;
    bool public paused;
    mapping(address => bool) public allowedToken;
    mapping(address => uint8) public allowedRouterVenue; // venue + 1; zero means denied

    uint256 private _guard = 1;
    uint256 private _nonce;
    bytes32 private _callbackHash;
    address private _activeAsset;
    uint256 private _activeAmount;
    uint256 private _baselineBalance;

    struct Hop {
        address router;
        address tokenIn;
        address tokenOut;
        uint8 venue;
        uint24 fee;
        uint256 amountOutMinimum;
    }
    struct ArbitragePlan {
        address flashAsset;
        uint256 flashAmount;
        uint256 minProfit;
        uint256 deadline;
        Hop[] hops;
    }

    error Unauthorized();
    error WrongChain(uint256 chainId);
    error InvalidAddress();
    error InvalidPlan();
    error PausedExecution();
    error Busy();
    error UnauthorizedCallback();
    error TokenNotAllowed(address token);
    error RouterNotAllowed(address router);
    error VenueMismatch();
    error InvalidFee(uint24 fee);
    error InvalidDeadline();
    error InputAccountingMismatch(address token,uint256 expected,uint256 actual);
    error OutputAccountingMismatch(address token,uint256 reported,uint256 actual);
    error Unprofitable(uint256 actual,uint256 minimum);
    error TokenCallFailed(address token,bytes4 selector);
    error ProfitTransferMismatch();

    event OwnershipTransferred(address indexed previousOwner,address indexed newOwner);
    event TokenPermissionChanged(address indexed token,bool allowed);
    event RouterPermissionChanged(address indexed router,uint8 venuePlusOne);
    event PauseChanged(bool paused);
    event ArbitrageExecuted(address indexed asset,uint256 flashAmount,uint256 amountOut,uint256 realisedProfit,uint256 hops,bytes32 planHash);

    modifier onlyOwner(){if(msg.sender!=owner)revert Unauthorized();_;}
    modifier nonReentrant(){if(_guard!=1)revert Busy();_guard=2;_;_guard=1;}

    constructor(address morphoAddress,address initialOwner){
        if(block.chainid!=POLYGON_CHAIN_ID)revert WrongChain(block.chainid);
        if(morphoAddress==address(0)||initialOwner==address(0)||morphoAddress.code.length==0)revert InvalidAddress();
        morpho=IMorphoFlashLoanKratosArb(morphoAddress);
        owner=initialOwner;
        emit OwnershipTransferred(address(0),initialOwner);
    }

    function setTokenAllowed(address token,bool allowed) external onlyOwner {
        if(token==address(0)||token.code.length==0)revert InvalidAddress();
        allowedToken[token]=allowed; emit TokenPermissionChanged(token,allowed);
    }
    function setRouterAllowed(address router,uint8 venuePlusOne) external onlyOwner {
        if(router==address(0)||router.code.length==0||venuePlusOne>2)revert InvalidAddress();
        allowedRouterVenue[router]=venuePlusOne; emit RouterPermissionChanged(router,venuePlusOne);
    }

    function setTokensAllowed(address[] calldata tokens,bool allowed) external onlyOwner {
        if(tokens.length==0||tokens.length>20)revert InvalidPlan();
        for(uint256 i;i<tokens.length;i++){
            address token=tokens[i];
            if(token==address(0)||token.code.length==0)revert InvalidAddress();
            allowedToken[token]=allowed;emit TokenPermissionChanged(token,allowed);
        }
    }
    function setRoutersAllowed(address[] calldata routers,uint8[] calldata venuePlusOne) external onlyOwner {
        if(routers.length==0||routers.length>10||routers.length!=venuePlusOne.length)revert InvalidPlan();
        for(uint256 i;i<routers.length;i++){
            address router=routers[i];uint8 venue=venuePlusOne[i];
            if(router==address(0)||router.code.length==0||venue>2)revert InvalidAddress();
            allowedRouterVenue[router]=venue;emit RouterPermissionChanged(router,venue);
        }
    }
    function setPaused(bool value) external onlyOwner {paused=value;emit PauseChanged(value);}
    function transferOwnership(address nextOwner) external onlyOwner {
        if(nextOwner==address(0))revert InvalidAddress();
        address previous=owner;owner=nextOwner;emit OwnershipTransferred(previous,nextOwner);
    }

    function executeArbitrage(ArbitragePlan calldata plan) external onlyOwner nonReentrant {
        if(block.chainid!=POLYGON_CHAIN_ID)revert WrongChain(block.chainid);
        if(paused)revert PausedExecution();
        _validate(plan);
        uint256 baseline=IERC20KratosArb(plan.flashAsset).balanceOf(address(this));
        bytes memory data=abi.encode(plan,_nonce,baseline);
        _callbackHash=keccak256(data);_activeAsset=plan.flashAsset;
        _activeAmount=plan.flashAmount;_baselineBalance=baseline;
        morpho.flashLoan(plan.flashAsset,plan.flashAmount,data);
        _forceApprove(plan.flashAsset,address(morpho),0);
        uint256 finalBalance=IERC20KratosArb(plan.flashAsset).balanceOf(address(this));
        if(finalBalance<baseline)revert Unprofitable(0,plan.minProfit);
        uint256 profit=finalBalance-baseline;
        if(profit<plan.minProfit)revert Unprofitable(profit,plan.minProfit);
        uint256 ownerBefore=IERC20KratosArb(plan.flashAsset).balanceOf(owner);
        _safeTransfer(plan.flashAsset,owner,profit);
        if(IERC20KratosArb(plan.flashAsset).balanceOf(owner)-ownerBefore!=profit)revert ProfitTransferMismatch();
        if(IERC20KratosArb(plan.flashAsset).balanceOf(address(this))!=baseline)revert ProfitTransferMismatch();
        bytes32 planHash=_callbackHash;
        _callbackHash=bytes32(0);_activeAsset=address(0);_activeAmount=0;_baselineBalance=0;_nonce++;
        emit ArbitrageExecuted(plan.flashAsset,plan.flashAmount,profit+plan.flashAmount,profit,plan.hops.length,planHash);
    }

    function onMorphoFlashLoan(uint256 assets,bytes calldata data) external {
        if(msg.sender!=address(morpho)||_guard!=2||keccak256(data)!=_callbackHash||assets!=_activeAmount||_activeAsset==address(0))
            revert UnauthorizedCallback();
        (ArbitragePlan memory plan,uint256 nonce,uint256 baseline)=abi.decode(data,(ArbitragePlan,uint256,uint256));
        if(nonce!=_nonce||baseline!=_baselineBalance||plan.flashAsset!=_activeAsset||plan.flashAmount!=assets)
            revert UnauthorizedCallback();
        if(IERC20KratosArb(plan.flashAsset).balanceOf(address(this))!=baseline+assets)revert InvalidPlan();
        address current=plan.flashAsset;
        uint256 amount=assets;
        for(uint256 i=0;i<plan.hops.length;i++){
            Hop memory hop=plan.hops[i];
            if(hop.tokenIn!=current)revert InvalidPlan();
            amount=_swap(hop,amount,plan.deadline);
            current=hop.tokenOut;
        }
        if(current!=plan.flashAsset)revert InvalidPlan();
        uint256 finalBalance=IERC20KratosArb(plan.flashAsset).balanceOf(address(this));
        if(finalBalance<baseline+assets+plan.minProfit)revert Unprofitable(finalBalance>baseline+assets?finalBalance-baseline-assets:0,plan.minProfit);
        _forceApprove(plan.flashAsset,address(morpho),assets);
    }

    function _validate(ArbitragePlan calldata plan) internal view {
        if(plan.flashAsset==address(0)||!allowedToken[plan.flashAsset]||plan.flashAmount==0||plan.minProfit==0)revert InvalidPlan();
        if(plan.deadline<block.timestamp||plan.deadline>block.timestamp+MAX_DEADLINE_WINDOW)revert InvalidDeadline();
        if(plan.hops.length<2||plan.hops.length>4)revert InvalidPlan();
        address current=plan.flashAsset;
        for(uint256 i=0;i<plan.hops.length;i++){
            Hop calldata hop=plan.hops[i];
            if(hop.tokenIn!=current||hop.tokenOut==address(0)||hop.tokenOut==hop.tokenIn)revert InvalidPlan();
            if(!allowedToken[hop.tokenIn]||!allowedToken[hop.tokenOut])revert TokenNotAllowed(hop.tokenIn);
            uint8 configured=allowedRouterVenue[hop.router];
            if(configured==0)revert RouterNotAllowed(hop.router);
            if(configured!=hop.venue+1)revert VenueMismatch();
            if(hop.venue==VENUE_UNISWAP_V3){
                if(hop.fee!=100&&hop.fee!=500&&hop.fee!=3000&&hop.fee!=10000)revert InvalidFee(hop.fee);
            } else if(hop.venue!=VENUE_V2||hop.fee!=0) revert VenueMismatch();
            if(hop.amountOutMinimum==0)revert InvalidPlan();
            current=hop.tokenOut;
        }
        if(current!=plan.flashAsset)revert InvalidPlan();
    }

    function _swap(Hop memory hop,uint256 amountIn,uint256 deadline) internal returns(uint256 amountOut){
        uint256 inBefore=IERC20KratosArb(hop.tokenIn).balanceOf(address(this));
        uint256 outBefore=IERC20KratosArb(hop.tokenOut).balanceOf(address(this));
        _forceApprove(hop.tokenIn,hop.router,amountIn);
        uint256 reported;
        if(hop.venue==VENUE_V2){
            address[] memory path=new address[](2);path[0]=hop.tokenIn;path[1]=hop.tokenOut;
            uint256[] memory amounts=IV2RouterKratosArb(hop.router).swapExactTokensForTokens(
                amountIn,hop.amountOutMinimum,path,address(this),deadline);
            reported=amounts[amounts.length-1];
        } else {
            reported=IV3RouterKratosArb(hop.router).exactInputSingle(IV3RouterKratosArb.ExactInputSingleParams({
                tokenIn:hop.tokenIn,tokenOut:hop.tokenOut,fee:hop.fee,recipient:address(this),
                deadline:deadline,amountIn:amountIn,amountOutMinimum:hop.amountOutMinimum,sqrtPriceLimitX96:0
            }));
        }
        _forceApprove(hop.tokenIn,hop.router,0);
        uint256 inAfter=IERC20KratosArb(hop.tokenIn).balanceOf(address(this));
        uint256 outAfter=IERC20KratosArb(hop.tokenOut).balanceOf(address(this));
        if(inBefore<inAfter||inBefore-inAfter!=amountIn)revert InputAccountingMismatch(hop.tokenIn,amountIn,inBefore>=inAfter?inBefore-inAfter:0);
        if(outAfter<outBefore)revert OutputAccountingMismatch(hop.tokenOut,reported,0);
        amountOut=outAfter-outBefore;
        if(amountOut!=reported||amountOut<hop.amountOutMinimum)revert OutputAccountingMismatch(hop.tokenOut,reported,amountOut);
    }

    function _forceApprove(address token,address spender,uint256 amount) internal {
        _safeCall(token,abi.encodeWithSelector(IERC20KratosArb.approve.selector,spender,0),IERC20KratosArb.approve.selector);
        _safeCall(token,abi.encodeWithSelector(IERC20KratosArb.approve.selector,spender,amount),IERC20KratosArb.approve.selector);
    }
    function _safeTransfer(address token,address to,uint256 amount) internal {
        _safeCall(token,abi.encodeWithSelector(IERC20KratosArb.transfer.selector,to,amount),IERC20KratosArb.transfer.selector);
    }
    function _safeCall(address token,bytes memory data,bytes4 selector) internal {
        (bool ok,bytes memory result)=token.call(data);
        if(!ok||(result.length!=0&&!abi.decode(result,(bool))))revert TokenCallFailed(token,selector);
    }
}
