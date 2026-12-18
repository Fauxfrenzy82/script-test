// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Test} from "forge-std/Test.sol";
import {
    IPoolAddressesProviderKratos,
    IAaveV3PoolKratos
} from "../src/KratosAaveLiquidator.sol";

/// @notice Read-only integration check against the official Polygon Aave V3 deployment.
/// @dev Set POLYGON_RPC_URL to enable this test. No transaction is broadcast.
contract AavePolygonDeploymentForkTest is Test {
    address internal constant AAVE_V3_PROVIDER =
        0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb;
    address internal constant EXPECTED_AAVE_V3_POOL =
        0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address internal constant UNISWAP_V3_SWAP_ROUTER =
        0xE592427A0AEce92De3Edee1F18E0157C05861564;

    function testOfficialPolygonContractsResolveAndContainCode() public {
        string memory rpc = vm.envOr("POLYGON_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);

        vm.createSelectFork(rpc);
        assertEq(block.chainid, 137, "RPC must point to Polygon");

        address providerCode = AAVE_V3_PROVIDER;
        assertGt(providerCode.code.length, 0, "Aave provider has no code");

        address pool = IPoolAddressesProviderKratos(AAVE_V3_PROVIDER).getPool();
        assertEq(pool, EXPECTED_AAVE_V3_POOL, "provider returned unexpected Aave pool");
        assertGt(pool.code.length, 0, "Aave pool has no code");
        assertGt(UNISWAP_V3_SWAP_ROUTER.code.length, 0, "Uniswap router has no code");

        address[] memory reserves = IAaveV3PoolKratos(pool).getReservesList();
        assertGt(reserves.length, 0, "Aave Polygon market has no listed reserves");
    }
}
