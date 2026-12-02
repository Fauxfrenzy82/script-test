// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Test, console2} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import "./Interfaces.sol";

/// Fork test for Liquity v2 TroveManager.batchLiquidateTroves (the only public liquidation entrypoint in v2;
/// there is no liquidate(address) any more, troves are NFT ids).
///
/// Env:
///   MAINNET_RPC_URL     required, archive-capable mainnet RPC
///   FORK_BLOCK          optional, pin a block (reproducible logs)
///   LIQ_BRANCH          optional, 0=ETH 1=wstETH 2=rETH, default all
///   MAX_SCAN            optional, max troves to scan per branch (default 300)
///   START_DROP_BPS      optional, first simulated price drop in bps (default 0 = real price)
///   DROP_STEP_BPS       optional (default 500)
///   MAX_DROP_BPS        optional (default 5000)
///   MCR_<0|1|2>         optional override of MCR (1e18 scale) if AddressesRegistry.MCR() read fails
///
/// The price is simulated by mocking PriceFeed.fetchPrice() (what TroveManager calls), so nothing touches
/// real mainnet state; the fork is a throwaway local copy.
contract LiquityV2LiquidateForkTest is Test {
    address constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;
    string constant LOGFILE = "logs/liquity-v2.log";

    // topic0 of: event Liquidation(uint256 _debtOffsetBySP, uint256 _debtRedistributed, uint256 _boldGasCompensation,
    //   uint256 _collGasCompensation, uint256 _collSentToSP, uint256 _collRedistributed, uint256 _collSurplus,
    //   uint256 _L_ETH, uint256 _L_boldDebt, uint256 _price)
    bytes32 constant LIQ_TOPIC =
        keccak256("Liquidation(uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256)");

    struct LiqEv {
        uint256 debtOffsetBySP;
        uint256 debtRedistributed;
        uint256 ethGasComp;
        uint256 collGasComp;
        uint256 collSentToSP;
        uint256 collRedistributed;
        uint256 collSurplus;
        uint256 L_coll;
        uint256 L_boldDebt;
        uint256 price;
    }

    struct Branch {
        string name;
        address addressesRegistry;
        address troveManager;
        address priceFeed;
    }

    Branch[] internal branches;
    address internal liquidator;

    function setUp() public {
        string memory rpc = vm.envString("MAINNET_RPC_URL");
        uint256 blk = vm.envOr("FORK_BLOCK", uint256(0));
        if (blk > 0) vm.createSelectFork(rpc, blk);
        else vm.createSelectFork(rpc);

        // Addresses from docs.liquity.org/v2-documentation/technical-resources ("Legacy V2" mainnet deployment).
        // VERIFY these against the deployment you actually care about before trusting results.
        branches.push(
            Branch(
                "ETH",
                0x38e1F07b954cFaB7239D7acab49997FBaAD96476,
                0x81D78814DF42DA2caB0E8870C477bC3Ed861DE66,
                0x3279e2B49ff60dAFb276FBAFF847383B67a7ec2d
            )
        );
        branches.push(
            Branch(
                "wstETH",
                0x2D4ef56cb626E9a4C90c156018BA9CE269573c61,
                0xb47eF60132dEaBc89580Fd40e49C062D93070046,
                0x4c275608887ad2eB049d9006E6852BC3ee8A00Fa
            )
        );
        branches.push(
            Branch(
                "rETH",
                0x3b48169809DD827F22C9e0F2d71ff12Ea7A94a2F,
                0xde026433882a9DdED65cAc4FfF8402FAFFF40FcA,
                0x93d3a2234e67C2aD494735cd6676fb4b79a6De97
            )
        );

        liquidator = makeAddr("liquidator");
        _log(string.concat("fork block=", vm.toString(block.number), " ts=", vm.toString(block.timestamp)));
    }

    function test_batchLiquidate() public {
        uint256 only = vm.envOr("LIQ_BRANCH", uint256(99));
        for (uint256 i = 0; i < branches.length; i++) {
            if (only != 99 && only != i) continue;
            _runBranch(i);
        }
    }

    /// Calling with nothing liquidatable at the real price must revert NothingToLiquidate().
    function test_revertsWhenNothingLiquidatable() public {
        Branch memory b = branches[0];
        ITroveManagerV2 tm = ITroveManagerV2(b.troveManager);
        uint256 id = tm.getTroveFromTroveIdsArray(0);
        uint256 price = IPriceFeedV2(b.priceFeed).lastGoodPrice();
        uint256 mcr = _mcr(0, b.addressesRegistry);
        uint256 icr = tm.getCurrentICR(id, price);
        _log(string.concat("[neg] trove ", vm.toString(id), " ICR=", vm.toString(icr), " MCR=", vm.toString(mcr)));
        if (icr < mcr) {
            _log("[neg] trove already liquidatable at real price, skipping negative test");
            return;
        }
        vm.mockCall(b.priceFeed, abi.encodeWithSelector(IPriceFeedV2.fetchPrice.selector), abi.encode(price, false));
        uint256[] memory ids = new uint256[](1);
        ids[0] = id;
        vm.prank(liquidator);
        vm.expectRevert(bytes4(keccak256("NothingToLiquidate()")));
        tm.batchLiquidateTroves(ids);
    }

    // ------------------------------------------------------------------

    function _runBranch(uint256 i) internal {
        Branch memory b = branches[i];
        ITroveManagerV2 tm = ITroveManagerV2(b.troveManager);
        _log(string.concat("=== branch ", b.name, " troveManager=", vm.toString(b.troveManager)));

        uint256 mcr = _mcr(i, b.addressesRegistry);
        uint256 n = tm.getTroveIdsCount();
        uint256 basePrice = IPriceFeedV2(b.priceFeed).lastGoodPrice();
        _log(
            string.concat(
                "troves=",
                vm.toString(n),
                " MCR=",
                vm.toString(mcr),
                " lastGoodPrice=",
                vm.toString(basePrice),
                " shutdownTime=",
                vm.toString(tm.shutdownTime()),
                " lastZombie=",
                vm.toString(tm.lastZombieTroveId())
            )
        );

        if (n <= 1) {
            _log("branch has only one trove; Liquity forbids liquidating the final trove in an active branch; skipping");
            return;
        }

        (uint256[] memory ids, uint256 price, uint256 drop) = _findLiquidatable(tm, mcr, basePrice, n);
        if (ids.length == 0) {
            _log("no liquidatable troves found within scan window / drop range; skipping branch");
            return;
        }
        _log(
            string.concat(
                "liquidatable=", vm.toString(ids.length), " at simulated drop bps=", vm.toString(drop), " price=", vm.toString(price)
            )
        );
        for (uint256 k = 0; k < ids.length; k++) {
            _log(
                string.concat(
                    "  id=", vm.toString(ids[k]), " ICR=", vm.toString(tm.getCurrentICR(ids[k], price))
                )
            );
        }

        // pin the price TroveManager will see
        vm.mockCall(b.priceFeed, abi.encodeWithSelector(IPriceFeedV2.fetchPrice.selector), abi.encode(price, false));

        address sp = tm.stabilityPool();
        address coll = IAddressesRegistryV2(b.addressesRegistry).collToken();
        uint256 spBoldBefore = IStabilityPoolV2(sp).getTotalBoldDeposits();
        uint256 spCollBefore = IStabilityPoolV2(sp).getCollBalance();
        uint256 wethBefore = IERC20Min(WETH).balanceOf(liquidator);
        uint256 collBefore = IERC20Min(coll).balanceOf(liquidator);
        _log(string.concat("SP bold before=", vm.toString(spBoldBefore), " SP coll before=", vm.toString(spCollBefore)));

        vm.recordLogs();
        uint256 g0 = gasleft();
        vm.prank(liquidator);
        tm.batchLiquidateTroves(ids);
        uint256 gasUsed = g0 - gasleft();
        Vm.Log[] memory logs = vm.getRecordedLogs();

        _log(string.concat("batchLiquidateTroves ok, gas~", vm.toString(gasUsed), " logs=", vm.toString(logs.length)));
        LiqEv memory ev = _dumpLogs(logs);

        // ---- post-state & assertions
        for (uint256 k = 0; k < ids.length; k++) {
            uint8 st = tm.getTroveStatus(ids[k]);
            _log(string.concat("  id=", vm.toString(ids[k]), " status after=", vm.toString(uint256(st))));
            assertEq(uint256(st), 3, "trove not closedByLiquidation");
        }
        uint256 spBoldAfter = IStabilityPoolV2(sp).getTotalBoldDeposits();
        uint256 spCollAfter = IStabilityPoolV2(sp).getCollBalance();
        uint256 wethDelta = IERC20Min(WETH).balanceOf(liquidator) - wethBefore;
        uint256 collDelta = IERC20Min(coll).balanceOf(liquidator) - collBefore;
        _log(
            string.concat(
                "SP bold after=", vm.toString(spBoldAfter), " SP coll after=", vm.toString(spCollAfter)
            )
        );
        _log(
            string.concat(
                "liquidator WETH delta=", vm.toString(wethDelta), " collToken delta=", vm.toString(collDelta)
            )
        );

        assertEq(spBoldBefore - spBoldAfter, ev.debtOffsetBySP, "SP bold drop != debtOffsetBySP");
        assertEq(spCollAfter - spCollBefore, ev.collSentToSP, "SP coll gain != collSentToSP");
        if (coll == WETH) {
            assertEq(wethDelta, ev.ethGasComp + ev.collGasComp, "liquidator comp mismatch (WETH branch)");
        } else {
            assertEq(wethDelta, ev.ethGasComp, "liquidator WETH comp mismatch");
            assertEq(collDelta, ev.collGasComp, "liquidator coll comp mismatch");
        }
        assertGt(ev.debtOffsetBySP + ev.debtRedistributed, 0, "no debt liquidated");
    }

    function _findLiquidatable(ITroveManagerV2 tm, uint256 mcr, uint256 basePrice, uint256 n)
        internal
        view
        returns (uint256[] memory out, uint256 price, uint256 drop)
    {
        uint256 scan = vm.envOr("MAX_SCAN", uint256(300));
        if (scan > n) scan = n;
        uint256 step = vm.envOr("DROP_STEP_BPS", uint256(500));
        uint256 maxDrop = vm.envOr("MAX_DROP_BPS", uint256(5000));
        require(maxDrop < 10_000, "MAX_DROP_BPS must be below 10000");
        require(step > 0, "DROP_STEP_BPS must be positive");
        drop = vm.envOr("START_DROP_BPS", uint256(0));

        uint256 maxLiquidations = n - 1; // Liquity will revert if a liquidation closes the final trove in an active branch.
        uint256[] memory ids = new uint256[](scan);
        uint256[] memory ratios = new uint256[](scan);
        for (; drop <= maxDrop; drop += step) {
            price = basePrice * (10_000 - drop) / 10_000;
            uint256 count;
            for (uint256 j = 0; j < scan; j++) {
                uint256 id = tm.getTroveFromTroveIdsArray(j);
                uint8 st = tm.getTroveStatus(id);
                if (st != 1 && st != 4) continue; // active or zombie only
                uint256 icr = tm.getCurrentICR(id, price);
                if (icr < mcr) {
                    ids[count] = id;
                    ratios[count] = icr;
                    count++;
                }
            }
            if (count > 0) {
                uint256 take = count < maxLiquidations ? count : maxLiquidations;
                out = new uint256[](take);
                // Prefer the most undercollateralized candidates when the scan finds more than can be closed.
                for (uint256 k = 0; k < take; k++) {
                    uint256 minIndex = k;
                    for (uint256 j = k + 1; j < count; j++) {
                        if (ratios[j] < ratios[minIndex]) minIndex = j;
                    }
                    (ids[k], ids[minIndex]) = (ids[minIndex], ids[k]);
                    (ratios[k], ratios[minIndex]) = (ratios[minIndex], ratios[k]);
                    out[k] = ids[k];
                }
                return (out, price, drop);
            }
            if (step == 0) break;
        }
        out = new uint256[](0);
    }

    function _dumpLogs(Vm.Log[] memory logs) internal returns (LiqEv memory ev) {
        for (uint256 i = 0; i < logs.length; i++) {
            bytes32 t0 = logs[i].topics.length > 0 ? logs[i].topics[0] : bytes32(0);
            _log(
                string.concat(
                    "  log[", vm.toString(i), "] emitter=", vm.toString(logs[i].emitter), " topic0=", vm.toString(t0)
                )
            );
            if (t0 == LIQ_TOPIC) {
                LiqEv memory item = abi.decode(logs[i].data, (LiqEv));
                // batchLiquidateTroves can emit one Liquidation event per trove.
                // Aggregate every event before comparing with aggregate post-state deltas.
                ev.debtOffsetBySP += item.debtOffsetBySP;
                ev.debtRedistributed += item.debtRedistributed;
                ev.ethGasComp += item.ethGasComp;
                ev.collGasComp += item.collGasComp;
                ev.collSentToSP += item.collSentToSP;
                ev.collRedistributed += item.collRedistributed;
                ev.collSurplus += item.collSurplus;
                ev.L_coll += item.L_coll;
                ev.L_boldDebt += item.L_boldDebt;
                ev.price = item.price;
                _log(
                    string.concat(
                        "  >> Liquidation debtOffsetBySP=", vm.toString(item.debtOffsetBySP),
                        " debtRedistributed=", vm.toString(item.debtRedistributed),
                        " ethGasComp=", vm.toString(item.ethGasComp),
                        " collGasComp=", vm.toString(item.collGasComp)
                    )
                );
                _log(
                    string.concat(
                        "  >> collSentToSP=", vm.toString(item.collSentToSP),
                        " collRedistributed=", vm.toString(item.collRedistributed),
                        " collSurplus=", vm.toString(item.collSurplus),
                        " price=", vm.toString(item.price)
                    )
                );
            }
        }
    }

    function _mcr(uint256 i, address registry) internal view returns (uint256 mcr) {
        try IAddressesRegistryV2(registry).MCR() returns (uint256 v) {
            return v;
        } catch {
            string memory key = string.concat("MCR_", vm.toString(i));
            mcr = vm.envOr(key, uint256(0));
            require(mcr != 0, "MCR() read failed; set MCR_<branch> env override");
        }
    }

    function _log(string memory s) internal {
        console2.log(s);
        vm.writeLine(LOGFILE, s);
    }
}
