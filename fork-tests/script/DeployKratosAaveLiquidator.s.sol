// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Script} from "forge-std/Script.sol";
import {KratosAaveLiquidator} from "../src/KratosAaveLiquidator.sol";

/// @notice Explicit Polygon deployment script. It does not run in CI and never stores keys in source.
contract DeployKratosAaveLiquidator is Script {
    address internal constant AAVE_V3_PROVIDER =
        0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb;
    address internal constant UNISWAP_V3_SWAP_ROUTER =
        0xE592427A0AEce92De3Edee1F18E0157C05861564;

    function run() external returns (KratosAaveLiquidator executor) {
        require(block.chainid == 137, "Polygon mainnet only");

        uint256 deployerKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address executorOwner = vm.envAddress("EXECUTOR_OWNER");
        require(executorOwner != address(0), "zero executor owner");

        vm.startBroadcast(deployerKey);
        executor = new KratosAaveLiquidator(
            AAVE_V3_PROVIDER,
            UNISWAP_V3_SWAP_ROUTER,
            executorOwner
        );
        vm.stopBroadcast();
    }
}
