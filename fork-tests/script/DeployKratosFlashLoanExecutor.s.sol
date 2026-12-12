// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Script.sol";
import "../src/KratosFlashLoanExecutor.sol";

contract DeployKratosFlashLoanExecutor is Script {
    function run() external returns (KratosFlashLoanExecutor executor) {
        uint256 deployerKey = vm.envUint("KRATOS_DEPLOYER_PRIVATE_KEY");
        address owner = vm.envAddress("KRATOS_EXECUTOR_OWNER");
        address morpho = vm.envOr("MORPHO_BLUE_ADDRESS", address(0));
        address aavePool = vm.envOr("AAVE_V3_POOL_ADDRESS", address(0));

        vm.startBroadcast(deployerKey);
        executor = new KratosFlashLoanExecutor(owner, morpho, aavePool);
        vm.stopBroadcast();

        console2.log("KRATOS executor deployed:", address(executor));
        console2.log("Executor owner:", owner);
        console2.log("Morpho Blue:", morpho);
        console2.log("Aave V3 Pool:", aavePool);
    }
}
