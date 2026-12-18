// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20LiquidationModule {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
    function transfer(address recipient, uint256 amount) external returns (bool);
    function transferFrom(address sender, address recipient, uint256 amount) external returns (bool);
}

interface IAaveLiquidationPool {
    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address user,
        uint256 debtToCover,
        bool receiveAToken
    ) external;
}

interface IUniswapV3LiquidationRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function exactInputSingle(ExactInputSingleParams calldata params)
        external
        payable
        returns (uint256 amountOut);
}

interface IKratosExecutorOwner {
    function owner() external view returns (address);
    function aavePool() external view returns (address);
}

/// @title KRATOS Aave V3 liquidation strategy module
/// @notice Called only by KratosFlashLoanExecutor from an allowlisted call sequence.
/// @dev The flash-loan engine supplies debt tokens; this module liquidates and swaps collateral,
///      then returns the complete debt-token balance delta to the engine for repayment/profit settlement.
contract KratosAaveLiquidationModule {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 180;

    address public immutable executor;
    address public immutable owner;
    address public immutable aavePool;
    address public immutable swapRouter;

    mapping(address => bool) public allowedAsset;

    uint256 private _guard = 1;
    bool public paused;

    struct LiquidationPlan {
        address collateralAsset;
        address debtAsset;
        address borrower;
        uint256 debtToCover;
        uint24 uniswapFee;
        uint256 amountOutMinimum;
        uint256 deadline;
    }

    error Unauthorized();
    error ZeroAddress();
    error InvalidConfiguration();
    error UnsupportedChain(uint256 actualChainId);
    error ReentrantCall();
    error PausedExecution();
    error AssetNotAllowed(address asset);
    error InvalidPlan();
    error UnsupportedFeeTier(uint24 fee);
    error InvalidDeadline();
    error UnexpectedDebtFunding(uint256 actual, uint256 expected);
    error UnexpectedDebtSpend();
    error NoDebtRepaid();
    error NoCollateralReceived();
    error CollateralNotFullySwapped();
    error SwapAccountingMismatch(uint256 reported, uint256 actual);
    error InsufficientSwapOutput(uint256 received, uint256 minimum);
    error TokenCallFailed(address token, bytes4 selector);
    error DustAccountingMismatch();

    event AssetPermissionChanged(address indexed asset, bool allowed);
    event PauseChanged(bool paused);
    event TokenRescued(address indexed token, address indexed recipient, uint256 amount);
    event AaveLiquidationModuleExecuted(
        address indexed borrower,
        address indexed debtAsset,
        address indexed collateralAsset,
        uint256 debtBorrowed,
        uint256 debtRepaid,
        uint256 collateralReceived,
        uint256 swapOutput,
        uint256 returnedToExecutor
    );

    modifier onlyExecutor() {
        if (msg.sender != executor) revert Unauthorized();
        _;
    }

    modifier onlyOwner() {
        if (msg.sender != owner) revert Unauthorized();
        _;
    }

    modifier nonReentrant() {
        if (_guard != 1) revert ReentrantCall();
        _guard = 2;
        _;
        _guard = 1;
    }

    modifier onlyWhenIdle() {
        if (_guard != 1) revert ReentrantCall();
        _;
    }

    modifier whenNotPaused() {
        if (paused) revert PausedExecution();
        _;
    }

    constructor(address executor_, address aavePool_, address router_, address owner_) {
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        if (
            executor_ == address(0) ||
            aavePool_ == address(0) ||
            router_ == address(0) ||
            owner_ == address(0)
        ) revert ZeroAddress();
        if (executor_.code.length == 0) revert InvalidConfiguration();
        if (aavePool_.code.length == 0) revert InvalidConfiguration();
        if (router_.code.length == 0) revert InvalidConfiguration();
        if (IKratosExecutorOwner(executor_).owner() != owner_) revert InvalidConfiguration();
        if (IKratosExecutorOwner(executor_).aavePool() != aavePool_) revert InvalidConfiguration();

        executor = executor_;
        aavePool = aavePool_;
        swapRouter = router_;
        owner = owner_;
    }

    function setAssetAllowed(address asset, bool allowed) external onlyOwner onlyWhenIdle {
        if (asset == address(0) || (allowed && asset.code.length == 0)) revert InvalidConfiguration();
        allowedAsset[asset] = allowed;
        emit AssetPermissionChanged(asset, allowed);
    }

    function setPaused(bool value) external onlyOwner onlyWhenIdle {
        paused = value;
        emit PauseChanged(value);
    }

    /// @notice Execute the strategy after the executor has transferred exactly debtToCover tokens here.
    /// @return returnedToExecutor Newly generated debt-token balance returned to the flash-loan engine.
    function executeLiquidation(LiquidationPlan calldata plan)
        external
        nonReentrant
        onlyExecutor
        whenNotPaused
        returns (uint256 returnedToExecutor)
    {
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        _validatePlan(plan);

        uint256 baselineDebt = IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this));
        if (!IERC20LiquidationModule(plan.debtAsset).transferFrom(
            executor, address(this), plan.debtToCover
        )) revert TokenCallFailed(plan.debtAsset, IERC20LiquidationModule.transferFrom.selector);
        uint256 expectedDebtBalance = baselineDebt + plan.debtToCover;
        uint256 actualDebtBalance = IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this));
        if (actualDebtBalance != expectedDebtBalance) {
            revert UnexpectedDebtFunding(actualDebtBalance, expectedDebtBalance);
        }

        uint256 baselineCollateral =
            IERC20LiquidationModule(plan.collateralAsset).balanceOf(address(this));

        _forceApprove(plan.debtAsset, aavePool, plan.debtToCover);
        IAaveLiquidationPool(aavePool).liquidationCall(
            plan.collateralAsset,
            plan.debtAsset,
            plan.borrower,
            plan.debtToCover,
            false
        );
        _forceApprove(plan.debtAsset, aavePool, 0);

        uint256 debtAfterLiquidation =
            IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this));
        if (debtAfterLiquidation >= expectedDebtBalance) revert NoDebtRepaid();
        if (debtAfterLiquidation < baselineDebt) revert UnexpectedDebtSpend();
        uint256 debtRepaid = expectedDebtBalance - debtAfterLiquidation;

        uint256 collateralAfter =
            IERC20LiquidationModule(plan.collateralAsset).balanceOf(address(this));
        if (collateralAfter <= baselineCollateral) revert NoCollateralReceived();
        uint256 collateralReceived = collateralAfter - baselineCollateral;

        uint256 debtBeforeSwap = IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this));
        _forceApprove(plan.collateralAsset, swapRouter, collateralReceived);
        uint256 reportedSwapOutput = IUniswapV3LiquidationRouter(swapRouter).exactInputSingle(
            IUniswapV3LiquidationRouter.ExactInputSingleParams({
                tokenIn: plan.collateralAsset,
                tokenOut: plan.debtAsset,
                fee: plan.uniswapFee,
                recipient: address(this),
                deadline: plan.deadline,
                amountIn: collateralReceived,
                amountOutMinimum: plan.amountOutMinimum,
                sqrtPriceLimitX96: 0
            })
        );
        _forceApprove(plan.collateralAsset, swapRouter, 0);

        uint256 debtAfterSwap = IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this));
        if (debtAfterSwap < debtBeforeSwap) revert SwapAccountingMismatch(reportedSwapOutput, 0);
        uint256 actualSwapOutput = debtAfterSwap - debtBeforeSwap;
        if (actualSwapOutput != reportedSwapOutput) {
            revert SwapAccountingMismatch(reportedSwapOutput, actualSwapOutput);
        }
        if (actualSwapOutput < plan.amountOutMinimum) {
            revert InsufficientSwapOutput(actualSwapOutput, plan.amountOutMinimum);
        }
        if (
            IERC20LiquidationModule(plan.collateralAsset).balanceOf(address(this)) !=
            baselineCollateral
        ) revert CollateralNotFullySwapped();

        if (debtAfterSwap < baselineDebt) revert UnexpectedDebtSpend();
        returnedToExecutor = debtAfterSwap - baselineDebt;
        _safeTransfer(plan.debtAsset, executor, returnedToExecutor);
        if (IERC20LiquidationModule(plan.debtAsset).balanceOf(address(this)) != baselineDebt) {
            revert DustAccountingMismatch();
        }

        emit AaveLiquidationModuleExecuted(
            plan.borrower,
            plan.debtAsset,
            plan.collateralAsset,
            plan.debtToCover,
            debtRepaid,
            collateralReceived,
            actualSwapOutput,
            returnedToExecutor
        );
    }

    function rescueToken(address token, uint256 amount) external onlyOwner nonReentrant {
        if (token == address(0) || token.code.length == 0 || amount == 0) revert InvalidConfiguration();
        _safeTransfer(token, owner, amount);
        emit TokenRescued(token, owner, amount);
    }

    function _validatePlan(LiquidationPlan calldata plan) private view {
        if (
            plan.collateralAsset == address(0) ||
            plan.debtAsset == address(0) ||
            plan.borrower == address(0) ||
            plan.borrower == address(this) ||
            plan.collateralAsset == plan.debtAsset ||
            plan.debtToCover == 0 ||
            plan.amountOutMinimum == 0
        ) revert InvalidPlan();

        if (!allowedAsset[plan.collateralAsset]) revert AssetNotAllowed(plan.collateralAsset);
        if (!allowedAsset[plan.debtAsset]) revert AssetNotAllowed(plan.debtAsset);

        if (
            plan.uniswapFee != 100 &&
            plan.uniswapFee != 500 &&
            plan.uniswapFee != 3000 &&
            plan.uniswapFee != 10000
        ) revert UnsupportedFeeTier(plan.uniswapFee);

        if (
            plan.deadline < block.timestamp ||
            plan.deadline > block.timestamp + MAX_DEADLINE_WINDOW
        ) revert InvalidDeadline();
    }

    function _forceApprove(address token, address spender, uint256 value) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20LiquidationModule.approve.selector, spender, 0));
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20LiquidationModule.approve.selector, spender, value));
    }

    function _safeTransfer(address token, address recipient, uint256 amount) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20LiquidationModule.transfer.selector, recipient, amount));
    }

    function _callOptionalReturn(address token, bytes memory data) private {
        (bool success, bytes memory returndata) = token.call(data);
        if (!success || (returndata.length != 0 && !abi.decode(returndata, (bool)))) {
            bytes4 selector;
            assembly {
                selector := mload(add(data, 32))
            }
            revert TokenCallFailed(token, selector);
        }
    }
}
