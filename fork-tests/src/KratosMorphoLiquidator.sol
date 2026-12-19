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

    struct ExactInputParams {
        bytes path;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
    }
    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut);
}

contract KratosMorphoLiquidator {
    uint256 public constant POLYGON_CHAIN_ID = 137;
    uint256 public constant MAX_DEADLINE_WINDOW = 180;

    IMorphoBlueKratos public immutable morpho;
    IUniswapV3RouterMorphoKratos public immutable swapRouter;
    uint256 public constant MAX_GAS_PRICE_WEI = 300 gwei;

    address public owner;
    address public pendingOwner;
    bool public paused;

    mapping(address => bool) public allowedAsset;
    mapping(bytes32 => bool) public allowedMarket;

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
        // Packed Uniswap V3 path: token(20) + fee(3) + token(20) per hop.
        // Empty path retains backwards-compatible exactInputSingle execution.
        bytes swapPath;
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
    error ProfitTransferMismatch();
    error GasPriceTooHigh();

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
    event MarketPermissionChanged(bytes32 indexed marketId, bool allowed);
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
        paused = true;
        emit OwnershipTransferred(address(0), initialOwner);
        emit PauseChanged(true);
    }

    function setAssetAllowed(address asset, bool allowed) external onlyOwner {
        if (asset == address(0) || (allowed && asset.code.length == 0)) revert InvalidAddress();
        allowedAsset[asset] = allowed;
        emit AssetPermissionChanged(asset, allowed);
    }

    function setMarketAllowed(bytes32 marketId, bool allowed) external onlyOwner {
        if (allowed) {
            (address loanToken,address collateralToken,address oracle,address irm,uint256 lltv) =
                morpho.idToMarketParams(marketId);
            if (
                loanToken == address(0) || collateralToken == address(0) ||
                oracle == address(0) || irm == address(0) || lltv == 0 ||
                loanToken == collateralToken || loanToken.code.length == 0 ||
                collateralToken.code.length == 0 || oracle.code.length == 0 ||
                irm.code.length == 0 || marketId != keccak256(abi.encode(
                    IMorphoBlueKratos.MarketParams(loanToken,collateralToken,oracle,irm,lltv)
                ))
            ) revert InvalidMarket();
        }
        allowedMarket[marketId] = allowed;
        emit MarketPermissionChanged(marketId, allowed);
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
        if (tx.gasprice > MAX_GAS_PRICE_WEI) revert GasPriceTooHigh();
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

        // Reject fee-on-transfer or otherwise non-standard debt tokens: the owner must
        // receive the exact measured surplus and the executor must retain only its baseline.
        uint256 ownerBalanceBefore = IERC20MorphoKratos(debt).balanceOf(owner);
        _safeTransfer(debt, owner, profit);
        uint256 ownerBalanceAfter = IERC20MorphoKratos(debt).balanceOf(owner);
        if (
            ownerBalanceAfter < ownerBalanceBefore ||
            ownerBalanceAfter - ownerBalanceBefore != profit ||
            IERC20MorphoKratos(debt).balanceOf(address(this)) != baselineDebt
        ) revert ProfitTransferMismatch();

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
        uint256 reportedOutput;
        if (plan.swapPath.length == 0) {
            reportedOutput = swapRouter.exactInputSingle(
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
        } else {
            reportedOutput = swapRouter.exactInput(
                IUniswapV3RouterMorphoKratos.ExactInputParams({
                    path: plan.swapPath,
                    recipient: address(this),
                    deadline: plan.deadline,
                    amountIn: collateralReceived,
                    amountOutMinimum: plan.amountOutMinimum
                })
            );
        }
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
        if (
            plan.market.loanToken.code.length == 0 || plan.market.collateralToken.code.length == 0 ||
            !allowedAsset[plan.market.loanToken]
        ) revert AssetNotAllowed(plan.market.loanToken);
        if (!allowedAsset[plan.market.collateralToken]) revert AssetNotAllowed(plan.market.collateralToken);
        if (plan.swapPath.length == 0) {
            if (
                plan.uniswapFee != 100 && plan.uniswapFee != 500 &&
                plan.uniswapFee != 3000 && plan.uniswapFee != 10000
            ) revert InvalidPlan();
        } else {
            _validateSwapPath(plan.swapPath, plan.market.collateralToken, plan.market.loanToken);
        }
        if (plan.deadline < block.timestamp || plan.deadline > block.timestamp + MAX_DEADLINE_WINDOW) {
            revert InvalidPlan();
        }

        bytes32 id = keccak256(abi.encode(plan.market));
        if (!allowedMarket[id]) revert InvalidMarket();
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

    function _validateSwapPath(bytes memory path, address expectedInput, address expectedOutput) private view {
        uint256 length = path.length;
        if (length < 43 || (length - 20) % 23 != 0) revert InvalidPlan();
        uint256 hops = (length - 20) / 23;
        if (hops == 0 || hops > 3) revert InvalidPlan();
        if (_pathAddress(path, 0) != expectedInput || _pathAddress(path, hops * 23) != expectedOutput) {
            revert InvalidPlan();
        }
        for (uint256 i; i <= hops; ++i) {
            address token = _pathAddress(path, i * 23);
            if (token == address(0) || token.code.length == 0 || !allowedAsset[token]) {
                revert AssetNotAllowed(token);
            }
            for (uint256 j; j < i; ++j) {
                if (token == _pathAddress(path, j * 23)) revert InvalidPlan();
            }
            if (i < hops) {
                uint256 feeOffset = 20 + i * 23;
                uint24 fee = (uint24(uint8(path[feeOffset])) << 16) |
                    (uint24(uint8(path[feeOffset + 1])) << 8) |
                    uint24(uint8(path[feeOffset + 2]));
                if (fee != 100 && fee != 500 && fee != 3000 && fee != 10000) revert InvalidPlan();
            }
        }
    }

    function _pathAddress(bytes memory path, uint256 offset) private pure returns (address token) {
        assembly {
            token := shr(96, mload(add(add(path, 32), offset)))
        }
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
