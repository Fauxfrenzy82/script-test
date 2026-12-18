// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "forge-std/Script.sol";
import "../src/KratosMorphoArbitrage.sol";

contract DeployKratosMorphoArbitrage is Script {
    address constant MORPHO_POLYGON = 0x1bF0c2541F820E775182832f06c0B7Fc27A25f67;
    function run() external returns (KratosMorphoArbitrage deployed) {
        require(block.chainid==137,"Polygon only");
        uint256 key=vm.envUint("DEPLOYER_PRIVATE_KEY");
        address executorOwner=vm.envAddress("EXECUTOR_OWNER");
        address morpho=vm.envOr("MORPHO_POLYGON_ADDRESS",MORPHO_POLYGON);
        require(morpho==MORPHO_POLYGON && morpho.code.length>0,"Morpho address mismatch");
        vm.startBroadcast(key);
        deployed=new KratosMorphoArbitrage(morpho,executorOwner);
        vm.stopBroadcast();
    }
}
