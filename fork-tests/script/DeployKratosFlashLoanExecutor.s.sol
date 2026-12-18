// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Script.sol";
import "../src/KratosFlashLoanExecutor.sol";
import "../src/KratosAaveLiquidationModule.sol";

contract DeployKratosFlashLoanExecutor is Script {
    address internal constant POLYGON_UNISWAP_V3_ROUTER =
        0xE592427A0AEce92De3Edee1F18E0157C05861564;

    function run()
        external
        returns (
            KratosFlashLoanExecutor executor,
            KratosAaveLiquidationModule liquidationModule
        )
    {
        require(block.chainid == 137, "Polygon mainnet only");

        uint256 deployerKey = vm.envUint("KRATOS_DEPLOYER_PRIVATE_KEY");
        address owner = vm.envAddress("KRATOS_EXECUTOR_OWNER");
        address morpho = vm.envOr("MORPHO_BLUE_ADDRESS", address(0));
        address aavePool = vm.envOr("AAVE_V3_POOL_ADDRESS", address(0));
        address router = vm.envOr("UNISWAP_V3_SWAP_ROUTER_ADDRESS", POLYGON_UNISWAP_V3_ROUTER);

        vm.startBroadcast(deployerKey);
        executor = new KratosFlashLoanExecutor(owner, morpho, aavePool);

        if (aavePool != address(0)) {
            liquidationModule = new KratosAaveLiquidationModule(
                address(executor), aavePool, router, owner
            );

            // Auto-allowlist only when the deployer is also the configured owner.
            // For a Safe/multisig owner, add the module through an owner-approved transaction.
            if (vm.addr(deployerKey) == owner) {
                executor.setAllowedTarget(address(liquidationModule), true);
            }
        }
        vm.stopBroadcast();

        console2.log("KRATOS executor deployed:", address(executor));
        console2.log("KRATOS liquidation module:", address(liquidationModule));
        console2.log("Executor owner:", owner);
        console2.log("Morpho Blue:", morpho);
        console2.log("Aave V3 Pool:", aavePool);
        console2.log("Uniswap V3 Router:", router);
    }
}
