// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/KratosMorphoLiquidator.sol";

contract MorphoPolygonDeploymentForkTest is Test {
    address constant MORPHO = 0x1bF0c2541F820E775182832f06c0B7Fc27A25f67;
    address constant UNISWAP_V3_ROUTER = 0xE592427A0AEce92De3Edee1F18E0157C05861564;
    bytes32 constant KNOWN_MARKET_ID =
        0xaf7ec4786814bf7aaea5f1d4f045db0837c495d00b29f1907d3e50bca179011a;

    function setUp() public {
        vm.createSelectFork(vm.envString("POLYGON_RPC_URL"));
    }

    function testOfficialMorphoBlueAndRouterHaveCode() public view {
        assertGt(MORPHO.code.length,0,"Morpho Blue has no bytecode");
        assertGt(UNISWAP_V3_ROUTER.code.length,0,"Uniswap V3 router has no bytecode");
    }

    function testKnownPolygonMorphoMarketResolves() public view {
        IMorphoBlueKratos blue = IMorphoBlueKratos(MORPHO);
        (
            address loanToken,address collateralToken,address oracle,address irm,uint256 lltv
        ) = blue.idToMarketParams(KNOWN_MARKET_ID);
        assertTrue(loanToken != address(0),"market loan token missing");
        assertTrue(collateralToken != address(0),"market collateral token missing");
        assertTrue(oracle != address(0),"market oracle missing");
        assertTrue(irm != address(0),"market IRM missing");
        assertGt(lltv,0,"market LLTV missing");
    }

    function testExecutorAcceptsOfficialPolygonAddresses() public {
        KratosMorphoLiquidator executor = new KratosMorphoLiquidator(
            MORPHO,UNISWAP_V3_ROUTER,address(this)
        );
        assertEq(address(executor.morpho()),MORPHO);
        assertEq(address(executor.swapRouter()),UNISWAP_V3_ROUTER);
        assertEq(executor.owner(),address(this));
    }
}
