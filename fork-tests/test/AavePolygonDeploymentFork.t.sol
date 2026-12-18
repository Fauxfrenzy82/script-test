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

/// @notice Read-only deployment and simulated flash-loan integration checks for Polygon Aave V3.
/// @dev Set POLYGON_RPC_URL to enable this test. All calls execute on a local fork; nothing is broadcast.
contract AaveFlashLoanProbe is IFlashLoanSimpleReceiverKratos {
    address public immutable pool;
    address public immutable provider;
    bool public callbackObserved;

    constructor(address pool_, address provider_) {
        pool = pool_;
        provider = provider_;
    }

    function run(address asset) external {
        IAaveV3PoolKratos(pool).flashLoanSimple(address(this), asset, 1, bytes("KRATOS_FORK_PROBE"), 0);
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
        require(amount == 1, "wrong amount");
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

        KratosAaveLiquidator executor =
            new KratosAaveLiquidator(AAVE_V3_PROVIDER, UNISWAP_V3_SWAP_ROUTER, address(this));
        assertEq(executor.owner(), address(this), "executor owner was not set");
    }

    function testRealAaveFlashLoanCallbackAndRepaymentOnFork() public {
        _selectPolygonFork();

        address pool = IPoolAddressesProviderKratos(AAVE_V3_PROVIDER).getPool();
        address[] memory reserves = IAaveV3PoolKratos(pool).getReservesList();
        AaveFlashLoanProbe probe = new AaveFlashLoanProbe(pool, AAVE_V3_PROVIDER);

        bool completed;
        for (uint256 i; i < reserves.length; ++i) {
            if (IERC20Kratos(reserves[i]).balanceOf(pool) == 0) continue;
            // Aave's percentage math can round a tiny flash-loan premium up to one raw unit.
            // Seed one unit on the fork so the probe can repay principal plus that premium.
            deal(reserves[i], address(probe), 1);
            try probe.run(reserves[i]) {
                if (probe.callbackObserved()) {
                    completed = true;
                    break;
                }
            } catch {}
        }

        assertTrue(completed, "no listed reserve completed a one-wei flash-loan round trip");
    }

    function _selectPolygonFork() internal {
        string memory rpc = vm.envOr("POLYGON_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);
        vm.createSelectFork(rpc);
    }
}
