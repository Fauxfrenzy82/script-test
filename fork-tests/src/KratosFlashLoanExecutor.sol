// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20Minimal {
    function balanceOf(address) external view returns (uint256);
    function approve(address, uint256) external returns (bool);
    function transfer(address, uint256) external returns (bool);
}

interface IMorphoFlashLoan {
    function flashLoan(address token, uint256 assets, bytes calldata data) external;
}

interface IMorphoFlashLoanCallback {
    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external;
}

interface IAaveV3Pool {
    function flashLoanSimple(address receiver, address asset, uint256 amount, bytes calldata params, uint16 referralCode) external;
}

interface IAaveFlashLoanSimpleReceiver {
    function executeOperation(address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params) external returns (bool);
}

/// @notice Owner-operated, allowlisted atomic flash-loan executor.
/// @dev Does not discover opportunities or choose routes. KRATOS must simulate a route first.
///      Only owner-started loans and explicitly allowlisted targets/tokens are executable.
contract KratosFlashLoanExecutor is IMorphoFlashLoanCallback, IAaveFlashLoanSimpleReceiver {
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
    uint256 private startingProfitBalance;
    uint256 private minimumProfit;
    uint256 private expectedAmount;
    Call[] private activeCalls;

    event TargetPermission(address indexed target, bool allowed);
    event TokenPermission(address indexed token, bool allowed);
    event FlashLoanCompleted(address indexed provider, address indexed asset, uint256 amount,
        address indexed profitToken, uint256 profit, address recipient);

    error NotOwner();
    error InvalidConfiguration();
    error LoanAlreadyActive();
    error UnauthorizedCallback();
    error InvalidInitiator();
    error DisallowedToken(address token);
    error DisallowedTarget(address target);
    error ExternalCallFailed(address target, bytes reason);
    error InsufficientProfit(uint256 actual, uint256 minimum);
    error TokenOperationFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    constructor(address owner_, address morpho_, address aavePool_) {
        if (owner_ == address(0)) revert InvalidConfiguration();
        owner = owner_;
        morpho = morpho_;
        aavePool = aavePool_;
    }

    function setAllowedTarget(address target, bool allowed) external onlyOwner {
        if (target == address(0)) revert InvalidConfiguration();
        allowedTarget[target] = allowed;
        emit TargetPermission(target, allowed);
    }

    function setAllowedToken(address token, bool allowed) external onlyOwner {
        if (token == address(0)) revert InvalidConfiguration();
        allowedToken[token] = allowed;
        emit TokenPermission(token, allowed);
    }

    function executeMorphoFlashLoan(
        address asset, uint256 amount, address profitToken, uint256 minProfit, Call[] calldata calls
    ) external onlyOwner {
        if (morpho == address(0) || asset == address(0) || amount == 0 || profitToken == address(0)) revert InvalidConfiguration();
        if (activeProvider != 0) revert LoanAlreadyActive();
        if (!allowedToken[asset] || !allowedToken[profitToken]) revert DisallowedToken(!allowedToken[asset] ? asset : profitToken);
        _prepare(asset, amount, profitToken, minProfit, calls, 1);
        IMorphoFlashLoan(morpho).flashLoan(asset, amount, abi.encode(calls));
        _clear();
    }

    function executeAaveFlashLoanSimple(
        address asset, uint256 amount, address profitToken, uint256 minProfit, Call[] calldata calls
    ) external onlyOwner {
        if (aavePool == address(0) || asset == address(0) || amount == 0 || profitToken == address(0)) revert InvalidConfiguration();
        if (activeProvider != 0) revert LoanAlreadyActive();
        if (!allowedToken[asset] || !allowedToken[profitToken]) revert DisallowedToken(!allowedToken[asset] ? asset : profitToken);
        _prepare(asset, amount, profitToken, minProfit, calls, 2);
        IAaveV3Pool(aavePool).flashLoanSimple(address(this), asset, amount, abi.encode(calls), 0);
        _clear();
    }

    function onMorphoFlashLoan(uint256 assets, bytes calldata data) external override {
        if (activeProvider != 1 || msg.sender != morpho) revert UnauthorizedCallback();
        if (assets != expectedAmount) revert InvalidConfiguration();
        Call[] memory calls = abi.decode(data, (Call[]));
        _executeCalls(calls);
        _settle(activeAsset, assets, activeProfitToken, startingProfitBalance, minimumProfit);
    }

    function executeOperation(
        address asset, uint256 amount, uint256 premium, address initiator, bytes calldata params
    ) external override returns (bool) {
        if (activeProvider != 2 || msg.sender != aavePool) revert UnauthorizedCallback();
        if (initiator != address(this)) revert InvalidInitiator();
        if (asset != activeAsset || amount != expectedAmount) revert InvalidConfiguration();
        Call[] memory calls = abi.decode(params, (Call[]));
        _executeCalls(calls);
        _settle(activeAsset, amount + premium, activeProfitToken, startingProfitBalance, minimumProfit);
        return true;
    }

    function _prepare(
        address asset, uint256 amount, address profitToken, uint256 minProfit, Call[] calldata calls, uint8 provider
    ) private {
        activeProvider = provider;
        activeAsset = asset;
        activeProfitToken = profitToken;
        expectedAmount = amount;
        minimumProfit = minProfit;
        startingProfitBalance = IERC20Minimal(profitToken).balanceOf(address(this));
        delete activeCalls;
        for (uint256 i; i < calls.length; ++i) {
            if (!allowedTarget[calls[i].target]) revert DisallowedTarget(calls[i].target);
            activeCalls.push(calls[i]);
        }
    }

    function _executeCalls(Call[] memory calls) private {
        for (uint256 i; i < calls.length; ++i) {
            if (!allowedTarget[calls[i].target]) revert DisallowedTarget(calls[i].target);
            (bool ok, bytes memory reason) = calls[i].target.call{value: calls[i].value}(calls[i].data);
            if (!ok) revert ExternalCallFailed(calls[i].target, reason);
        }
    }

    function _settle(
        address asset, uint256 repayment, address profitToken, uint256 baseline, uint256 minProfit
    ) private {
        uint256 profitBalance = IERC20Minimal(profitToken).balanceOf(address(this));
        uint256 protectedBalance = baseline + (profitToken == asset ? repayment : 0);
        uint256 profit = profitBalance > protectedBalance ? profitBalance - protectedBalance : 0;
        if (profit < minProfit) revert InsufficientProfit(profit, minProfit);
        if (!IERC20Minimal(asset).approve(activeProvider == 1 ? morpho : aavePool, repayment)) revert TokenOperationFailed();
        if (profit > 0 && !IERC20Minimal(profitToken).transfer(owner, profit)) revert TokenOperationFailed();
        emit FlashLoanCompleted(activeProvider == 1 ? morpho : aavePool, asset,
            expectedAmount, profitToken, profit, owner);
    }

    function _clear() private {
        activeProvider = 0;
        activeAsset = address(0);
        activeProfitToken = address(0);
        startingProfitBalance = 0;
        minimumProfit = 0;
        expectedAmount = 0;
        delete activeCalls;
    }

    function rescueToken(address token, uint256 amount) external onlyOwner {
        if (activeProvider != 0) revert LoanAlreadyActive();
        if (!IERC20Minimal(token).transfer(owner, amount)) revert TokenOperationFailed();
    }

    receive() external payable {
        if (msg.sender != owner) revert NotOwner();
    }
}
