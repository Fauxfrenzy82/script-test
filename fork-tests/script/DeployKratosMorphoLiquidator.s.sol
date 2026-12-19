// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Script.sol";
import "../src/KratosMorphoLiquidator.sol";

contract DeployKratosMorphoLiquidator is Script {
    address constant MORPHO_POLYGON = 0x1bF0c2541F820E775182832f06c0B7Fc27A25f67;
    address constant UNISWAP_V3_ROUTER_POLYGON = 0xE592427A0AEce92De3Edee1F18E0157C05861564;

    function run() external returns (KratosMorphoLiquidator deployed) {
        require(block.chainid == 137, "Polygon only");
        uint256 deployerKey = uint256(vm.envBytes32("DEPLOYER_PRIVATE_KEY"));
        address executorOwner = vm.envAddress("EXECUTOR_OWNER");
        address morphoAddress = vm.envOr("MORPHO_POLYGON_ADDRESS", MORPHO_POLYGON);
        address routerAddress = vm.envOr("UNISWAP_V3_ROUTER_POLYGON", UNISWAP_V3_ROUTER_POLYGON);
        require(morphoAddress == MORPHO_POLYGON, "Morpho address mismatch");
        require(routerAddress.code.length > 0, "Router has no code");

        vm.startBroadcast(deployerKey);
        deployed = new KratosMorphoLiquidator(morphoAddress,routerAddress,executorOwner);
        vm.stopBroadcast();
    }
}
