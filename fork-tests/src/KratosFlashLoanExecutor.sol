// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20Minimal {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
    function transfer(address recipient, uint256 amount) external returns (bool);
}

interface IMorphoFlashLoan {
    function flashLoan(address token, uint256 assets, bytes calldata data) external;
}

interface IMorphoFlashLoanCallback {
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external;
}

interface IAaveV3Pool {
    function flashLoanSimple(
        address receiver,
        address asset,
        uint256 amount,
        bytes calldata params,
        uint16 referralCode
    ) external;
}

interface IAaveFlashLoanSimpleReceiver {
    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external returns (bool);
}

/// @notice Polygon-only, owner-operated, allowlisted atomic flash-loan executor.
/// @dev Supports Morpho Blue and Aave V3. It does not discover borrowers or choose routes.
///      KRATOS must supply a pre-simulated call sequence. Profit is measured in token units
///      after flash-loan repayment and before the external transaction's gas cost.
contract KratosFlashLoanExecutor is IMorphoFlashLoanCallback, IAaveFlashLoanSimpleReceiver {
    uint256 public constant POLYGON_CHAIN_ID = 137;

    struct Call {
        address target;
        uint256 value;
        bytes data;
    }

    address public immutable owner;
    address public immutable morpho;
    address public immutable aavePool;

    mapping(address => bool) public allowedToken;
    mapping(address => bool) public allowedTarget;

    uint8 private activeProvider; // 0 idle, 1 Morpho, 2 Aave
    address private activeAsset;
    address private activeProfitToken;
    uint256 private startingAssetBalance;
    uint256 private startingProfitBalance;
    uint256 private minimumProfit;
    uint256 private expectedAmount;
    bytes32 private activeCallbackHash;

    uint256 private _guard = 1;
    bool public paused;

    event TargetPermission(address indexed target, bool allowed);
    event TokenPermission(address indexed token, bool allowed);
    event PauseChanged(bool paused);
    event FlashLoanStarted(uint8 indexed providerKind, address indexed asset, uint256 amount, bytes32 indexed callbackHash);
    event FlashLoanCompleted(
        address indexed provider,
        address indexed asset,
        uint256 amount,
        address indexed profitToken,
        uint256 profitBeforeGas,
        address recipient
    );
    event TokenRescued(address indexed token, address indexed recipient, uint256 amount);

    error NotOwner();
    error InvalidConfiguration();
    error UnsupportedChain(uint256 actualChainId);
    error InvalidProvider(address provider);
    error LoanAlreadyActive();
    error ReentrantCall();
    error PausedExecution();
    error UnauthorizedCallback();
    error InvalidInitiator();
    error DisallowedToken(address token);
    error DisallowedTarget(address target);
    error ExternalCallFailed(address target, bytes reason);
    error InsufficientProfit(uint256 actual, uint256 minimum);
    error InsufficientRepaymentBalance(uint256 available, uint256 required);
    error TokenOperationFailed(address token, bytes4 selector);

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    modifier nonReentrant() {
        if (_guard != 1) revert ReentrantCall();
        _guard = 2;
        _;
        _guard = 1;
    }

    modifier onlyWhenIdle() {
        if (activeProvider != 0 || _guard != 1) revert LoanAlreadyActive();
        _;
    }

    modifier noActiveLoan() {
        if (activeProvider != 0) revert LoanAlreadyActive();
        _;
    }

    modifier whenNotPaused() {
        if (paused) revert PausedExecution();
        _;
    }

    constructor(address owner_, address morpho_, address aavePool_) {
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        if (owner_ == address(0) || (morpho_ == address(0) && aavePool_ == address(0))) {
            revert InvalidConfiguration();
        }
        if (morpho_ != address(0) && morpho_.code.length == 0) revert InvalidProvider(morpho_);
        if (aavePool_ != address(0) && aavePool_.code.length == 0) revert InvalidProvider(aavePool_);

        owner = owner_;
        morpho = morpho_;
        aavePool = aavePool_;
    }

    function setAllowedTarget(address target, bool allowed) external onlyOwner onlyWhenIdle {
        if (target == address(0) || (allowed && target.code.length == 0)) revert InvalidConfiguration();
        allowedTarget[target] = allowed;
        emit TargetPermission(target, allowed);
    }

    function setAllowedToken(address token, bool allowed) external onlyOwner onlyWhenIdle {
        if (token == address(0) || (allowed && token.code.length == 0)) revert InvalidConfiguration();
        allowedToken[token] = allowed;
        emit TokenPermission(token, allowed);
    }

    function setPaused(bool value) external onlyOwner onlyWhenIdle {
        paused = value;
        emit PauseChanged(value);
    }

    function executeMorphoFlashLoan(
        address asset,
        uint256 amount,
        address profitToken,
        uint256 minProfit,
        Call[] calldata calls
    ) external nonReentrant onlyOwner whenNotPaused {
        if (morpho == address(0) || asset == address(0) || amount == 0 || profitToken == address(0)) {
            revert InvalidConfiguration();
        }
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        _validateTokens(asset, profitToken);

        bytes memory callbackData = abi.encode(calls);
        _prepare(asset, amount, profitToken, minProfit, calls, callbackData, 1);
        IMorphoFlashLoan(morpho).flashLoan(asset, amount, callbackData);
        _clear();
    }

    function executeAaveFlashLoanSimple(
        address asset,
        uint256 amount,
        address profitToken,
        uint256 minProfit,
        Call[] calldata calls
    ) external nonReentrant onlyOwner whenNotPaused {
        if (aavePool == address(0) || asset == address(0) || amount == 0 || profitToken == address(0)) {
            revert InvalidConfiguration();
        }
        if (block.chainid != POLYGON_CHAIN_ID) revert UnsupportedChain(block.chainid);
        _validateTokens(asset, profitToken);

        bytes memory callbackData = abi.encode(calls);
        _prepare(asset, amount, profitToken, minProfit, calls, callbackData, 2);
        IAaveV3Pool(aavePool).flashLoanSimple(address(this), asset, amount, callbackData, 0);
        _clear();
    }

    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external override {
        if (
            activeProvider != 1 ||
            msg.sender != morpho ||
            _guard != 2 ||
            assets != expectedAmount ||
            keccak256(data) != activeCallbackHash
        ) revert UnauthorizedCallback();

        Call[] memory calls = abi.decode(data, (Call[]));
        _executeCalls(calls);
        _settle(activeAsset, assets, activeProfitToken, minimumProfit, morpho);
    }

    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external override returns (bool) {
        if (
            activeProvider != 2 ||
            msg.sender != aavePool ||
            _guard != 2 ||
            asset != activeAsset ||
            amount != expectedAmount ||
            keccak256(params) != activeCallbackHash
        ) revert UnauthorizedCallback();
        if (initiator != address(this)) revert InvalidInitiator();

        Call[] memory calls = abi.decode(params, (Call[]));
        _executeCalls(calls);
        _settle(activeAsset, amount + premium, activeProfitToken, minimumProfit, aavePool);
        return true;
    }

    function rescueToken(address token, uint256 amount)
        external
        nonReentrant
        onlyOwner
        noActiveLoan
    {
        if (token == address(0) || token.code.length == 0 || amount == 0) revert InvalidConfiguration();
        _safeTransfer(token, owner, amount);
        emit TokenRescued(token, owner, amount);
    }

    function _validateTokens(address asset, address profitToken) private view {
        if (asset.code.length == 0 || profitToken.code.length == 0) revert InvalidConfiguration();
        if (!allowedToken[asset]) revert DisallowedToken(asset);
        if (!allowedToken[profitToken]) revert DisallowedToken(profitToken);
    }

    function _prepare(
        address asset,
        uint256 amount,
        address profitToken,
        uint256 minProfit,
        Call[] calldata calls,
        bytes memory callbackData,
        uint8 providerKind
    ) private {
        if (activeProvider != 0) revert LoanAlreadyActive();

        activeProvider = providerKind;
        activeAsset = asset;
        activeProfitToken = profitToken;
        expectedAmount = amount;
        minimumProfit = minProfit;
        startingAssetBalance = IERC20Minimal(asset).balanceOf(address(this));
        startingProfitBalance = IERC20Minimal(profitToken).balanceOf(address(this));
        activeCallbackHash = keccak256(callbackData);

        for (uint256 i; i < calls.length; ++i) {
            if (!allowedTarget[calls[i].target] || calls[i].target.code.length == 0) {
                revert DisallowedTarget(calls[i].target);
            }
        }

        emit FlashLoanStarted(providerKind, asset, amount, activeCallbackHash);
    }

    function _executeCalls(Call[] memory calls) private {
        for (uint256 i; i < calls.length; ++i) {
            address target = calls[i].target;
            if (!allowedTarget[target] || target.code.length == 0) revert DisallowedTarget(target);
            (bool ok, bytes memory reason) = target.call{value: calls[i].value}(calls[i].data);
            if (!ok) revert ExternalCallFailed(target, reason);
        }
    }

    function _settle(
        address asset,
        uint256 repayment,
        address profitToken,
        uint256 minProfit,
        address provider
    ) private {
        uint256 assetBalance = IERC20Minimal(asset).balanceOf(address(this));
        if (profitToken != asset) {
            uint256 requiredAsset = startingAssetBalance + repayment;
            if (assetBalance < requiredAsset) {
                revert InsufficientRepaymentBalance(assetBalance, requiredAsset);
            }
        }

        uint256 profitBalance = IERC20Minimal(profitToken).balanceOf(address(this));
        uint256 protectedBalance = startingProfitBalance + (profitToken == asset ? repayment : 0);
        uint256 profit = profitBalance > protectedBalance ? profitBalance - protectedBalance : 0;
        if (profit < minProfit) revert InsufficientProfit(profit, minProfit);

        _forceApprove(asset, provider, repayment);
        if (profit > 0) _safeTransfer(profitToken, owner, profit);

        emit FlashLoanCompleted(provider, asset, expectedAmount, profitToken, profit, owner);
    }

    function _clear() private {
        address asset = activeAsset;
        address provider = activeProvider == 1 ? morpho : aavePool;
        if (asset != address(0) && provider != address(0)) _forceApprove(asset, provider, 0);

        activeProvider = 0;
        activeAsset = address(0);
        activeProfitToken = address(0);
        startingAssetBalance = 0;
        startingProfitBalance = 0;
        minimumProfit = 0;
        expectedAmount = 0;
        activeCallbackHash = bytes32(0);
    }

    function _forceApprove(address token, address spender, uint256 value) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Minimal.approve.selector, spender, 0));
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Minimal.approve.selector, spender, value));
    }

    function _safeTransfer(address token, address recipient, uint256 amount) private {
        _callOptionalReturn(token, abi.encodeWithSelector(IERC20Minimal.transfer.selector, recipient, amount));
    }

    function _callOptionalReturn(address token, bytes memory data) private {
        (bool success, bytes memory returndata) = token.call(data);
        if (!success || (returndata.length != 0 && !abi.decode(returndata, (bool)))) {
            bytes4 selector;
            assembly {
                selector := mload(add(data, 32))
            }
            revert TokenOperationFailed(token, selector);
        }
    }

    receive() external payable {
        if (msg.sender != owner) revert NotOwner();
    }
}
