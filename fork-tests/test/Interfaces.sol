// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

// Minimal interfaces, signatures taken from liquity/bold (main) and beefyfinance/beefy-contracts.

interface IERC20Min {
    function balanceOf(address) external view returns (uint256);
}

// Liquity v2 TroveManager. Trove status enum: 0 nonExistent, 1 active, 2 closedByOwner, 3 closedByLiquidation, 4 zombie
interface ITroveManagerV2 {
    function getTroveIdsCount() external view returns (uint256);
    function getTroveFromTroveIdsArray(uint256 index) external view returns (uint256);
    function getCurrentICR(uint256 troveId, uint256 price) external view returns (uint256);
    function getTroveStatus(uint256 troveId) external view returns (uint8);
    function batchLiquidateTroves(uint256[] calldata troveIds) external;
    function stabilityPool() external view returns (address);
    function shutdownTime() external view returns (uint256);
    function lastZombieTroveId() external view returns (uint256);
}

interface IStabilityPoolV2 {
    function getTotalBoldDeposits() external view returns (uint256);
    function getCollBalance() external view returns (uint256);
}

interface IPriceFeedV2 {
    function fetchPrice() external returns (uint256, bool);
    function lastGoodPrice() external view returns (uint256);
}

// MCR() is read by TroveManager's constructor from the AddressesRegistry. MCR is internal on TroveManager itself.
interface IAddressesRegistryV2 {
    function MCR() external view returns (uint256);
    function collToken() external view returns (address);
}
