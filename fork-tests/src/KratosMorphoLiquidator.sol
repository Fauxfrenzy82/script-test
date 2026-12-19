// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Polygon-only Morpho Blue liquidation executor.
/// @dev The worker must discover and simulate a complete plan before calling this contract.
///      Morpho's own liquidation function remains the final on-chain eligibility check.
interface IERC20MorphoKratos {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

interface IMorphoBlueKratos {
    struct MarketParams {
        address loanToken;
        address collateralToken;
        address oracle;
        address irm;
        uint256 lltv;
    }

    function flashLoan(address token, uint256 assets, bytes calldata data) external;
    function liquidate(
        MarketParams calldata marketParams,
        address borrower,
        uint256 seizedAssets,
        uint256 repaidShares,
        bytes calldata data
    ) external returns (uint256 assetsSeized, uint256 assetsRepaid);

    function idToMarketParams(bytes32 id) external view returns (
        address loanToken, address collateralToken, address oracle, address irm, uint256 lltv
    );

    function market(bytes32 id) external view returns (
        uint128 totalSupplyAssets,
        uint128 totalSupplyShares,
        uint128 totalBorrowAssets,
        uint128 totalBorrowShares,
        uint128 lastUpdate,
        uint128 fee
    );
}

interface IUniswapV3RouterMorphoKratos {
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

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}

contract KratosMorphoLiquidator {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 180;

    IMorphoBlueKratos public immutable morpho;
    IUniswapV3RouterMorphoKratos public immutable swapRouter;
    address public owner;
    address public pendingOwner;
    bool public paused;

    mapping(address => bool) public allowedAsset;

    // 1 = idle, 2 = a Morpho flash-loan callback is expected.
    uint256 private _guard = 1;
    uint256 private _executionNonce;
    bytes32 private _activeCallbackHash;
    address private _activeDebtAsset;
    uint256 private _activeFlashLoanAmount;
    uint256 private _activeBaselineDebt;
    uint256 private _activeBaselineCollateral;

    struct LiquidationPlan {
        IMorphoBlueKratos.MarketParams market;
        address borrower;
        // Morpho Blue liquidates by repaid debt shares OR seized collateral assets.
        // This executor uses repaidShares so the off-chain worker can size exact debt.
        uint256 repaidShares;
        uint256 flashLoanAmount;
        uint256 amountOutMinimum;
        uint256 minProfit;
        uint24 uniswapFee;
        uint256 deadline;
    }

    error Unauthorized();
    error UnsupportedChain(uint256 actualChainId);
    error Paused();
    error Busy();
    error InvalidPlan();
    error AssetNotAllowed(address asset);
    error InvalidMarket();
    error UnauthorizedCallback();
    error UnexpectedFlashLoanBalance();
    error NoLiquidation();
    error NoCollateralReceived();
    error SwapAccountingMismatch(uint256 reported, uint256 measured);
    error CollateralNotFullySwapped();
    error InsufficientSwapOutput(uint256 actual, uint256 minimum);
    error InsufficientProfit(uint256 actual, uint256 minimum);
    error TokenCallFailed(address token, bytes4 selector);
    error InvalidAddress();

    event LiquidationExecuted(
        bytes32 indexed marketId,
        address indexed borrower,
        address indexed loanToken,
        address collateralToken,
        uint256 flashLoanAmount,
        uint256 assetsRepaid,
        uint256 collateralSeized,
        uint256 swapOutput,
        uint256 grossProfit
    );
    event AssetPermissionChanged(address indexed asset, bool allowed);
    event PauseChanged(bool paused);
    event OwnershipTransferStarted(address indexed currentOwner, address indexed pendingOwner);
    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);
    event TokenRecovered(address indexed token, address indexed recipient, uint256 amount);

    modifier onlyOwner() {
        if (msg.sender != owner) revert Unauthorized();
        _;
    }

    constructor(address morphoAddress, address routerAddress, address initialOwner) {
        if (
            morphoAddress == address(0) || routerAddress == address(0) ||
            initialOwner == address(0) || morphoAddress.code.length == 0 ||
            routerAddress.code.length == 0
        ) revert InvalidAddress();
        morpho = IMorphoBlueKratos(morphoAddress);
        swapRouter = IUniswapV3RouterMorphoKratos(routerAddress);
        owner = initialOwner;
        emit OwnershipTransferred(address(0), initialOwner);
    }

    function setAssetAllowed(address asset, bool allowed) external onlyOwner {
        if (asset == address(0)) revert InvalidAddress();
        allowedAsset[asset] = allowed;
        emit AssetPermissionChanged(asset, allowed);
    }

    function setAssetsAllowed(address[] calldata assets, bool allowed) external onlyOwner {
        if (assets.length == 0 || assets.length > 20) revert InvalidPlan();
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            if (asset == address(0) || asset.code.length == 0) revert InvalidAddress();
            allowedAsset[asset] = allowed;
            emit AssetPermissionChanged(asset, allowed);
        }
    }

    function setPaused(bool value) external onlyOwner {
        paused = value;
        emit PauseChanged(value);
    }

    function transferOwnership(address nextOwner) external onlyOwner {
        if (nextOwner == address(0)) revert InvalidAddress();
        pendingOwner = nextOwner;
        emit OwnershipTransferStarted(owner, nextOwner);
    }

    function acceptOwnership() external {
        if (msg.sender != pendingOwner) revert Unauthorized();
        address previous = owner;
        owner = msg.sender;
        pendingOwner = address(0);
        emit OwnershipTransferred(previous, msg.sender);
    }

    function executeLiquidation(LiquidationPlan calldata plan) external onlyOwner {
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        if (paused) revert Paused();
        if (_guard != 1) revert Busy();
        _validatePlan(plan);

        address debt = plan.market.loanToken;
        address collateral = plan.market.collateralToken;
        uint256 baselineDebt = IERC20MorphoKratos(debt).balanceOf(address(this));
        uint256 baselineCollateral = IERC20MorphoKratos(collateral).balanceOf(address(this));
        bytes memory callbackData = abi.encode(plan, _executionNonce, baselineDebt, baselineCollateral);

        _activeCallbackHash = keccak256(callbackData);
        _activeDebtAsset = debt;
        _activeFlashLoanAmount = plan.flashLoanAmount;
        _activeBaselineDebt = baselineDebt;
        _activeBaselineCollateral = baselineCollateral;
        _guard = 2;

        morpho.flashLoan(debt, plan.flashLoanAmount, callbackData);

        _forceApprove(debt, address(morpho), 0);
        uint256 finalDebt = IERC20MorphoKratos(debt).balanceOf(address(this));
        if (finalDebt < baselineDebt) revert InsufficientProfit(0, plan.minProfit);
        uint256 profit = finalDebt - baselineDebt;
        if (profit < plan.minProfit) revert InsufficientProfit(profit, plan.minProfit);

        _guard = 1;
        _activeCallbackHash = bytes32(0);
        _activeDebtAsset = address(0);
        _activeFlashLoanAmount = 0;
        _activeBaselineDebt = 0;
        _activeBaselineCollateral = 0;
        _executionNonce++;

        // Pay the realised loan-token surplus to the configured owner. The operator
        // pays Polygon gas separately; this event amount is gross of transaction gas.
        _safeTransfer(debt, owner, profit);

        bytes32 marketId = keccak256(abi.encode(plan.market));
        emit LiquidationExecuted(
            marketId, plan.borrower, debt, collateral, plan.flashLoanAmount,
            _lastAssetsRepaid, _lastCollateralSeized, _lastSwapOutput, profit
        );
        _lastAssetsRepaid = 0;
        _lastCollateralSeized = 0;
        _lastSwapOutput = 0;
    }

    uint256 private _lastAssetsRepaid;
    uint256 private _lastCollateralSeized;
    uint256 private _lastSwapOutput;

    /// @notice Morpho Blue's native flash-loan callback. It is not ERC-3156.
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external {
        if (
            msg.sender != address(morpho) || _guard != 2 ||
            keccak256(data) != _activeCallbackHash ||
            assets != _activeFlashLoanAmount ||
            _activeDebtAsset == address(0)
        ) revert UnauthorizedCallback();

        (LiquidationPlan memory plan, uint256 nonce, uint256 baselineDebt, uint256 baselineCollateral) =
            abi.decode(data, (LiquidationPlan, uint256, uint256, uint256));

        if (
            nonce != _executionNonce ||
            baselineDebt != _activeBaselineDebt ||
            baselineCollateral != _activeBaselineCollateral ||
            plan.market.loanToken != _activeDebtAsset ||
            plan.flashLoanAmount != assets
        ) revert UnauthorizedCallback();

        address debt = plan.market.loanToken;
        address collateral = plan.market.collateralToken;
        if (IERC20MorphoKratos(debt).balanceOf(address(this)) != baselineDebt + assets) {
            revert UnexpectedFlashLoanBalance();
        }

        _forceApprove(debt, address(morpho), assets);
        (uint256 collateralSeized, uint256 assetsRepaid) =
            morpho.liquidate(plan.market, plan.borrower, 0, plan.repaidShares, "");
        _forceApprove(debt, address(morpho), 0);

        if (assetsRepaid == 0 || assetsRepaid > assets) revert NoLiquidation();
        uint256 collateralAfterLiquidation = IERC20MorphoKratos(collateral).balanceOf(address(this));
        if (collateralAfterLiquidation <= baselineCollateral || collateralSeized == 0) {
            revert NoCollateralReceived();
        }
        uint256 collateralReceived = collateralAfterLiquidation - baselineCollateral;

        uint256 debtBeforeSwap = IERC20MorphoKratos(debt).balanceOf(address(this));
        _forceApprove(collateral, address(swapRouter), collateralReceived);
        uint256 reportedOutput = swapRouter.exactInputSingle(
            IUniswapV3RouterMorphoKratos.ExactInputSingleParams({
                tokenIn: collateral,
                tokenOut: debt,
                fee: plan.uniswapFee,
                recipient: address(this),
                deadline: plan.deadline,
                amountIn: collateralReceived,
                amountOutMinimum: plan.amountOutMinimum,
                sqrtPriceLimitX96: 0
            })
        );
        _forceApprove(collateral, address(swapRouter), 0);

        uint256 debtAfterSwap = IERC20MorphoKratos(debt).balanceOf(address(this));
        if (debtAfterSwap < debtBeforeSwap) revert SwapAccountingMismatch(reportedOutput, 0);
        uint256 measuredOutput = debtAfterSwap - debtBeforeSwap;
        if (measuredOutput != reportedOutput) revert SwapAccountingMismatch(reportedOutput, measuredOutput);
        if (IERC20MorphoKratos(collateral).balanceOf(address(this)) != baselineCollateral) {
            revert CollateralNotFullySwapped();
        }
        if (measuredOutput < plan.amountOutMinimum) {
            revert InsufficientSwapOutput(measuredOutput, plan.amountOutMinimum);
        }

        uint256 requiredBalance = baselineDebt + assets + plan.minProfit;
        uint256 currentDebt = IERC20MorphoKratos(debt).balanceOf(address(this));
        if (currentDebt < requiredBalance) {
            uint256 availableProfit = currentDebt > baselineDebt + assets
                ? currentDebt - baselineDebt - assets
                : 0;
            revert InsufficientProfit(availableProfit, plan.minProfit);
        }

        // Morpho pulls the flash-loan principal after this callback returns.
        _forceApprove(debt, address(morpho), assets);
        _lastAssetsRepaid = assetsRepaid;
        _lastCollateralSeized = collateralSeized;
        _lastSwapOutput = measuredOutput;
    }

    function recoverToken(address token, address recipient, uint256 amount) external onlyOwner {
        if (_guard != 1 || recipient == address(0) || token == address(0)) revert Busy();
        _safeTransfer(token, recipient, amount);
        emit TokenRecovered(token, recipient, amount);
    }

    function _validatePlan(LiquidationPlan calldata plan) private view {
        if (
            plan.borrower == address(0) || plan.borrower == address(this) ||
            plan.market.loanToken == address(0) || plan.market.collateralToken == address(0) ||
            plan.market.loanToken == plan.market.collateralToken ||
            plan.market.oracle == address(0) || plan.market.irm == address(0) ||
            plan.market.lltv == 0 || plan.repaidShares == 0 ||
            plan.flashLoanAmount == 0 || plan.amountOutMinimum == 0 || plan.minProfit == 0
        ) revert InvalidPlan();
        if (!allowedAsset[plan.market.loanToken]) revert AssetNotAllowed(plan.market.loanToken);
        if (!allowedAsset[plan.market.collateralToken]) revert AssetNotAllowed(plan.market.collateralToken);
        if (
            plan.uniswapFee != 100 && plan.uniswapFee != 500 &&
            plan.uniswapFee != 3000 && plan.uniswapFee != 10000
        ) revert InvalidPlan();
        if (plan.deadline < block.timestamp || plan.deadline > block.timestamp + MAX_DEADLINE_WINDOW) {
            revert InvalidPlan();
        }

        bytes32 id = keccak256(abi.encode(plan.market));
        (
            address loanToken, address collateralToken, address oracle, address irm, uint256 lltv
        ) = morpho.idToMarketParams(id);
        if (
            loanToken != plan.market.loanToken || collateralToken != plan.market.collateralToken ||
            oracle != plan.market.oracle || irm != plan.market.irm || lltv != plan.market.lltv
        ) revert InvalidMarket();
        (,, uint128 totalBorrowAssets, uint128 totalBorrowShares,,) = morpho.market(id);
        if (totalBorrowAssets == 0 || totalBorrowShares == 0) revert InvalidMarket();
    }

    function _forceApprove(address token, address spender, uint256 amount) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20MorphoKratos.approve.selector, spender, 0));
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20MorphoKratos.approve.selector, spender, amount));
    }

    function _safeTransfer(address token, address recipient, uint256 amount) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20MorphoKratos.transfer.selector, recipient, amount));
    }

    function _callOptionalReturn(address token, bytes memory data) private {
        (bool success, bytes memory result) = token.call(data);
        if (!success || (result.length != 0 && !abi.decode(result, (bool)))) {
            bytes4 selector;
            assembly { selector := mload(add(data, 32)) }
            revert TokenCallFailed(token, selector);
        }
    }
}
