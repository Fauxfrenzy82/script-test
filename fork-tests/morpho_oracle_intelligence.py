"""KRATOS oracle intelligence primitives.

Conservative, evidence-labelled inspection for Morpho oracle contracts. Unknown
contracts stay UNKNOWN; absence of an SVR registry match is never treated as proof
of an open/low-competition liquidation path.
"""
from __future__ import annotations

from typing import Any
from web3 import Web3

ZERO = "0x0000000000000000000000000000000000000000"
CHAINLINK_READ_ABI = [
    {"type":"function","name":"decimals","stateMutability":"view","inputs":[],"outputs":[{"type":"uint8"}]},
    {"type":"function","name":"description","stateMutability":"view","inputs":[],"outputs":[{"type":"string"}]},
    {"type":"function","name":"latestRoundData","stateMutability":"view","inputs":[],"outputs":[
        {"type":"uint80"},{"type":"int256"},{"type":"uint256"},{"type":"uint256"},{"type":"uint80"}]},
]
MORPHO_CHAINLINK_V2_ABI = [
    {"type":"function","name":name,"stateMutability":"view","inputs":[],"outputs":[{"type":"address"}]}
    for name in ("BASE_FEED_1","BASE_FEED_2","QUOTE_FEED_1","QUOTE_FEED_2","BASE_VAULT","QUOTE_VAULT")
]

def _safe_call(contract, name: str):
    try:
        return getattr(contract.functions, name)().call()
    except Exception:
        return None

def inspect_oracle(w3, address: str, block_identifier: int | str = "latest") -> dict[str, Any]:
    """Inspect a Morpho oracle without assuming every oracle is Chainlink-based."""
    checksum = Web3.to_checksum_address(address)
    code = w3.eth.get_code(checksum, block_identifier=block_identifier)
    if not code:
        return {"address": checksum, "family": "UNKNOWN", "confidence": "none",
                "reason": "oracle address has no bytecode at inspected block", "feeds": [], "vaults": []}
    result: dict[str, Any] = {
        "address": checksum, "code_hash": Web3.keccak(code).hex(),
        "family": "OTHER_ORACLE", "confidence": "low",
        "feeds": [], "vaults": [], "inspection_block": block_identifier,
    }
    oracle = w3.eth.contract(address=checksum, abi=CHAINLINK_READ_ABI)
    round_data = _safe_call(oracle, "latestRoundData")
    decimals = _safe_call(oracle, "decimals")
    description = _safe_call(oracle, "description")
    if round_data is not None and decimals is not None:
        result.update({"family":"STANDARD_CHAINLINK", "confidence":"medium",
                       "feed_decimals":int(decimals), "feed_description":description,
                       "latest_round_id":int(round_data[0]), "answer":str(round_data[1]),
                       "updated_at":int(round_data[3])})
    wrapper = w3.eth.contract(address=checksum, abi=MORPHO_CHAINLINK_V2_ABI)
    getter_values = {}
    for name in ("BASE_FEED_1","BASE_FEED_2","QUOTE_FEED_1","QUOTE_FEED_2","BASE_VAULT","QUOTE_VAULT"):
        value = _safe_call(wrapper, name)
        if value and str(value).lower() != ZERO.lower():
            getter_values[name] = Web3.to_checksum_address(value)
    if getter_values:
        result["family"] = "MORPHO_CHAINLINK_COMPOSITE"
        result["confidence"] = "high"
        result["feeds"] = [v for k,v in getter_values.items() if "FEED" in k]
        result["vaults"] = [v for k,v in getter_values.items() if "VAULT" in k]
        result["dependencies"] = getter_values
    elif result["family"] == "OTHER_ORACLE":
        result["reason"] = "not recognized as a standard Chainlink aggregator or Morpho Chainlink V2 wrapper"
    result["svr_classification"] = "UNKNOWN"
    result["svr_reason"] = "no verified chain-specific SVR feed registry match was supplied"
    return result

def classify_svr(oracle: dict[str, Any], chain_id: int,
                 verified_feed_addresses: set[str] | None = None) -> dict[str, Any]:
    """Classify only exact feed-address matches from a verified chain-specific registry."""
    verified = {x.lower() for x in (verified_feed_addresses or set())}
    leaves = [x.lower() for x in oracle.get("feeds", [])]
    if not verified:
        return {"classification":"UNKNOWN", "matched_feeds":[],
                "reason":"verified SVR registry unavailable; do not infer OPEN"}
    matches = sorted(set(leaves).intersection(verified))
    if matches:
        return {"classification":"SVR_CONFIRMED", "matched_feeds":matches,
                "reason":"exact underlying feed address matched the supplied chain registry"}
    return {"classification":"STANDARD_OR_NON_SVR_UNVERIFIED", "matched_feeds":[],
            "reason":"no exact match; this does not establish low competition or public-only orderflow"}

def classify_trigger(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """Compare two same-market observations; separates price and debt-accrual drivers."""
    if not previous:
        return {"cause":"BASELINE_PENDING", "confidence":"none",
                "reason":"first observation; no prior same-market baseline"}
    old_price, new_price = int(previous["oracle_price"]), int(current["oracle_price"])
    old_debt, new_debt = int(previous["borrowed_assets"]), int(current["borrowed_assets"])
    price_changed = old_price != new_price
    debt_increased = new_debt > old_debt
    if price_changed and debt_increased:
        cause = "PRICE_AND_INTEREST"
    elif price_changed:
        cause = "PRICE_MOVEMENT"
    elif debt_increased:
        cause = "INTEREST_ACCRUAL"
    else:
        cause = "NO_MATERIAL_CHANGE"
    return {"cause":cause, "confidence":"high" if cause != "NO_MATERIAL_CHANGE" else "medium",
            "price_delta_bps": (new_price-old_price)*10000//max(1,old_price),
            "borrowed_assets_delta":str(new_debt-old_debt),
            "reason":"same-market borrower observations compared at verified chain state"}

def liquidation_incentive_factor(lltv_wad: int) -> int:
    """Morpho Blue LIF formula, scaled by 1e18."""
    if not 0 < int(lltv_wad) < 10**18:
        raise ValueError("LLTV must be between zero and 1e18")
    return min(115 * 10**16, 10**18 * 10**18 // (10**18 - 3 * (10**18-int(lltv_wad))//10))

def choose_repayment_candidates(debt_assets: int, max_repay_assets: int | None = None) -> list[int]:
    """Generate bounded repay sizes; exact collateral and simulation checks remain mandatory."""
    debt = int(debt_assets)
    if debt <= 0:
        return []
    cap = min(debt, int(max_repay_assets)) if max_repay_assets is not None else debt
    return sorted({max(1, cap*p//100) for p in (10,25,50,75,100) if cap*p//100 > 0})
