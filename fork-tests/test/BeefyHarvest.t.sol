// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Test, console2} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";

/// Fork test for any Beefy strategy's harvest().
///
/// Beefy strategies expose (permissionless, whenNotPaused):
///   harvest()                       -> pays call fee to tx.origin
///   harvest(address callFeeRecipient)
/// and emit StratHarvest(address indexed harvester, uint256 wantHarvested, uint256 tvl) plus usually
/// ChargedFees(uint256 callFees, uint256 beefyFees, uint256 strategistFees).
/// Some strategy types revert on specific conditions (e.g. CLM strategies revert NotCalm()).
///
/// Env:
///   BEEFY_RPC_URL     required, RPC for the chain the strategy lives on
///   BEEFY_STRATEGY    required, strategy address (find it via the vault's strategy() on app.beefy.com / vault contract)
///   BEEFY_FORK_BLOCK  optional
///   WARP_SECONDS      optional, time to advance before harvest so rewards accrue (default 3600).
///                     Oracle-reading strategies can revert on stale feeds if this is large; lower it then.
///   BLOCK_TIME        optional seconds per block for vm.roll (default 12)
contract BeefyHarvestForkTest is Test {
    string constant LOGFILE = "logs/beefy-harvest.log";

    bytes32 constant STRAT_HARVEST = keccak256("StratHarvest(address,uint256,uint256)");
    bytes32 constant CHARGED_FEES = keccak256("ChargedFees(uint256,uint256,uint256)");

    address strat;
    address harvester;
    uint256 simulatedGasPrice;

    function setUp() public {
        string memory rpc = vm.envString("BEEFY_RPC_URL");
        uint256 blk = vm.envOr("BEEFY_FORK_BLOCK", uint256(0));
        if (blk > 0) vm.createSelectFork(rpc, blk);
        else vm.createSelectFork(rpc);
        address explicitStrategy = vm.envOr("BEEFY_STRATEGY", address(0));
        if (explicitStrategy != address(0)) {
            strat = explicitStrategy;
        } else {
            address vault = vm.envAddress("BEEFY_VAULT_ADDRESS");
            (bool strategyOk, bytes memory strategyData) = vault.staticcall(abi.encodeWithSignature("strategy()"));
            require(strategyOk && strategyData.length >= 32, "Beefy vault strategy() lookup failed");
            strat = abi.decode(strategyData, (address));
            _log(string.concat("[vault] address=", vm.toString(vault)));
        }
        _log(string.concat("[resolved-strategy] address=", vm.toString(strat)));
        harvester = makeAddr("harvester");
        simulatedGasPrice = vm.envOr("SIM_GAS_PRICE_WEI", block.basefee);
        vm.txGasPrice(simulatedGasPrice);
        _log(string.concat("simulated gas price wei=", vm.toString(simulatedGasPrice), " basefee wei=", vm.toString(block.basefee)));
        require(strat.code.length > 0, "Resolved Beefy strategy has no code on selected chain");
        (bool nativeOk, address nativeToken) = _tryAddr("native()");
        if (nativeOk) {
            _log(string.concat("[reward-asset] address=", vm.toString(nativeToken)));
            (bool decimalsOk, uint256 rewardDecimals) = _tryUintAt(nativeToken, "decimals()");
            if (decimalsOk) _log(string.concat("[reward-asset] decimals=", vm.toString(rewardDecimals)));
        }
        _log(
            string.concat(
                "fork chainid=", vm.toString(block.chainid), " block=", vm.toString(block.number),
                " strategy=", vm.toString(strat)
            )
        );
    }

    function test_harvest() public {
        _dumpState("before");

        (bool okP, uint256 pausedV) = _tryUint("paused()");
        if (okP && pausedV == 1) {
            _log("strategy is paused; harvest would revert (whenNotPaused). Verifying that:");
            vm.prank(harvester, harvester);
            (bool okH,) = strat.call(abi.encodeWithSignature("harvest()"));
            assertFalse(okH, "paused strategy harvested");
            return;
        }

        uint256 warpBy = vm.envOr("WARP_SECONDS", uint256(3600));
        uint256 blockTime = vm.envOr("BLOCK_TIME", uint256(12));
        if (warpBy > 0) {
            vm.warp(block.timestamp + warpBy);
            vm.roll(block.number + warpBy / blockTime);
            _log(string.concat("warped +", vm.toString(warpBy), "s"));
        }
        (bool okCR, uint256 callReward) = _tryUint("callReward()");
        if (okCR) _log(string.concat("callReward() preview=", vm.toString(callReward)));

        (, uint256 tvlBefore) = _tryUint("balanceOf()");
        uint256 nativeBefore = _nativeBalance(harvester);

        vm.recordLogs();
        uint256 g0 = gasleft();
        // prank both msg.sender and tx.origin: harvest() pays callFee to tx.origin
        vm.prank(harvester, harvester);
        (bool ok, bytes memory ret) = strat.call(abi.encodeWithSignature("harvest(address)", harvester));
        if (!ok) {
            _log("harvest(address) failed, trying harvest()");
            vm.prank(harvester, harvester);
            (ok, ret) = strat.call(abi.encodeWithSignature("harvest()"));
        }
        uint256 gasUsed = g0 - gasleft();
        Vm.Log[] memory logs = vm.getRecordedLogs();

        if (!ok) {
            _log(string.concat("HARVEST REVERTED returndata=", vm.toString(ret)));
            _logRevert(ret);
            revert("harvest reverted");
        }
        uint256 estimatedInternalGasCost = gasUsed * simulatedGasPrice;
        _log(string.concat("harvest ok gas~", vm.toString(gasUsed), " logs=", vm.toString(logs.length)));
        _log(string.concat("estimated internal gas cost wei=", vm.toString(estimatedInternalGasCost), " (excludes transaction intrinsic/outer overhead)"));

        bool sawHarvest;
        for (uint256 i = 0; i < logs.length; i++) {
            bytes32 t0 = logs[i].topics.length > 0 ? logs[i].topics[0] : bytes32(0);
            _log(
                string.concat(
                    "  log[", vm.toString(i), "] emitter=", vm.toString(logs[i].emitter), " topic0=", vm.toString(t0)
                )
            );
            if (t0 == STRAT_HARVEST && logs[i].emitter == strat) {
                sawHarvest = true;
                (uint256 wantHarvested, uint256 tvl) = abi.decode(logs[i].data, (uint256, uint256));
                _log(
                    string.concat(
                        "  >> StratHarvest harvester=", vm.toString(address(uint160(uint256(logs[i].topics[1])))),
                        " wantHarvested=", vm.toString(wantHarvested), " tvl=", vm.toString(tvl)
                    )
                );
            } else if (t0 == CHARGED_FEES && logs[i].emitter == strat) {
                (uint256 callFees, uint256 beefyFees, uint256 stratFees) =
                    abi.decode(logs[i].data, (uint256, uint256, uint256));
                _log(
                    string.concat(
                        "  >> ChargedFees call=", vm.toString(callFees), " beefy=", vm.toString(beefyFees),
                        " strategist=", vm.toString(stratFees)
                    )
                );
            }
        }

        _dumpState("after");
        (, uint256 tvlAfter) = _tryUint("balanceOf()");
        _log(
            string.concat(
                "tvl before=", vm.toString(tvlBefore), " after=", vm.toString(tvlAfter),
                " fee-token delta=", vm.toString(_nativeBalance(harvester) - nativeBefore)
            )
        );

        // Strategies only emit StratHarvest when there was something to compound; a no-op harvest is not a failure.
        if (!sawHarvest) _log("NOTE: no StratHarvest event: no rewards were available (try larger WARP_SECONDS)");
        else assertGe(tvlAfter, tvlBefore, "tvl decreased after harvest");
    }

    // ------------------------------------------------------------------

    function _dumpState(string memory tag) internal {
        string memory s = string.concat("[", tag, "]");
        (bool ok, uint256 v) = _tryUint("balanceOf()");
        if (ok) s = string.concat(s, " balanceOf=", vm.toString(v));
        (ok, v) = _tryUint("balanceOfWant()");
        if (ok) s = string.concat(s, " balanceOfWant=", vm.toString(v));
        (ok, v) = _tryUint("balanceOfPool()");
        if (ok) s = string.concat(s, " balanceOfPool=", vm.toString(v));
        (ok, v) = _tryUint("lastHarvest()");
        if (ok) s = string.concat(s, " lastHarvest=", vm.toString(v));
        (ok, v) = _tryUint("paused()");
        if (ok) s = string.concat(s, " paused=", vm.toString(v));
        (ok, v) = _tryUint("lockedProfit()");
        if (ok) s = string.concat(s, " lockedProfit=", vm.toString(v));
        (ok, v) = _tryUint("lockDuration()");
        if (ok) s = string.concat(s, " lockDuration=", vm.toString(v));
        _log(s);

        (bool okV, address vault) = _tryAddr("vault()");
        if (okV) {
            (ok, v) = _tryUintAt(vault, "getPricePerFullShare()");
            if (ok) _log(string.concat("  vault=", vm.toString(vault), " ppfs=", vm.toString(v)));
        }
        (bool okW, address want) = _tryAddr("want()");
        if (okW) _log(string.concat("  want=", vm.toString(want)));
    }

    function _nativeBalance(address who) internal view returns (uint256) {
        (bool ok, address native) = _tryAddr("native()");
        if (!ok) return 0;
        (bool ok2, bytes memory r) = native.staticcall(abi.encodeWithSignature("balanceOf(address)", who));
        return ok2 && r.length >= 32 ? abi.decode(r, (uint256)) : 0;
    }

    function _tryUint(string memory sig) internal view returns (bool, uint256) {
        return _tryUintAt(strat, sig);
    }

    function _tryUintAt(address target, string memory sig) internal view returns (bool, uint256) {
        (bool ok, bytes memory r) = target.staticcall(abi.encodeWithSignature(sig));
        if (!ok || r.length < 32) return (false, 0);
        return (true, abi.decode(r, (uint256)));
    }

    function _tryAddr(string memory sig) internal view returns (bool, address) {
        (bool ok, bytes memory r) = strat.staticcall(abi.encodeWithSignature(sig));
        if (!ok || r.length < 32) return (false, address(0));
        return (true, abi.decode(r, (address)));
    }

    function _logRevert(bytes memory ret) internal {
        if (ret.length >= 4) {
            bytes4 sel;
            assembly { sel := mload(add(ret, 32)) }
            _log(string.concat("revert selector=", vm.toString(bytes32(sel))));
            if (sel == 0x08c379a0 && ret.length >= 68) {
                bytes memory body = new bytes(ret.length - 4);
                for (uint256 i = 0; i < body.length; i++) body[i] = ret[i + 4];
                _log(string.concat("revert reason: ", abi.decode(body, (string))));
            }
        }
    }

    function _log(string memory s) internal {
        console2.log(s);
        vm.writeLine(LOGFILE, s);
    }
}
