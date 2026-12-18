// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Test} from "forge-std/Test.sol";
import {
    IERC20Kratos,
    IPoolAddressesProviderKratos,
    IAaveV3PoolKratos,
    IFlashLoanSimpleReceiverKratos,
    KratosAaveLiquidator
} from "../src/KratosAaveLiquidator.sol";

/// @notice Flash-loan probe used only on a local Polygon fork.
contract AaveFlashLoanProbe is IFlashLoanSimpleReceiverKratos {
    address public immutable pool;
    address public immutable provider;
    bool public callbackObserved;
    uint256 public expectedAmount;

    constructor(address pool_, address provider_) {
        pool = pool_;
        provider = provider_;
    }

    function ADDRESSES_PROVIDER() external view override returns (IPoolAddressesProviderKratos) {
        return IPoolAddressesProviderKratos(provider);
    }

    function POOL() external view override returns (IAaveV3PoolKratos) {
        return IAaveV3PoolKratos(pool);
    }

    function run(address asset, uint256 amount) external {
        expectedAmount = amount;
        IAaveV3PoolKratos(pool).flashLoanSimple(
            address(this), asset, amount, bytes("KRATOS_FORK_PROBE"), 0
        );
    }

    function executeOperation(
        address asset,
        uint256 amount,
        uint256 premium,
        address initiator,
        bytes calldata
    ) external override returns (bool) {
        require(msg.sender == pool, "wrong pool");
        require(initiator == address(this), "wrong initiator");
        require(amount == expectedAmount, "wrong amount");
        callbackObserved = true;
        require(IERC20Kratos(asset).approve(pool, amount + premium), "approve failed");
        return true;
    }
}

contract AavePolygonDeploymentForkTest is Test {
    address internal constant AAVE_V3_PROVIDER =
        0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb;
    address internal constant EXPECTED_AAVE_V3_POOL =
        0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address internal constant UNISWAP_V3_SWAP_ROUTER =
        0xE592427A0AEce92De3Edee1F18E0157C05861564;
    address internal constant USDC_NATIVE =
        0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359;

    function testOfficialPolygonContractsResolveAndContainCode() public {
        _selectPolygonFork();

        assertEq(block.chainid, 137, "RPC must point to Polygon");
        assertGt(AAVE_V3_PROVIDER.code.length, 0, "Aave provider has no code");

        address pool = IPoolAddressesProviderKratos(AAVE_V3_PROVIDER).getPool();
        assertEq(pool, EXPECTED_AAVE_V3_POOL, "provider returned unexpected Aave pool");
        assertGt(pool.code.length, 0, "Aave pool has no code");
        assertGt(UNISWAP_V3_SWAP_ROUTER.code.length, 0, "Uniswap router has no code");

        address[] memory reserves = IAaveV3PoolKratos(pool).getReservesList();
        assertGt(reserves.length, 0, "Aave Polygon market has no listed reserves");
        assertTrue(_contains(reserves, USDC_NATIVE), "native USDC is not an Aave reserve");

        KratosAaveLiquidator executor =
            new KratosAaveLiquidator(AAVE_V3_PROVIDER, UNISWAP_V3_SWAP_ROUTER, address(this));
        assertEq(executor.owner(), address(this), "executor owner was not set");
        assertEq(address(executor.ADDRESSES_PROVIDER()), AAVE_V3_PROVIDER, "provider getter mismatch");
        assertEq(address(executor.POOL()), EXPECTED_AAVE_V3_POOL, "pool getter mismatch");
    }

    function testRealAaveFlashLoanCallbackAndRepaymentOnFork() public {
        _selectPolygonFork();

        address pool = IPoolAddressesProviderKratos(AAVE_V3_PROVIDER).getPool();
        AaveFlashLoanProbe probe = new AaveFlashLoanProbe(pool, AAVE_V3_PROVIDER);
        uint256 amount = 1_000_000; // one USDC (six decimals)
        uint256 premiumBps = IAaveV3PoolKratos(pool).FLASHLOAN_PREMIUM_TOTAL();

        // Seed only the premium buffer on the fork. The borrowed principal is supplied
        // by Aave; the transaction and repayment are simulated locally, never broadcast.
        uint256 premiumBuffer = (amount * (premiumBps + 100)) / 10_000 + 1;
        deal(USDC_NATIVE, address(probe), premiumBuffer);

        probe.run(USDC_NATIVE, amount);
        assertTrue(probe.callbackObserved(), "Aave did not call executeOperation");
    }

    function _contains(address[] memory values, address target) internal pure returns (bool) {
        for (uint256 i; i < values.length; ++i) {
            if (values[i] == target) return true;
        }
        return false;
    }

    function _selectPolygonFork() internal {
        string memory rpc = vm.envOr("POLYGON_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);
        vm.createSelectFork(rpc);
    }
}
