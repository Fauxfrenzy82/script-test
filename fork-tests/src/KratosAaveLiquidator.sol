// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Minimal ERC-20 surface used by the executor.
interface IERC20Kratos {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
    function transfer(address recipient, uint256 amount) external returns (bool);
}

interface IPoolAddressesProviderKratos {
    function getPool() external view returns (address);
}

interface IAaveV3PoolKratos {
    function flashLoanSimple(
        address receiverAddress,
        address asset,
        uint256 amount,
        bytes calldata params,
        uint16 referralCode
    ) external;

    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address user,
        uint256 debtToCover,
        bool receiveAToken
    ) external;

    function getReservesList() external view returns (address[] memory);
    function FLASHLOAN_PREMIUM_TOTAL() external view returns (uint128);
}

interface IFlashLoanSimpleReceiverKratos {
    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external returns (bool);

    function ADDRESSES_PROVIDER() external view returns (IPoolAddressesProviderKratos);
    function POOL() external view returns (IAaveV3PoolKratos);
}

interface IUniswapV3SwapRouterKratos {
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

/// @title KRATOS Aave V3 Liquidation Executor
/// @notice Polygon-only, owner-operated, single-hop Aave V3 flash-loan liquidator.
/// @dev This contract deliberately has no arbitrary-call facility. It can only:
///      1) borrow one allowlisted debt asset from the configured Aave market,
///      2) call Aave liquidationCall for the supplied borrower and pair,
///      3) swap only the newly received collateral through one immutable Uniswap V3 router,
///      4) repay the flash loan plus premium, and
///      5) transfer realised debt-token profit to the owner.
///      Off-chain discovery and profitability checks remain KRATOS worker responsibilities.
contract KratosAaveLiquidator is IFlashLoanSimpleReceiverKratos {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 180;

    address public immutable addressesProvider;
    address public immutable swapRouter;

    address public owner;
    bool public paused;

    mapping(address => bool) public allowedAsset;

    uint256 private _guard = 1;
    uint256 private _executionNonce;
    address private _activePool;
    address private _activeDebtAsset;
    uint256 private _activeAmount;
    uint256 private _activeBaselineDebt;
    bytes32 private _activeCallbackHash;

    uint256 private _activePremium;
    uint256 private _activeCollateralReceived;
    uint256 private _activeSwapOutput;

    struct LiquidationPlan {
        address collateralAsset;
        address debtAsset;
        address borrower;
        uint256 debtToCover;
        uint24 uniswapFee;
        uint256 amountOutMinimum;
        uint256 minProfit; // Debt-token units after flash-loan repayment; excludes transaction gas.
        uint256 deadline;
    }

    error Unauthorized();
    error ZeroAddress();
    error UnsupportedChain(uint256 actualChainId);
    error InvalidConfiguration();
    error PausedExecution();
    error ReentrantCall();
    error ActiveExecution();
    error InvalidPlan();
    error AssetNotAllowed(address asset);
    error UnsupportedFeeTier(uint24 fee);
    error InvalidDeadline();
    error InvalidPool(address pool);
    error InvalidRouter(address router);
    error UnauthorizedCallback();
    error UnexpectedFlashLoanBalance();
    error NoCollateralReceived();
    error CollateralNotFullySwapped();
    error NoDebtRepaid();
    error InsufficientSwapOutput(uint256 received, uint256 minimum);
    error InsufficientProfit(uint256 available, uint256 required);
    error TokenCallFailed(address token, bytes4 selector);
    error ProfitTransferMismatch();
    error SwapAccountingMismatch(uint256 reported, uint256 actual);
    error UnexpectedDebtSpend();

    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);
    event AssetPermissionChanged(address indexed asset, bool allowed);
    event PauseChanged(bool paused);
    event TokenRescued(address indexed token, address indexed recipient, uint256 amount);
    event LiquidationStarted(bytes32 indexed planHash, address indexed pool, address indexed borrower, address debtAsset, uint256 debtBorrowed);
    event LiquidationExecuted(
        address indexed borrower,
        address indexed debtAsset,
        address indexed collateralAsset,
        uint256 debtBorrowed,
        uint256 flashLoanPremium,
        uint256 collateralReceived,
        uint256 debtAssetSwapOutput,
        uint256 realisedProfit
    );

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

    modifier whenNotPaused() {
        if (paused) revert PausedExecution();
        _;
    }

    modifier onlyWhenIdle() {
        if (_activePool != address(0) || _guard != 1) revert ActiveExecution();
        _;
    }

    function ADDRESSES_PROVIDER() external view override returns (IPoolAddressesProviderKratos) {
        return IPoolAddressesProviderKratos(addressesProvider);
    }

    function POOL() external view override returns (IAaveV3PoolKratos) {
        return IAaveV3PoolKratos(IPoolAddressesProviderKratos(addressesProvider).getPool());
    }

    constructor(address provider, address router, address initialOwner) {
        if (provider == address(0) || router == address(0) || initialOwner == address(0)) {
            revert ZeroAddress();
        }
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        if (provider.code.length == 0) revert InvalidConfiguration();
        if (router.code.length == 0) revert InvalidRouter(router);

        address pool = IPoolAddressesProviderKratos(provider).getPool();
        if (pool == address(0) || pool.code.length == 0) revert InvalidPool(pool);

        addressesProvider = provider;
        swapRouter = router;
        owner = initialOwner;
        emit OwnershipTransferred(address(0), initialOwner);
    }

    function setAssetAllowed(address asset, bool allowed) external onlyOwner onlyWhenIdle {
        if (asset == address(0) || asset.code.length == 0) revert InvalidConfiguration();
        allowedAsset[asset] = allowed;
        emit AssetPermissionChanged(asset, allowed);
    }

    function setAssetsAllowed(address[] calldata assets, bool allowed) external onlyOwner onlyWhenIdle {
        if (assets.length == 0 || assets.length > 20) revert InvalidConfiguration();
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            if (asset == address(0) || asset.code.length == 0) revert InvalidConfiguration();
            allowedAsset[asset] = allowed;
            emit AssetPermissionChanged(asset, allowed);
        }
    }

    function setPaused(bool value) external onlyOwner onlyWhenIdle {
        paused = value;
        emit PauseChanged(value);
    }

    function rescueToken(address token, uint256 amount)
        external
        nonReentrant
        onlyOwner
    {
        if (token == address(0) || token.code.length == 0 || amount == 0) revert InvalidConfiguration();
        emit TokenRescued(token, owner, amount);
        _safeTransfer(token, owner, amount);
    }

    function transferOwnership(address newOwner) external onlyOwner onlyWhenIdle {
        if (newOwner == address(0)) revert ZeroAddress();
        address previous = owner;
        owner = newOwner;
        emit OwnershipTransferred(previous, newOwner);
    }

    /// @notice Execute one atomic Aave liquidation using an Aave V3 simple flash loan.
    /// @param plan All execution constraints. minProfit is the required debt-token surplus after Aave repayment, before transaction gas.
    /// @return realisedProfit Debt-asset units transferred to the owner after flash-loan repayment.
    function executeLiquidation(LiquidationPlan calldata plan)
        external
        nonReentrant
        onlyOwner
        whenNotPaused
        returns (uint256 realisedProfit)
    {
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        _validatePlan(plan);

        address pool = IPoolAddressesProviderKratos(addressesProvider).getPool();
        if (pool == address(0) || pool.code.length == 0) revert InvalidPool(pool);
        if (_activePool != address(0)) revert ActiveExecution();

        uint256 baselineDebt = IERC20Kratos(plan.debtAsset).balanceOf(address(this));
        uint256 nonce = ++_executionNonce;
        bytes memory callbackData = abi.encode(plan, baselineDebt, nonce);

        _activePool = pool;
        _activeDebtAsset = plan.debtAsset;
        _activeAmount = plan.debtToCover;
        _activeBaselineDebt = baselineDebt;
        _activeCallbackHash = keccak256(callbackData);
        emit LiquidationStarted(_activeCallbackHash, pool, plan.borrower, plan.debtAsset, plan.debtToCover);

        _activePremium = 0;
        _activeCollateralReceived = 0;
        _activeSwapOutput = 0;

        IAaveV3PoolKratos(pool).flashLoanSimple(
            address(this),
            plan.debtAsset,
            plan.debtToCover,
            callbackData,
            0
        );

        _forceApprove(plan.debtAsset, pool, 0);

        _activePool = address(0);
        _activeDebtAsset = address(0);
        _activeAmount = 0;
        _activeBaselineDebt = 0;
        _activeCallbackHash = bytes32(0);

        uint256 finalDebtBalance = IERC20Kratos(plan.debtAsset).balanceOf(address(this));
        if (finalDebtBalance < baselineDebt) {
            revert InsufficientProfit(0, plan.minProfit);
        }

        realisedProfit = finalDebtBalance - baselineDebt;
        if (realisedProfit < plan.minProfit) {
            revert InsufficientProfit(realisedProfit, plan.minProfit);
        }

        uint256 ownerBalanceBefore = IERC20Kratos(plan.debtAsset).balanceOf(owner);
        _safeTransfer(plan.debtAsset, owner, realisedProfit);
        uint256 ownerBalanceAfter = IERC20Kratos(plan.debtAsset).balanceOf(owner);
        if (ownerBalanceAfter - ownerBalanceBefore != realisedProfit) revert ProfitTransferMismatch();

        // Exact equality is intentional: no token dust may be consumed or left as false profit.
        if (IERC20Kratos(plan.debtAsset).balanceOf(address(this)) != baselineDebt) {
            revert ProfitTransferMismatch();
        }

        emit LiquidationExecuted(
            plan.borrower,
            plan.debtAsset,
            plan.collateralAsset,
            plan.debtToCover,
            _activePremium,
            _activeCollateralReceived,
            _activeSwapOutput,
            realisedProfit
        );
    }

    /// @notice Aave V3 flash-loan callback. Only the active Aave pool may call this function.
    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external override returns (bool) {
        if (
            msg.sender != _activePool ||
            initiator != address(this) ||
            asset != _activeDebtAsset ||
            amount != _activeAmount ||
            _activePool == address(0) ||
            _guard != 2 ||
            keccak256(params) != _activeCallbackHash
        ) {
            revert UnauthorizedCallback();
        }
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);

        (LiquidationPlan memory plan, uint256 baselineDebt, uint256 nonce) =
            abi.decode(params, (LiquidationPlan, uint256, uint256));
        if (
            baselineDebt != _activeBaselineDebt ||
            nonce != _executionNonce ||
            plan.debtAsset != asset ||
            plan.debtToCover != amount
        ) {
            revert UnauthorizedCallback();
        }

        uint256 expectedDebtBalance = baselineDebt + amount;
        // Exact equality rejects fee-on-transfer/rebasing behaviour and unexpected balances.
        if (IERC20Kratos(asset).balanceOf(address(this)) != expectedDebtBalance) {
            revert UnexpectedFlashLoanBalance();
        }

        uint256 collateralBefore = IERC20Kratos(plan.collateralAsset).balanceOf(address(this));

        _forceApprove(asset, msg.sender, amount);
        IAaveV3PoolKratos(msg.sender).liquidationCall(
            plan.collateralAsset,
            plan.debtAsset,
            plan.borrower,
            amount,
            false
        );
        _forceApprove(asset, msg.sender, 0);

        uint256 debtAfterLiquidation = IERC20Kratos(asset).balanceOf(address(this));
        if (debtAfterLiquidation >= expectedDebtBalance) revert NoDebtRepaid();
        if (debtAfterLiquidation < baselineDebt) revert UnexpectedDebtSpend();

        uint256 collateralAfter = IERC20Kratos(plan.collateralAsset).balanceOf(address(this));
        if (collateralAfter <= collateralBefore) revert NoCollateralReceived();
        uint256 collateralReceived = collateralAfter - collateralBefore;

        uint256 debtBeforeSwap = IERC20Kratos(asset).balanceOf(address(this));
        _forceApprove(plan.collateralAsset, swapRouter, collateralReceived);
        uint256 reportedSwapOutput = IUniswapV3SwapRouterKratos(swapRouter).exactInputSingle(
            IUniswapV3SwapRouterKratos.ExactInputSingleParams({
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

        uint256 debtAfterSwap = IERC20Kratos(asset).balanceOf(address(this));
        if (debtAfterSwap < debtBeforeSwap) revert SwapAccountingMismatch(reportedSwapOutput, 0);
        uint256 swapOutput = debtAfterSwap - debtBeforeSwap;
        if (swapOutput != reportedSwapOutput) {
            revert SwapAccountingMismatch(reportedSwapOutput, swapOutput);
        }
        if (IERC20Kratos(plan.collateralAsset).balanceOf(address(this)) != collateralBefore) {
            revert CollateralNotFullySwapped();
        }

        if (swapOutput < plan.amountOutMinimum) {
            revert InsufficientSwapOutput(swapOutput, plan.amountOutMinimum);
        }

        uint256 requiredDebtBalance = baselineDebt + amount + premium + plan.minProfit;
        uint256 debtBalanceAfterSwap = IERC20Kratos(asset).balanceOf(address(this));
        if (debtBalanceAfterSwap < requiredDebtBalance) {
            uint256 availableProfit = debtBalanceAfterSwap > baselineDebt + amount + premium
                ? debtBalanceAfterSwap - baselineDebt - amount - premium
                : 0;
            revert InsufficientProfit(availableProfit, plan.minProfit);
        }

        _forceApprove(asset, msg.sender, amount + premium);

        _activePremium = premium;
        _activeCollateralReceived = collateralReceived;
        _activeSwapOutput = swapOutput;

        return true;
    }

    function _validatePlan(LiquidationPlan calldata plan) private view {
        if (
            plan.collateralAsset == address(0) ||
            plan.debtAsset == address(0) ||
            plan.borrower == address(0) ||
            plan.borrower == address(this) ||
            plan.collateralAsset == plan.debtAsset ||
            plan.debtToCover == 0 ||
            plan.amountOutMinimum == 0 ||
            plan.minProfit == 0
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
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Kratos.approve.selector, spender, 0));
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Kratos.approve.selector, spender, value));
    }

    function _safeTransfer(address token, address recipient, uint256 amount) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Kratos.transfer.selector, recipient, amount));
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
