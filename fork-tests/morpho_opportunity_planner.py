"""Debt-prioritised Morpho Blue liquidation economics planner.

The planner measures the unhealthy-position debt universe in USD, ranks larger
positions first, tests several repayment sizes and routes, and records gross
quote economics. It never signs, deploys, broadcasts, or treats a quote as
proof of executable or realised profit. Exact net profitability belongs to the
final executor calldata simulation.
"""
from __future__ import annotations
import json
import os
import requests
from decimal import Decimal
from typing import Any

from web3 import Web3
from polygon_rpc import connect_polygon_web3, live_polygon_fee_data
from execution_policy import max_gas_price_wei
from security_utils import redact_secrets

from morpho_execution import (
    MORPHO, QUOTER_V2, WMATIC, MULTICALL3, MORPHO_ABI, QUOTER_ABI,
    _accrued_market, _best_route_quote, _best_quickswap_v2_route, _price_usd, _token_decimals,
    liquidation_incentive_factor_wad, shares_to_assets_up,
    seized_assets_for_repay, flash_loan_amount,
)

JPYC = Web3.to_checksum_address("0xE7C3D8C9a439feDe00D2600032D5dB0Be71C3c29")
USDC = Web3.to_checksum_address("0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359")
FORENSIC_TARGET_MARKET_IDS = {
    "0x7a940c048ca396d1bbd5ca4dc6fbc6bee49f18460d76f37c52a6f4bde0feabc8",
    "0x7675bf76c38e14b5e333ccf2c91e8404e01661a7650737915c3b708f8b1a4e65",
    "0xbb8f9841d542f365fac6ac4d026c3257450aaebe63ce113798fb6d5a75686b8b",
    "0xd9d3170e57717c0983662cee4e41d0e7244c49ef7a3422892a3b9c1d19523fad",
}
FORENSIC_TARGET_ORACLES = {
    "0xc24a4977fb0d8d664008d872f77f0726f7345b31",
    "0xd52edba67127d8bd0864c345f530eafb93a21ae4",
    "0xc579202d539cbab213d4696eba45b10365adfb19",
    "0x3649572d6bf05cbb81697e38f4154848c62a6414",
}
FORENSIC_TARGET_COLLATERALS = {
    "0x609dd5c538cb73a9d8b15f6f5c5384c693a6deab",
    "0xfdfbae5cca1b308c5efbc643b9abc95e2dfa8e71",
    "0xe122f7af4284a530d8309e48fa223d52cb4d34b8",
    "0xafdd55f0683789c43c1326671122145862172762",
}


DDL = """
CREATE TABLE IF NOT EXISTS morpho_liquidation_plans (
 plan_id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
 market_id text NOT NULL, borrower_address text NOT NULL, repay_bps integer NOT NULL,
 status text NOT NULL, repay_shares numeric(78,0), repay_assets numeric(78,0),
 collateral_seized numeric(78,0), quoted_output numeric(78,0),
 amount_out_minimum numeric(78,0), gas_price_wei numeric(78,0),
 gas_limit_estimate numeric(78,0), gas_cost_native numeric(78,0),
 gas_cost_debt_token numeric(78,0), gross_profit_usd numeric,
 gas_cost_usd numeric, net_profit_usd numeric,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS morpho_liquidation_plans_recent_idx
 ON morpho_liquidation_plans(market_id,borrower_address,created_at DESC);
ALTER TABLE morpho_liquidation_candidates
 ADD COLUMN IF NOT EXISTS planner_checked_at timestamptz;
"""


def _debt_price_usd(w3, quoter, address: str, decimals: int) -> Decimal:
    """Prefer a fresh market price; fall back to a small live on-chain quote into USDC."""
    try:
        return _price_usd(address)
    except Exception:
        token = Web3.to_checksum_address(address)
        if token.lower() == USDC.lower():
            raise
        usdc_usd = _price_usd(USDC)
        token_decimals = int(decimals)
        if token_decimals < 0 or token_decimals > 36:
            raise RuntimeError("unsupported token decimals for on-chain price fallback")
        # Quote 0.01 token to limit price impact while retaining enough output precision.
        sample_amount = max(1, (10 ** token_decimals) // 100)
        quoted_usdc, _path, _fees, _gas, _tokens = _best_route_quote(
            w3, quoter, token, USDC, sample_amount, allow_three_hop=False
        )
        token_units = Decimal(sample_amount) / Decimal(10 ** token_decimals)
        price = (Decimal(int(quoted_usdc)) / Decimal(10**6)) / token_units * usdc_usd
        if price <= 0:
            raise RuntimeError("on-chain token/USDC price quote was zero")
        return price


def _decode_optional_erc20_text(raw: bytes) -> str | None:
    """Decode standard ABI string or legacy bytes32 name/symbol return data."""
    if not raw:
        return None
    try:
        if len(raw) == 32:
            value = raw.rstrip(b"\x00").decode("utf-8", errors="strict").strip()
            return value or None
        if len(raw) >= 64:
            offset = int.from_bytes(raw[:32], "big")
            if offset + 32 <= len(raw):
                size = int.from_bytes(raw[offset:offset+32], "big")
                if 0 < size <= 256 and offset + 32 + size <= len(raw):
                    value = raw[offset+32:offset+32+size].decode("utf-8", errors="strict").strip()
                    return value or None
    except Exception:
        return None
    return None


def _asset_call(w3, address: str, signature: str, args: bytes = b"", block: int | None = None) -> bytes | None:
    try:
        data = Web3.keccak(text=signature)[:4] + args
        return bytes(w3.eth.call({"to": Web3.to_checksum_address(address), "data": data},
                                 block_identifier=block))
    except Exception:
        return None


def _inspect_collateral_asset(w3, address: str, amount: int, block: int) -> dict[str, Any]:
    """Read-only forensic fingerprint for non-standard collateral ERC20s.

    This does not assume decimals=18, does not infer identity from an oracle,
    and never submits a transaction. It checks metadata variants, proxy slots,
    ERC4626-style underlying/preview methods, bytecode identity and public DEX
    pool discovery so an absent route has a concrete explanation.
    """
    token = Web3.to_checksum_address(address)
    code = bytes(w3.eth.get_code(token, block_identifier=block))
    result: dict[str, Any] = {
        "address": token,
        "block_number": int(block),
        "contract_code_bytes": len(code),
        "code_hash": Web3.keccak(code).hex() if code else None,
        "runtime_code_hex": code.hex() if code else None,
        "has_code": bool(code),
    }
    if not code:
        result["classification"] = "no_contract_code"
        return result

    # EIP-1167-style clones are not EIP-1967 proxies. Extract PUSH20 targets
    # from very small runtime bytecode so the shared token implementation can
    # be fingerprinted independently.
    push20_targets = []
    for offset, opcode in enumerate(code[:-20]):
        if opcode == 0x73:
            target = code[offset + 1:offset + 21]
            if len(target) == 20 and int.from_bytes(target, "big") != 0:
                push20_targets.append(Web3.to_checksum_address("0x" + target.hex()))
    result["push20_targets"] = list(dict.fromkeys(push20_targets))
    result["minimal_proxy_implementation"] = (
        result["push20_targets"][0]
        if len(code) <= 64 and len(result["push20_targets"]) == 1 else None
    )
    if result["minimal_proxy_implementation"]:
        implementation = result["minimal_proxy_implementation"]
        implementation_code = bytes(w3.eth.get_code(implementation, block_identifier=block))
        result["implementation_code_bytes"] = len(implementation_code)
        result["implementation_code_hash"] = (
            Web3.keccak(implementation_code).hex() if implementation_code else None
        )
        result["implementation_runtime_code_hex"] = (
            implementation_code.hex() if implementation_code else None
        )

    for label, selector in (
        ("name", "name()"), ("symbol", "symbol()"),
        ("decimals", "decimals()"), ("total_supply", "totalSupply()"),
        ("owner", "owner()"), ("paused", "paused()"),
    ):
        raw = _asset_call(w3, token, selector, block=block)
        if raw is None:
            result[label] = None
        elif label in ("name", "symbol"):
            result[label] = _decode_optional_erc20_text(raw)
        elif label == "owner":
            result[label] = Web3.to_checksum_address("0x" + raw[-20:].hex()) if len(raw) >= 32 else None
        elif label == "paused":
            result[label] = bool(int.from_bytes(raw[-32:], "big")) if len(raw) >= 32 else None
        else:
            result[label] = int.from_bytes(raw[-32:], "big") if len(raw) >= 32 else None

    # EIP-1967 proxy slots. A zero implementation slot is normal for non-proxies.
    implementation_slot = int("360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc", 16)
    admin_slot = int("b53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103", 16)
    for label, slot in (("eip1967_implementation", implementation_slot), ("eip1967_admin", admin_slot)):
        try:
            raw = bytes(w3.eth.get_storage_at(token, slot, block_identifier=block))
            value = int.from_bytes(raw, "big") & ((1 << 160) - 1)
            result[label] = Web3.to_checksum_address("0x" + value.to_bytes(20, "big").hex()) if value else None
        except Exception:
            result[label] = None

    amount_word = int(max(0, amount)).to_bytes(32, "big")
    underlying_raw = _asset_call(w3, token, "asset()", block=block)
    underlying = None
    if underlying_raw and len(underlying_raw) >= 32:
        candidate = Web3.to_checksum_address("0x" + underlying_raw[-20:].hex())
        if int(candidate, 16) != 0:
            underlying = candidate
    result["erc4626_asset"] = underlying

    # These collateral clones implement Wrapped1155-style ERC20 wrappers.
    # Read their factory and ERC1155 token ID, then fingerprint the factory
    # and probe common ERC1155 metadata/custody interfaces.
    factory_raw = _asset_call(w3, token, "factory()", block=block)
    multi_token_raw = _asset_call(w3, token, "multiToken()", block=block)
    token_id_raw = _asset_call(w3, token, "tokenId()", block=block)
    wrapped_multi_token = (
        Web3.to_checksum_address("0x" + multi_token_raw[-20:].hex())
        if multi_token_raw and len(multi_token_raw) >= 32 else None
    )
    wrapped_factory = (
        Web3.to_checksum_address("0x" + factory_raw[-20:].hex())
        if factory_raw and len(factory_raw) >= 32 else None
    )
    wrapped_token_id = (
        int.from_bytes(token_id_raw[-32:], "big")
        if token_id_raw and len(token_id_raw) >= 32 else None
    )
    result["wrapped1155_factory"] = wrapped_factory
    result["wrapped1155_multi_token"] = wrapped_multi_token
    result["wrapped1155_token_id"] = str(wrapped_token_id) if wrapped_token_id is not None else None

    # Wrapped1155Factory derives the clone address from exactly 65 metadata
    # bytes: name[32] + symbol[32] + decimals[1]. These are stored in clone
    # slots 6, 7 and 8, so recover them rather than guessing empty data.
    wrapper_storage = {}
    for slot in (0, 1, 2, 6, 7, 8):
        try:
            wrapper_storage[str(slot)] = bytes(w3.eth.get_storage_at(
                token, slot, block_identifier=block
            )).hex()
        except Exception:
            wrapper_storage[str(slot)] = None
    result["wrapped1155_storage_slots"] = wrapper_storage
    wrapper_data = None
    try:
        if all(wrapper_storage.get(str(slot)) for slot in (6, 7, 8)):
            wrapper_data = (
                bytes.fromhex(wrapper_storage["6"])
                + bytes.fromhex(wrapper_storage["7"])
                + bytes.fromhex(wrapper_storage["8"])[-1:]
            )
    except Exception:
        wrapper_data = None
    result["wrapped1155_factory_data_hex"] = wrapper_data.hex() if wrapper_data else None

    if wrapped_factory and int(wrapped_factory, 16) != 0:
        factory_code = bytes(w3.eth.get_code(wrapped_factory, block_identifier=block))
        factory_diag: dict[str, Any] = {
            "address": wrapped_factory,
            "code_bytes": len(factory_code),
            "code_hash": Web3.keccak(factory_code).hex() if factory_code else None,
            "runtime_code_hex": factory_code.hex() if factory_code else None,
        }
        factory_push20 = []
        factory_push4 = []
        for offset, opcode in enumerate(factory_code[:-20]):
            if opcode == 0x73:
                target = factory_code[offset + 1:offset + 21]
                if len(target) == 20 and int.from_bytes(target, "big") != 0:
                    factory_push20.append(Web3.to_checksum_address("0x" + target.hex()))
        for offset, opcode in enumerate(factory_code[:-4]):
            if opcode == 0x63:
                factory_push4.append("0x" + factory_code[offset + 1:offset + 5].hex())
        factory_diag["push20_targets"] = list(dict.fromkeys(factory_push20))[:12]
        factory_diag["push4_selectors"] = list(dict.fromkeys(factory_push4))
        factory_diag["storage_slots_0_7"] = {}
        for slot in range(8):
            try:
                value = int.from_bytes(bytes(w3.eth.get_storage_at(
                    wrapped_factory, slot, block_identifier=block
                )), "big")
                if value:
                    factory_diag["storage_slots_0_7"][str(slot)] = hex(value)
            except Exception:
                pass

        address_getters = (
            ("owner", "owner()"), ("underlying_token", "underlyingToken()"),
            ("erc1155", "erc1155()"), ("token", "token()"),
            ("asset", "asset()"), ("underlying", "underlying()"),
            ("wrapped_token", "wrappedToken()"), ("nft", "nft()"),
            ("get_underlying_token", "getUnderlyingToken()"),
        )
        for label, signature in address_getters:
            raw = _asset_call(w3, wrapped_factory, signature, block=block)
            factory_diag[label] = (
                Web3.to_checksum_address("0x" + raw[-20:].hex())
                if raw and len(raw) >= 32 else None
            )
        if wrapped_token_id is not None:
            id_word = wrapped_token_id.to_bytes(32, "big")
            uri_raw = _asset_call(w3, wrapped_factory, "uri(uint256)", id_word, block)
            factory_diag["uri_for_token_id"] = _decode_optional_erc20_text(uri_raw) if uri_raw else None
            interface_raw = _asset_call(
                w3, wrapped_factory, "supportsInterface(bytes4)",
                bytes.fromhex("d9b67a26") + bytes(28), block
            )
            factory_diag["supports_erc1155_interface"] = (
                bool(int.from_bytes(interface_raw[-32:], "big"))
                if interface_raw and len(interface_raw) >= 32 else None
            )
            balance_raw = _asset_call(
                w3, wrapped_factory, "balanceOf(address,uint256)",
                bytes(12) + bytes.fromhex(Web3.to_checksum_address(MORPHO)[2:]) + id_word,
                block
            )
            factory_diag["factory_erc1155_balance_of_morpho"] = (
                str(int.from_bytes(balance_raw[-32:], "big"))
                if balance_raw and len(balance_raw) >= 32 else None
            )
            supply_raw = _asset_call(
                w3, wrapped_factory, "totalSupply(uint256)", id_word, block
            )
            factory_diag["erc1155_total_supply_for_id"] = (
                str(int.from_bytes(supply_raw[-32:], "big"))
                if supply_raw and len(supply_raw) >= 32 else None
            )
        result["wrapped1155_factory_diagnostic"] = factory_diag

        if wrapped_multi_token and int(wrapped_multi_token, 16) != 0 and wrapped_token_id is not None:
            multi_code = bytes(w3.eth.get_code(wrapped_multi_token, block_identifier=block))
            multi_diag: dict[str, Any] = {
                "address": wrapped_multi_token,
                "code_bytes": len(multi_code),
                "code_hash": Web3.keccak(multi_code).hex() if multi_code else None,
                "runtime_code_hex": multi_code.hex() if multi_code else None,
            }
            interface_raw = _asset_call(
                w3, wrapped_multi_token, "supportsInterface(bytes4)",
                bytes.fromhex("d9b67a26") + bytes(28), block
            )
            multi_diag["supports_erc1155_interface"] = (
                bool(int.from_bytes(interface_raw[-32:], "big"))
                if interface_raw and len(interface_raw) >= 32 else None
            )
            uri_raw = _asset_call(
                w3, wrapped_multi_token, "uri(uint256)",
                wrapped_token_id.to_bytes(32, "big"), block
            )
            multi_diag["uri_for_token_id"] = _decode_optional_erc20_text(uri_raw) if uri_raw else None
            for label, account in (("factory", wrapped_factory), ("morpho", MORPHO)):
                balance_raw = _asset_call(
                    w3, wrapped_multi_token, "balanceOf(address,uint256)",
                    bytes(12) + bytes.fromhex(Web3.to_checksum_address(account)[2:])
                    + wrapped_token_id.to_bytes(32, "big"), block
                )
                multi_diag[label + "_erc1155_balance"] = (
                    str(int.from_bytes(balance_raw[-32:], "big"))
                    if balance_raw and len(balance_raw) >= 32 else None
                )
            multi_supply_raw = _asset_call(
                w3, wrapped_multi_token, "totalSupply(uint256)",
                wrapped_token_id.to_bytes(32, "big"), block
            )
            multi_diag["erc1155_total_supply_for_id"] = (
                str(int.from_bytes(multi_supply_raw[-32:], "big"))
                if multi_supply_raw and len(multi_supply_raw) >= 32 else None
            )
            result["wrapped1155_multi_token_diagnostic"] = multi_diag

            # If the backing ERC1155 is Polymarket CTF, identify the market,
            # check its on-chain payout vector, and measure live CLOB exit depth.
            polymarket_ctf = "0x4d97dcd97ec945f40cf65f87097ace5ea0476045"
            if wrapped_multi_token.lower() == polymarket_ctf:
                poly_diag: dict[str, Any] = {
                    "classification": "polymarket_conditional_tokens",
                    "multi_token_address": wrapped_multi_token,
                    "factory_address": wrapped_factory,
                    "token_id": str(wrapped_token_id),
                }
                try:
                    gamma_response = requests.get(
                        "https://gamma-api.polymarket.com/markets/keyset",
                        params={
                            "clob_token_ids": str(wrapped_token_id),
                            "closed": "any", "limit": 5,
                        },
                        timeout=(3, 8),
                    )
                    gamma_response.raise_for_status()
                    gamma_payload = gamma_response.json()
                    market_list = gamma_payload.get("markets", []) if isinstance(gamma_payload, dict) else gamma_payload
                    market = market_list[0] if market_list else None
                    if market:
                        def _poly_list(value):
                            if isinstance(value, list):
                                return value
                            if isinstance(value, str):
                                try:
                                    parsed = json.loads(value)
                                    return parsed if isinstance(parsed, list) else []
                                except Exception:
                                    return []
                            return []
                        clob_ids = [str(value) for value in _poly_list(market.get("clobTokenIds"))]
                        outcomes = _poly_list(market.get("outcomes"))
                        outcome_prices = _poly_list(market.get("outcomePrices"))
                        token_index = clob_ids.index(str(wrapped_token_id)) if str(wrapped_token_id) in clob_ids else None
                        poly_diag.update({
                            "market_id": market.get("id"),
                            "question": market.get("question"),
                            "slug": market.get("slug"),
                            "condition_id": market.get("conditionId") or market.get("condition_id"),
                            "closed": market.get("closed"),
                            "active": market.get("active"),
                            "end_date": market.get("endDate") or market.get("end_date"),
                            "outcomes": outcomes,
                            "outcome_prices": outcome_prices,
                            "clob_token_ids": clob_ids,
                            "outcome_index": token_index,
                            "outcome": outcomes[token_index] if token_index is not None and token_index < len(outcomes) else None,
                            "gamma_outcome_price": outcome_prices[token_index] if token_index is not None and token_index < len(outcome_prices) else None,
                            "gamma_status": "matched",
                        })
                        condition_id = poly_diag.get("condition_id")
                        if isinstance(condition_id, str) and condition_id.startswith("0x") and len(condition_id) == 66:
                            condition_bytes = bytes.fromhex(condition_id[2:])
                            denominator_raw = _asset_call(
                                w3, wrapped_multi_token, "payoutDenominator(bytes32)",
                                condition_bytes, block
                            )
                            denominator = (
                                int.from_bytes(denominator_raw[-32:], "big")
                                if denominator_raw and len(denominator_raw) >= 32 else None
                            )
                            poly_diag["payout_denominator"] = str(denominator) if denominator is not None else None
                            numerator = None
                            if token_index is not None:
                                numerator_raw = _asset_call(
                                    w3, wrapped_multi_token, "payoutNumerators(bytes32,uint256)",
                                    condition_bytes + token_index.to_bytes(32, "big"), block
                                )
                                numerator = (
                                    int.from_bytes(numerator_raw[-32:], "big")
                                    if numerator_raw and len(numerator_raw) >= 32 else None
                                )
                            poly_diag["payout_numerator_for_outcome"] = str(numerator) if numerator is not None else None
                            poly_diag["condition_resolved"] = bool(denominator) if denominator is not None else None
                            if denominator and numerator is not None:
                                poly_diag["redemption_fraction"] = numerator / denominator
                                poly_diag["full_supply_redemption_usdc"] = (
                                    float(result.get("total_supply") or 0) / 1_000_000
                                    * numerator / denominator
                                )
                    else:
                        poly_diag["gamma_status"] = "no_market_match"
                except Exception as gamma_exc:
                    poly_diag["gamma_status"] = "lookup_failed"
                    poly_diag["gamma_error"] = type(gamma_exc).__name__

                try:
                    book_response = requests.get(
                        "https://clob.polymarket.com/book",
                        params={"token_id": str(wrapped_token_id)},
                        timeout=(3, 8),
                    )
                    book_response.raise_for_status()
                    book = book_response.json()
                    bids = sorted(
                        ({"price": float(level["price"]), "size": float(level["size"])}
                         for level in book.get("bids", []) if level.get("price") and level.get("size")),
                        key=lambda level: level["price"], reverse=True
                    )
                    asks = sorted(
                        ({"price": float(level["price"]), "size": float(level["size"])}
                         for level in book.get("asks", []) if level.get("price") and level.get("size")),
                        key=lambda level: level["price"]
                    )
                    shares = float(result.get("total_supply") or 0) / 1_000_000
                    remaining = shares
                    proceeds = 0.0
                    filled = 0.0
                    for level in bids:
                        take = min(remaining, level["size"])
                        proceeds += take * level["price"]
                        filled += take
                        remaining -= take
                        if remaining <= 0:
                            break
                    poly_diag["clob_best_bid"] = bids[0]["price"] if bids else None
                    poly_diag["clob_best_ask"] = asks[0]["price"] if asks else None
                    poly_diag["clob_bid_levels_detail"] = bids[:80]
                    poly_diag["clob_ask_levels_detail"] = asks[:80]
                    poly_diag["clob_bid_levels"] = len(bids)
                    poly_diag["clob_ask_levels"] = len(asks)
                    poly_diag["clob_full_supply_fillable_shares"] = filled
                    poly_diag["clob_full_supply_fill_fraction"] = filled / shares if shares else None
                    poly_diag["clob_full_supply_gross_proceeds_usdc"] = proceeds
                    poly_diag["clob_remaining_unfilled_shares"] = remaining
                    poly_diag["clob_status"] = "quoted"
                except Exception as book_exc:
                    poly_diag["clob_status"] = "lookup_failed"
                    poly_diag["clob_error"] = type(book_exc).__name__
                result["polymarket_exit_diagnostic"] = poly_diag
            else:
                result["polymarket_exit_diagnostic"] = {
                    "classification": "not_polymarket_ctf",
                    "multi_token_address": wrapped_multi_token,
                }

            # Verify the factory resolves these exact wrapper parameters before
            # simulating burn + ERC1155 transfer. This avoids guessing metadata.
            result["wrapped1155_factory_resolves_clone"] = None
            if wrapper_data:
                try:
                    get_wrapped_selector = Web3.keccak(
                        text="getWrapped1155(address,uint256,bytes)"
                    )[:4]
                    get_wrapped_args = (
                        bytes(12) + bytes.fromhex(wrapped_multi_token[2:])
                        + wrapped_token_id.to_bytes(32, "big")
                        + (96).to_bytes(32, "big")
                        + len(wrapper_data).to_bytes(32, "big")
                        + wrapper_data + bytes((-len(wrapper_data)) % 32)
                    )
                    resolved_raw = _asset_call(
                        w3, wrapped_factory, "getWrapped1155(address,uint256,bytes)",
                        get_wrapped_args, block
                    )
                    resolved_wrapper = (
                        Web3.to_checksum_address("0x" + resolved_raw[-20:].hex())
                        if resolved_raw and len(resolved_raw) >= 32 else None
                    )
                    result["wrapped1155_factory_resolves_clone"] = (
                        resolved_wrapper.lower() == token.lower()
                        if resolved_wrapper else None
                    )
                    result["wrapped1155_factory_resolved_address"] = resolved_wrapper
                except Exception as resolve_exc:
                    result["wrapped1155_factory_resolve_error"] = type(resolve_exc).__name__

            # Simulate unwrap from Morpho's current wrapper-token balance. eth_call
            # executes the complete factory burn + ERC1155 transfer without persisting it.
            try:
                if not wrapper_data:
                    raise RuntimeError("Wrapped1155 metadata bytes unavailable")
                unwrap_selector = Web3.keccak(
                    text="unwrap(address,uint256,uint256,address,bytes)"
                )[:4]
                unwrap_args = (
                    bytes(12) + bytes.fromhex(wrapped_multi_token[2:])
                    + wrapped_token_id.to_bytes(32, "big")
                    + (1).to_bytes(32, "big")
                    + bytes(12) + bytes.fromhex("000000000000000000000000000000000000dEaD")
                    + (160).to_bytes(32, "big")
                    + len(wrapper_data).to_bytes(32, "big")
                    + wrapper_data + bytes((-len(wrapper_data)) % 32)
                )
                w3.eth.call(
                    {"from": Web3.to_checksum_address(MORPHO),
                     "to": wrapped_factory,
                     "data": unwrap_selector + unwrap_args,
                     "gas": 600000},
                    block_identifier=block,
                )
                result["wrapped1155_unwrap_dry_run"] = "success"
            except Exception as unwrap_exc:
                result["wrapped1155_unwrap_dry_run"] = "reverted"
                result["wrapped1155_unwrap_error_type"] = type(unwrap_exc).__name__
                result["wrapped1155_unwrap_error"] = redact_secrets(unwrap_exc)[:240]
        else:
            result["wrapped1155_multi_token_diagnostic"] = None
            result["wrapped1155_unwrap_dry_run"] = "missing_factory_or_multitoken_metadata"
    else:
        result["wrapped1155_factory_diagnostic"] = None
        result["wrapped1155_multi_token_diagnostic"] = None
        result["wrapped1155_unwrap_dry_run"] = "missing_factory_or_multitoken_metadata"

    # Check the custody contract's balance and dry-run a one-unit transfer
    # from Morpho to a burn address. eth_call is non-persistent: it cannot move
    # the collateral, but can reveal transfer restrictions on the actual sender.
    try:
        morpho_address = Web3.to_checksum_address(str(MORPHO))
        balance_raw = _asset_call(
            w3, token, "balanceOf(address)",
            bytes(12) + bytes.fromhex(morpho_address[2:]), block
        )
        if balance_raw is None or len(balance_raw) < 32:
            raise RuntimeError("balanceOf(Morpho) returned no uint256")
        morpho_balance = int.from_bytes(balance_raw[-32:], "big")
        result["morpho_custody_balance_raw"] = str(morpho_balance)
        if morpho_balance > 0:
            transfer_data = (
                Web3.keccak(text="transfer(address,uint256)")[:4]
                + bytes(12) + bytes.fromhex("000000000000000000000000000000000000dEaD")
                + (1).to_bytes(32, "big")
            )
            try:
                transfer_result = bytes(w3.eth.call(
                    {"from": MORPHO, "to": token, "data": transfer_data, "gas": 200000},
                    block_identifier=block,
                ))
                if not transfer_result or int.from_bytes(transfer_result[-32:], "big") != 0:
                    result["morpho_transfer_dry_run"] = "success"
                else:
                    result["morpho_transfer_dry_run"] = "returned_false"
            except Exception as transfer_exc:
                result["morpho_transfer_dry_run"] = "reverted"
                result["morpho_transfer_revert_type"] = type(transfer_exc).__name__
        else:
            result["morpho_transfer_dry_run"] = "skipped_zero_morpho_balance"
    except Exception as balance_exc:
        result["morpho_custody_balance_raw"] = None
        result["morpho_transfer_dry_run"] = "check_failed"
        result["morpho_transfer_error"] = type(balance_exc).__name__
        result["morpho_transfer_error_message"] = redact_secrets(balance_exc)[:240]
    for label, signature in (("preview_redeem_raw", "previewRedeem(uint256)"),
                             ("convert_to_assets_raw", "convertToAssets(uint256)")):
        raw = _asset_call(w3, token, signature, amount_word, block)
        result[label] = str(int.from_bytes(raw[-32:], "big")) if raw and len(raw) >= 32 else None

    if underlying:
        underlying_code = bytes(w3.eth.get_code(underlying, block_identifier=block))
        result["underlying_code_bytes"] = len(underlying_code)
        result["underlying_code_hash"] = Web3.keccak(underlying_code).hex() if underlying_code else None
        for label, signature in (("underlying_name", "name()"), ("underlying_symbol", "symbol()"),
                                 ("underlying_decimals", "decimals()")):
            raw = _asset_call(w3, underlying, signature, block=block)
            if raw is None:
                result[label] = None
            elif label.endswith(("name", "symbol")):
                result[label] = _decode_optional_erc20_text(raw)
            else:
                result[label] = int.from_bytes(raw[-32:], "big") if len(raw) >= 32 else None

    # DEX Screener is discovery evidence only; on-chain quotes/simulation remain authoritative.
    try:
        response = requests.get(
            "https://api.dexscreener.com/token-pairs/v1/polygon/" + token,
            timeout=(3, 7), headers={"User-Agent": "KRATOS/1.0"}
        )
        response.raise_for_status()
        pairs = response.json()
        if not isinstance(pairs, list):
            pairs = []
        normalized = []
        for pair in pairs:
            if not isinstance(pair, dict) or str(pair.get("chainId", "")).lower() != "polygon":
                continue
            base = pair.get("baseToken") or {}
            quote = pair.get("quoteToken") or {}
            if token.lower() not in (str(base.get("address", "")).lower(), str(quote.get("address", "")).lower()):
                continue
            liquidity = (pair.get("liquidity") or {}).get("usd")
            normalized.append({
                "dex": pair.get("dexId"),
                "pair_address": pair.get("pairAddress"),
                "base_symbol": base.get("symbol"),
                "quote_symbol": quote.get("symbol"),
                "liquidity_usd": liquidity,
                "volume_24h_usd": (pair.get("volume") or {}).get("h24"),
                "price_usd": pair.get("priceUsd"),
                "pair_url": pair.get("url"),
            })
        normalized.sort(key=lambda x: float(x.get("liquidity_usd") or 0), reverse=True)
        result["dexscreener_pair_count"] = len(normalized)
        result["dexscreener_top_pairs"] = normalized[:8]
        result["dexscreener_status"] = "indexed" if normalized else "no_polygon_pairs_indexed"
    except Exception as exc:
        result["dexscreener_status"] = "lookup_failed"
        result["dexscreener_error"] = type(exc).__name__

    if underlying:
        result["classification"] = "erc4626_like_wrapper_candidate"
    elif result.get("symbol") or result.get("name"):
        result["classification"] = "metadata_bearing_erc20"
    else:
        result["classification"] = "nonstandard_or_metadata_free_erc20"
    return result



def _inspect_oracle_contract(w3, address: str, block: int) -> dict[str, Any]:
    """Fingerprint the exact Morpho oracle contract and any Chainlink-style source."""
    oracle = Web3.to_checksum_address(address)
    code = bytes(w3.eth.get_code(oracle, block_identifier=block))
    result: dict[str, Any] = {
        "address": oracle, "block_number": int(block),
        "contract_code_bytes": len(code),
        "code_hash": Web3.keccak(code).hex() if code else None,
        "runtime_code_hex": code.hex() if code else None,
        "has_code": bool(code),
    }
    if not code:
        result["classification"] = "no_oracle_code"
        return result

    for label, signature in (
        ("price_raw", "price()"), ("decimals", "decimals()"),
        ("description", "description()"), ("latest_answer", "latestAnswer()"),
        ("owner", "owner()"), ("admin", "admin()"), ("get_owner", "getOwner()"),
        ("updater", "updater()"), ("authorized_updater", "authorizedUpdater()"),
        ("price_updater", "priceUpdater()"), ("operator", "operator()"),
        ("last_update", "lastUpdate()"), ("get_last_update", "getLastUpdate()"),
        ("aggregator", "aggregator()"), ("base", "base()"), ("quote", "quote()"),
        ("base_feed_1", "BASE_FEED_1()"), ("base_feed_2", "BASE_FEED_2()"),
        ("quote_feed_1", "QUOTE_FEED_1()"), ("quote_feed_2", "QUOTE_FEED_2()"),
        ("base_vault", "BASE_VAULT()"), ("quote_vault", "QUOTE_VAULT()"),
        ("base_vault_conversion_sample", "BASE_VAULT_CONVERSION_SAMPLE()"),
        ("quote_vault_conversion_sample", "QUOTE_VAULT_CONVERSION_SAMPLE()"),
        ("scale_factor", "SCALE_FACTOR()"),
    ):
        raw = _asset_call(w3, oracle, signature, block=block)
        if raw is None:
            result[label] = None
        elif label == "description":
            result[label] = _decode_optional_erc20_text(raw)
        elif label in ("aggregator", "base", "quote", "owner", "admin", "get_owner",
                       "updater", "authorized_updater", "price_updater", "operator",
                       "base_feed_1", "base_feed_2", "quote_feed_1", "quote_feed_2",
                       "base_vault", "quote_vault"):
            result[label] = Web3.to_checksum_address("0x" + raw[-20:].hex()) if len(raw) >= 32 else None
        else:
            result[label] = str(int.from_bytes(raw[-32:], "big")) if len(raw) >= 32 else None

    # MorphoChainlinkOracleV2 exposes immutable feed/vault addresses. Inspect
    # each nonzero feed and vault so fixed 1:1 assumptions are distinguishable
    # from live Chainlink inputs and ERC4626 conversion legs.
    feed_results = {}
    for label in ("base_feed_1", "base_feed_2", "quote_feed_1", "quote_feed_2"):
        feed = result.get(label)
        if feed and int(feed, 16) != 0:
            feed_data = {"address": feed}
            for field, signature in (("description", "description()"), ("decimals", "decimals()")):
                raw = _asset_call(w3, feed, signature, block=block)
                feed_data[field] = (
                    _decode_optional_erc20_text(raw) if field == "description"
                    else int.from_bytes(raw[-32:], "big") if raw and len(raw) >= 32 else None
                )
            raw = _asset_call(w3, feed, "latestRoundData()", block=block)
            if raw and len(raw) >= 160:
                words = [int.from_bytes(raw[i:i+32], "big") for i in range(0, 160, 32)]
                answer = words[1] if words[1] < 2**255 else words[1] - 2**256
                feed_data["latest_round_data"] = {
                    "round_id": str(words[0]), "answer": str(answer),
                    "started_at": words[2], "updated_at": words[3],
                    "answered_in_round": str(words[4]),
                }
            else:
                feed_data["latest_round_data"] = None
            feed_results[label] = feed_data
    result["chainlink_feeds"] = feed_results

    vault_results = {}
    for label in ("base_vault", "quote_vault"):
        vault = result.get(label)
        if vault and int(vault, 16) != 0:
            sample_label = label + "_conversion_sample"
            sample = int(result.get(sample_label) or "0")
            vault_data = {"address": vault, "conversion_sample": str(sample)}
            for field, signature, args in (
                ("asset", "asset()", b""),
                ("preview_redeem_raw", "previewRedeem(uint256)", sample.to_bytes(32, "big")),
                ("convert_to_assets_raw", "convertToAssets(uint256)", sample.to_bytes(32, "big")),
                ("morpho_max_redeem_raw", "maxRedeem(address)", bytes.fromhex(
                    MORPHO.removeprefix("0x")
                ).rjust(32, bytes(1))),
            ):
                raw = _asset_call(w3, vault, signature, args, block)
                if field == "asset":
                    vault_data[field] = Web3.to_checksum_address("0x" + raw[-20:].hex()) if raw and len(raw) >= 32 else None
                else:
                    vault_data[field] = str(int.from_bytes(raw[-32:], "big")) if raw and len(raw) >= 32 else None
            balance_raw = _asset_call(
                w3, vault, "balanceOf(address)",
                bytes.fromhex(MORPHO.removeprefix("0x")).rjust(32, bytes(1)), block
            )
            vault_data["morpho_share_balance_raw"] = (
                str(int.from_bytes(balance_raw[-32:], "big")) if balance_raw and len(balance_raw) >= 32 else None
            )
            vault_results[label] = vault_data
    result["oracle_vaults"] = vault_results

    try:
        price_word = int(result.get("price_raw") or "0").to_bytes(32, "big").hex()
        result["price_embedded_in_runtime_bytecode"] = bool(price_word.strip("0") and price_word in code.hex())
    except Exception:
        result["price_embedded_in_runtime_bytecode"] = None
    push4_selectors = []
    for offset, opcode in enumerate(code[:-4]):
        if opcode == 0x63:
            push4_selectors.append("0x" + code[offset + 1:offset + 5].hex())
    result["push4_selectors"] = list(dict.fromkeys(push4_selectors))
    known_setter_selectors = {
        "setPrice(uint256)": Web3.keccak(text="setPrice(uint256)")[:4].hex(),
        "updatePrice(uint256)": Web3.keccak(text="updatePrice(uint256)")[:4].hex(),
        "setOraclePrice(uint256)": Web3.keccak(text="setOraclePrice(uint256)")[:4].hex(),
    }
    result["known_price_setter_selectors_present"] = [
        signature for signature, selector in known_setter_selectors.items()
        if "0x" + selector in result["push4_selectors"]
    ]

    oracle_push20_targets = []
    for offset, opcode in enumerate(code[:-20]):
        if opcode == 0x73:
            target = code[offset + 1:offset + 21]
            if len(target) == 20 and int.from_bytes(target, "big") != 0:
                oracle_push20_targets.append(Web3.to_checksum_address("0x" + target.hex()))
    result["push20_targets"] = list(dict.fromkeys(oracle_push20_targets))[:12]
    for owner_label in ("owner", "admin", "get_owner", "updater", "authorized_updater",
                        "price_updater", "operator"):
        owner_address = result.get(owner_label)
        if owner_address and int(owner_address, 16) != 0:
            try:
                owner_code = bytes(w3.eth.get_code(owner_address, block_identifier=block))
                result[owner_label + "_code_bytes"] = len(owner_code)
                result[owner_label + "_code_hash"] = (
                    Web3.keccak(owner_code).hex() if owner_code else None
                )
            except Exception:
                result[owner_label + "_code_bytes"] = None
                result[owner_label + "_code_hash"] = None
    storage_words = {}
    for slot in range(8):
        try:
            value = int.from_bytes(bytes(w3.eth.get_storage_at(oracle, slot, block_identifier=block)), "big")
            if value:
                storage_words[str(slot)] = hex(value)
        except Exception:
            pass
    result["nonzero_storage_slots_0_7"] = storage_words

    round_raw = _asset_call(w3, oracle, "latestRoundData()", block=block)
    if round_raw and len(round_raw) >= 160:
        words = [int.from_bytes(round_raw[i:i+32], "big") for i in range(0, 160, 32)]
        answer = words[1] if words[1] < 2**255 else words[1] - 2**256
        result["latest_round_data"] = {
            "round_id": str(words[0]), "answer": str(answer),
            "started_at": words[2], "updated_at": words[3],
            "answered_in_round": str(words[4]),
        }
    else:
        result["latest_round_data"] = None

    implementation_slot = int("360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc", 16)
    try:
        raw = bytes(w3.eth.get_storage_at(oracle, implementation_slot, block_identifier=block))
        value = int.from_bytes(raw, "big") & ((1 << 160) - 1)
        result["eip1967_implementation"] = (
            Web3.to_checksum_address("0x" + value.to_bytes(20, "big").hex()) if value else None
        )
    except Exception:
        result["eip1967_implementation"] = None

    expected_getters = (
        "base_feed_1", "base_feed_2", "quote_feed_1", "quote_feed_2",
        "base_vault", "quote_vault", "base_vault_conversion_sample",
        "quote_vault_conversion_sample", "scale_factor",
    )
    if all(result.get(key) is not None for key in expected_getters):
        result["classification"] = "morpho_chainlink_oracle_v2"
    elif result.get("latest_round_data"):
        result["classification"] = "chainlink_aggregator_like"
    elif result.get("aggregator"):
        result["classification"] = "aggregator_wrapper_candidate"
    else:
        result["classification"] = "custom_morpho_oracle_or_unknown"
    return result



def _inspect_historical_liquidations(w3, store, block: int) -> list[dict[str, Any]]:
    """Read prior liquidations in the four target markets to recover real routes."""
    try:
        with store.connect() as conn:
            rows = conn.execute("""
                SELECT DISTINCT ON (tx_hash)
                    tx_hash,market_id,event_created_at,borrower_address,
                    event_data->>'caller_address' AS liquidator_address,
                    event_data->>'repaid_assets' AS repaid_assets,
                    event_data->>'seized_assets' AS seized_assets,
                    event_data->>'bad_debt_assets' AS bad_debt_assets
                FROM morpho_market_events
                WHERE event_type='liquidate' AND lower(market_id)=ANY(%s)
                ORDER BY tx_hash,event_created_at DESC
                LIMIT 16
            """, (list(FORENSIC_TARGET_MARKET_IDS),)).fetchall()
    except Exception as exc:
        return [{"status": "event_query_failed", "error": type(exc).__name__}]

    try:
        with store.connect() as conn:
            market_rows = conn.execute("""
                SELECT market_id,oracle_address,collateral_token
                FROM morpho_market_inventory
                WHERE chain_id=137 AND lower(market_id)=ANY(%s)
            """, (list(FORENSIC_TARGET_MARKET_IDS),)).fetchall()
        market_metadata = {
            str(row[0]).lower(): {
                "oracle": str(row[1]), "collateral_token": str(row[2])
            } for row in market_rows
        }
    except Exception:
        market_metadata = {}

    transfer_topic = bytes(Web3.keccak(text="Transfer(address,address,uint256)"))
    transfer_single_topic = bytes(Web3.keccak(text="TransferSingle(address,address,address,uint256,uint256)"))
    transfer_batch_topic = bytes(Web3.keccak(text="TransferBatch(address,address,address,uint256[],uint256[])"))
    target_tokens = set(FORENSIC_TARGET_COLLATERALS)
    debt_tokens = {
        "0x2791bca1f2de4661ed88a30c99a7a9449aa84174",  # Polygon USDC.e
        "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",  # native USDC
    }
    results = []
    seen = set()
    for row in rows:
        tx_hash = str(row[0] or "")
        if not tx_hash or tx_hash.lower() in seen:
            continue
        seen.add(tx_hash.lower())
        item: dict[str, Any] = {
            "tx_hash": tx_hash, "market_id": str(row[1]).lower(),
            "event_timestamp": int(row[2]) if row[2] else None,
            "borrower": row[3], "liquidator": row[4],
            "repaid_assets_raw": row[5], "seized_assets_raw": row[6],
            "bad_debt_assets_raw": row[7],
        }
        try:
            tx = w3.eth.get_transaction(tx_hash)
            receipt = w3.eth.get_transaction_receipt(tx_hash)
            tx_block = int(tx["blockNumber"])
            market_meta = market_metadata.get(item["market_id"], {})
            oracle_address = market_meta.get("oracle")
            collateral_address = market_meta.get("collateral_token")
            if oracle_address:
                historical_price_raw = _asset_call(
                    w3, oracle_address, "price()", block=tx_block
                )
                current_price_raw = _asset_call(
                    w3, oracle_address, "price()", block=block
                )
                item["oracle_address"] = oracle_address
                item["oracle_price_at_liquidation_raw"] = (
                    str(int.from_bytes(historical_price_raw[-32:], "big"))
                    if historical_price_raw and len(historical_price_raw) >= 32 else None
                )
                item["oracle_price_current_raw"] = (
                    str(int.from_bytes(current_price_raw[-32:], "big"))
                    if current_price_raw and len(current_price_raw) >= 32 else None
                )
            if collateral_address:
                item["collateral_token"] = collateral_address
                factory_raw = _asset_call(w3, collateral_address, "factory()", block=tx_block)
                token_id_raw = _asset_call(w3, collateral_address, "tokenId()", block=tx_block)
                item["wrapped1155_factory_at_liquidation"] = (
                    Web3.to_checksum_address("0x" + factory_raw[-20:].hex())
                    if factory_raw and len(factory_raw) >= 32 else None
                )
                item["wrapped1155_token_id_at_liquidation"] = (
                    str(int.from_bytes(token_id_raw[-32:], "big"))
                    if token_id_raw and len(token_id_raw) >= 32 else None
                )
                for label, query_block in (("at_liquidation", tx_block), ("current", block)):
                    supply_raw = _asset_call(w3, collateral_address, "totalSupply()", block=query_block)
                    balance_raw = _asset_call(
                        w3, collateral_address, "balanceOf(address)",
                        bytes(12) + bytes.fromhex(Web3.to_checksum_address(MORPHO)[2:]),
                        query_block
                    )
                    item["collateral_total_supply_" + label] = (
                        str(int.from_bytes(supply_raw[-32:], "big"))
                        if supply_raw and len(supply_raw) >= 32 else None
                    )
                    item["morpho_collateral_balance_" + label] = (
                        str(int.from_bytes(balance_raw[-32:], "big"))
                        if balance_raw and len(balance_raw) >= 32 else None
                    )
            tx_to = tx.get("to")
            tx_from = tx.get("from")
            tx_input = bytes(tx.get("input") or b"")
            item.update({
                "tx_from": tx_from, "tx_to": tx_to,
                "tx_input_selector": "0x" + tx_input[:4].hex() if len(tx_input) >= 4 else None,
                "tx_input_hex": "0x" + tx_input.hex()[:8192],
                "tx_block": tx_block,
                "tx_value_wei": str(int(tx.get("value") or 0)),
                "tx_gas_limit": int(tx.get("gas") or 0),
                "tx_gas_price_wei": str(int(tx.get("gasPrice") or tx.get("maxFeePerGas") or 0)),
                "receipt_status": int(receipt.get("status", 0)),
                "gas_used": int(receipt.get("gasUsed", 0)),
                "effective_gas_price_wei": str(int(receipt.get("effectiveGasPrice") or 0)),
                "receipt_log_count": len(receipt.get("logs", [])),
            })
            for label, address in (("tx_to", tx_to), ("liquidator", row[4])):
                if not address:
                    continue
                try:
                    code = bytes(w3.eth.get_code(
                        Web3.to_checksum_address(address), block_identifier=tx_block
                    ))
                    item[label + "_code_bytes"] = len(code)
                    item[label + "_code_hash"] = Web3.keccak(code).hex() if code else None
                    if len(code) <= 512:
                        item[label + "_runtime_code_hex"] = code.hex() if code else None
                    def _scan_pushes(runtime: bytes, opcode_wanted: int, width: int) -> list[str]:
                        metadata_marker = bytes.fromhex("a264697066735822")
                        metadata_at = runtime.find(metadata_marker)
                        executable = runtime[:metadata_at] if metadata_at >= 0 else runtime
                        found: list[str] = []
                        pc = 0
                        while pc < len(executable):
                            opcode = executable[pc]
                            pc += 1
                            if opcode == opcode_wanted and pc + width <= len(executable):
                                found.append("0x" + executable[pc:pc + width].hex())
                            if 0x60 <= opcode <= 0x7f:
                                pc += opcode - 0x5f
                        return list(dict.fromkeys(found))

                    push20_targets = _scan_pushes(code, 0x73, 20)
                    push4_selectors = _scan_pushes(code, 0x63, 4)
                    item[label + "_push20_targets"] = [
                        Web3.to_checksum_address(value) for value in push20_targets[:8]
                    ]
                    item[label + "_push4_selectors"] = push4_selectors[:40]

                    implementation = None
                    proxy_type = None
                    implementation_slot = int(
                        "360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc", 16
                    )
                    try:
                        implementation_word = bytes(w3.eth.get_storage_at(
                            Web3.to_checksum_address(address),
                            implementation_slot,
                            block_identifier=tx_block,
                        ))
                        implementation_value = int.from_bytes(implementation_word[-20:], "big")
                        if implementation_value:
                            implementation = Web3.to_checksum_address(
                                "0x" + implementation_value.to_bytes(20, "big").hex()
                            )
                            proxy_type = "eip1967"
                    except Exception:
                        pass

                    minimal_proxy_prefix = bytes.fromhex("363d3d373d3d3d363d73")
                    if implementation is None and code.startswith(minimal_proxy_prefix):
                        target = code[len(minimal_proxy_prefix):len(minimal_proxy_prefix) + 20]
                        if len(target) == 20 and int.from_bytes(target, "big"):
                            implementation = Web3.to_checksum_address("0x" + target.hex())
                            proxy_type = "eip1167"

                    item[label + "_proxy_type"] = proxy_type
                    item[label + "_implementation"] = implementation
                    if implementation:
                        try:
                            implementation_code = bytes(w3.eth.get_code(
                                implementation, block_identifier=tx_block
                            ))
                            item[label + "_implementation_code_bytes"] = len(implementation_code)
                            item[label + "_implementation_code_hash"] = (
                                Web3.keccak(implementation_code).hex() if implementation_code else None
                            )
                            if len(implementation_code) <= 20000:
                                item[label + "_implementation_runtime_code_hex"] = implementation_code.hex()
                            item[label + "_implementation_push4_selectors"] = (
                                _scan_pushes(implementation_code, 0x63, 4)[:80]
                            )
                        except Exception:
                            item[label + "_implementation_code_bytes"] = None
                            item[label + "_implementation_code_hash"] = None
                except Exception:
                    item[label + "_code_bytes"] = None
                    item[label + "_code_hash"] = None

            transfers = []
            for log in receipt.get("logs", []):
                topics = log.get("topics") or []
                if len(topics) < 3 or bytes(topics[0]) != transfer_topic:
                    continue
                token_address = str(log.get("address") or "").lower()
                try:
                    from_address = Web3.to_checksum_address("0x" + bytes(topics[1])[-20:].hex())
                    to_address = Web3.to_checksum_address("0x" + bytes(topics[2])[-20:].hex())
                    amount = int.from_bytes(bytes(log.get("data") or b""), "big")
                except Exception:
                    continue
                transfers.append({
                    "token": token_address, "from": from_address, "to": to_address,
                    "amount_raw": str(amount),
                    "is_target_collateral": token_address in target_tokens,
                    "is_debt_asset": token_address in debt_tokens,
                })
                if len(transfers) >= 40:
                    break
            item["erc20_transfers"] = transfers
            erc1155_transfers = []
            for log in receipt.get("logs", []):
                topics = log.get("topics") or []
                if len(topics) < 4:
                    continue
                topic0 = bytes(topics[0])
                if topic0 not in (transfer_single_topic, transfer_batch_topic):
                    continue
                try:
                    operator = Web3.to_checksum_address("0x" + bytes(topics[1])[-20:].hex())
                    from_address = Web3.to_checksum_address("0x" + bytes(topics[2])[-20:].hex())
                    to_address = Web3.to_checksum_address("0x" + bytes(topics[3])[-20:].hex())
                    data_hex = "0x" + bytes(log.get("data") or b"").hex()
                    entry = {
                        "token": str(log.get("address") or "").lower(),
                        "event": "TransferSingle" if topic0 == transfer_single_topic else "TransferBatch",
                        "operator": operator, "from": from_address, "to": to_address,
                        "data_hex": data_hex[:2048],
                    }
                    if topic0 == transfer_single_topic and len(bytes(log.get("data") or b"")) >= 64:
                        raw_data = bytes(log.get("data"))
                        entry["token_id"] = str(int.from_bytes(raw_data[:32], "big"))
                        entry["amount_raw"] = str(int.from_bytes(raw_data[32:64], "big"))
                    erc1155_transfers.append(entry)
                except Exception:
                    continue
                if len(erc1155_transfers) >= 30:
                    break
            item["erc1155_transfers"] = erc1155_transfers
            item["target_collateral_transfers"] = [
                transfer for transfer in transfers if transfer["is_target_collateral"]
            ]
            item["debt_asset_transfers"] = [
                transfer for transfer in transfers if transfer["is_debt_asset"]
            ]
            item["status"] = "inspected"
        except Exception as exc:
            item["status"] = "transaction_inspection_failed"
            item["error"] = type(exc).__name__
        results.append(item)
    return results



def _polymarket_exit_quote(
    diagnostic: dict[str, Any], seized: int, debt_decimals: int,
    flash_amount: int, slippage_bps: int,
) -> tuple[str, int, int, bytes, list, int, list, dict[str, Any]] | None:
    """Value Wrapped1155 collateral through its real Polymarket CTF exit."""
    if diagnostic.get("classification") != "polymarket_conditional_tokens":
        return None
    condition_resolved = bool(diagnostic.get("condition_resolved"))
    route_tokens = [
        str(diagnostic.get("multi_token_address") or "0x4d97dcd97ec945f40cf65f87097ace5ea0476045"),
    ]
    assessment: dict[str, Any] = {
        "asset_class": "polymarket_conditional_token",
        "condition_id": diagnostic.get("condition_id"),
        "outcome": diagnostic.get("outcome"),
        "outcome_index": diagnostic.get("outcome_index"),
        "condition_resolved": condition_resolved,
        "atomic_exit": False,
    }
    if condition_resolved:
        denominator = int(diagnostic.get("payout_denominator") or 0)
        numerator = int(diagnostic.get("payout_numerator_for_outcome") or 0)
        if denominator <= 0:
            assessment.update({"status": "ctf_resolution_data_invalid", "payout_fraction": None})
            return ("polymarket_ctf_redeem", 0, 0, b"", [], 0, route_tokens, assessment)
        payout_fraction = Decimal(numerator) / Decimal(denominator)
        quoted = int(Decimal(seized) * payout_fraction)
        assessment.update({
            "status": "resolved_losing_outcome" if numerator == 0 else "ctf_redeem_route_found_unverified",
            "payout_numerator": numerator, "payout_denominator": denominator,
            "payout_fraction": str(payout_fraction),
            "estimated_output_raw": str(quoted),
            "estimated_output_usd": str(Decimal(quoted) / Decimal(10**debt_decimals)),
            "atomic_exit": True,
        })
        return ("polymarket_ctf_redeem", quoted, quoted, b"", [], 0, route_tokens, assessment)

    bid_levels = diagnostic.get("clob_bid_levels_detail") or []
    remaining_shares = Decimal(seized) / Decimal(10**debt_decimals)
    requested_shares = remaining_shares
    proceeds_usd = Decimal(0)
    filled_shares = Decimal(0)
    for level in bid_levels:
        try:
            price = Decimal(str(level.get("price")))
            size = Decimal(str(level.get("size")))
        except Exception:
            continue
        if price <= 0 or size <= 0:
            continue
        take = min(remaining_shares, size)
        proceeds_usd += take * price
        filled_shares += take
        remaining_shares -= take
        if remaining_shares <= 0:
            break

    if not bid_levels:
        best_bid = diagnostic.get("clob_best_bid")
        if best_bid is not None:
            proceeds_usd = requested_shares * Decimal(str(best_bid))
            # Without level detail, do not assert depth beyond the known full-supply quote.
            full_fill_fraction = Decimal(str(diagnostic.get("clob_full_supply_fill_fraction") or 0))
            remaining_full_supply = Decimal(str(diagnostic.get("clob_remaining_unfilled_shares") or 0))
            depth_sufficient = full_fill_fraction >= 1 or remaining_full_supply <= Decimal("0.0000001")
            if depth_sufficient:
                filled_shares = requested_shares
                remaining_shares = Decimal(0)
        else:
            depth_sufficient = False
    else:
        depth_sufficient = remaining_shares <= 0

    quoted = int(proceeds_usd * Decimal(10**debt_decimals))
    amount_out_min = quoted * (10_000 - slippage_bps) // 10_000
    gross_recovery_ratio = (
        Decimal(quoted) / Decimal(flash_amount) if flash_amount > 0 else Decimal(0)
    )
    if not depth_sufficient:
        status = "clob_depth_insufficient"
    elif quoted <= flash_amount:
        status = "market_exit_unprofitable"
    else:
        # CLOB matching is operator-driven/off-chain; this is not atomic with Morpho's flashloan.
        status = "clob_exit_positive_non_atomic"
    assessment.update({
        "status": status,
        "clob_best_bid": diagnostic.get("clob_best_bid"),
        "clob_best_ask": diagnostic.get("clob_best_ask"),
        "requested_shares": str(requested_shares),
        "filled_shares": str(filled_shares),
        "remaining_unfilled_shares": str(remaining_shares),
        "depth_sufficient": depth_sufficient,
        "estimated_output_raw": str(quoted),
        "estimated_output_usd": str(proceeds_usd),
        "flash_loan_principal_raw": str(flash_amount),
        "gross_recovery_ratio": str(gross_recovery_ratio),
        "atomic_exit": False,
        "non_atomic_reason": "Polymarket CLOB orders are matched off-chain and settled by the exchange operator",
    })
    return ("polymarket_clob", quoted, amount_out_min, b"", [], 0, route_tokens, assessment)

def _execution_gas_gate(gas_price_wei: int, gas_cap_wei: int | None = None) -> dict[str, Any]:
    # A caller may tighten the cap, but can never raise the shared 300 Gwei limit.
    cap = max_gas_price_wei()
    if gas_cap_wei is not None:
        try:
            supplied_cap = int(gas_cap_wei)
            cap = min(cap, supplied_cap) if supplied_cap > 0 else 0
        except (TypeError, ValueError):
            cap = 0
    price = int(gas_price_wei)
    eligible = price > 0 and cap > 0 and price <= cap
    if price <= 0:
        reason = "live Polygon fee quote is missing or invalid"
    elif cap <= 0:
        reason = "Polygon execution gas-price cap is disabled or invalid"
    elif price > cap:
        reason = "live Polygon gas price exceeds the 300 Gwei execution ceiling"
    else:
        reason = None
    return {
        "eligible": eligible,
        "gas_price_wei": price,
        "gas_price_cap_wei": cap,
        "reason": reason,
        "policy": "max_300_gwei_execution_ceiling; live_net_profitability",
        "research_continues": True,
        "broadcast": False,
    }


def plan_morpho_liquidations(store, run_id: str | None = None, limit: int | None = None) -> dict[str, Any]:
    if os.getenv("ACTIVE_CHAIN", "polygon").lower() != "polygon":
        return {"ok": True, "skipped": True, "reason": "Polygon-only Morpho planner",
                "execution_authorized": False, "broadcast": False}
    with store.connect() as conn:
        conn.execute(DDL)
    w3, rpc_source = connect_polygon_web3(timeout=15, require_code=(MORPHO, QUOTER_V2, MULTICALL3))
    block = int(w3.eth.block_number)
    fee_data = live_polygon_fee_data(w3)
    gas_price = int(fee_data["gas_price_wei"])
    # Research and profitability pricing continue above the cap; execution does not.
    execution_gas_gate = _execution_gas_gate(gas_price)
    execution_gas_eligible = bool(execution_gas_gate["eligible"])
    historical_liquidation_diagnostics = _inspect_historical_liquidations(w3, store, block)
    morpho = w3.eth.contract(address=MORPHO, abi=MORPHO_ABI)
    quoter = w3.eth.contract(address=QUOTER_V2, abi=QUOTER_ABI)
    # Exact gas is estimated from final executor calldata in morpho_execution.py.
    # The planner now attaches a live-fee transaction-cost estimate to every
    # repayment size. Gas units come from the operator's explicit runtime
    # estimate; the gas price and POL/USD and POL/debt-token conversions are
    # fetched live. This remains an estimate until executor calldata passes
    # eth_estimateGas + eth_call in the execution worker.
    configured_gas_units = int(os.getenv("MORPHO_ESTIMATED_GAS_UNITS", "0") or "0")
    gas_margin_bps = max(10_000, min(20_000, int(os.getenv("MORPHO_GAS_ESTIMATE_MARGIN_BPS", "12000"))))
    gas_limit = ((configured_gas_units * gas_margin_bps + 9_999) // 10_000) if configured_gas_units > 0 else None
    gas_native = None
    gas_native_units = None
    slippage_bps = max(10, min(500, int(os.getenv("MORPHO_MAX_SLIPPAGE_BPS", "100"))))
    size_options = tuple(int(x) for x in os.getenv(
        "MORPHO_REPAY_BPS_OPTIONS", "500,1000,2500,5000,7500,10000"
    ).split(",") if x.strip())
    size_options = tuple(x for x in size_options if 100 <= x <= 10_000) or (500,1000,2500,5000,7500,10000)
    # Stale evidence is only a priority hint. Every selected candidate is
    # re-read from Polygon at the current block before it can become a plan.
    select_columns = """c.market_id,c.borrower_address,
        c.evidence->'health'->>'borrowed_assets' AS debt_raw,
        c.evidence->'loan_token'->>'address' AS debt_token,
        c.evidence->'loan_token'->>'decimals' AS debt_decimals,
        c.evidence->'loan_token'->>'symbol' AS debt_symbol,
        c.observed_at,c.planner_checked_at,
        c.evidence->'health'->>'max_borrow_assets' AS max_borrow_raw,
        c.verified_block"""
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(f"""SELECT {select_columns}
          FROM morpho_liquidation_candidates c
          WHERE c.status='unhealthy_candidate' AND c.is_healthy=false
            AND c.observed_at >= now()-interval '7 days'
            AND (c.planner_checked_at IS NULL OR c.planner_checked_at < now()-interval '2 minutes')
            AND NOT EXISTS (
              SELECT 1 FROM morpho_liquidation_plans p
              WHERE p.market_id=c.market_id AND p.borrower_address=c.borrower_address
                AND p.created_at > now() - CASE
                  WHEN p.status IN ('resolved_losing_outcome','ctf_redemption_unprofitable')
                    THEN interval '3650 days'
                  WHEN p.status IN ('market_exit_unprofitable','clob_depth_insufficient')
                    THEN interval '15 minutes'
                  ELSE interval '5 minutes'
                END
            )
          ORDER BY c.planner_checked_at NULLS FIRST,c.observed_at DESC""")
        candidate_pool = cur.fetchall()
        cur.execute(f"""SELECT {select_columns}
          FROM morpho_liquidation_candidates c
          WHERE c.status='unhealthy_candidate' AND c.is_healthy=false
            AND c.observed_at >= now()-interval '7 days'
          ORDER BY c.observed_at DESC""")
        profile_rows = cur.fetchall()

    # Price each distinct debt asset once, then rank borrowers by debt notional
    # in USD. Raw token units are never compared across different assets.
    token_prices: dict[str, Decimal | None] = {}
    token_price_errors: dict[str, str] = {}
    token_metadata: dict[str, dict[str, Any]] = {}
    for row in profile_rows:
        token_address = str(row[3] or "").strip()
        token_symbol = str(row[5] or "").strip()
        try:
            decimals = int(row[4])
        except (TypeError, ValueError):
            continue
        if not token_address or decimals < 0 or decimals > 36:
            continue
        key = token_address.lower()
        if key in token_prices:
            continue
        token_metadata[key] = {"address":token_address,"symbol":token_symbol,"decimals":decimals}
        if token_symbol.lower().startswith("test-"):
            token_prices[key] = None
            token_price_errors[key] = "test-labelled asset"
            continue
        try:
            token_prices[key] = _debt_price_usd(w3, quoter, token_address, decimals)
        except Exception as exc:
            token_prices[key] = None
            token_price_errors[key] = type(exc).__name__

    def row_debt_usd(row):
        try:
            raw = Decimal(str(row[2]))
            decimals = int(row[4])
            token = str(row[3]).lower()
            price = token_prices.get(token)
            if price is None or raw < 0 or decimals < 0 or decimals > 36:
                return None
            return raw / Decimal(10**decimals) * price
        except Exception:
            return None

    priced_profile = []
    token_profile: dict[str, dict[str, Any]] = {}
    unpriced_by_token: dict[str, dict[str, Any]] = {}
    unpriced_profile = 0
    position_profile = []
    for row in profile_rows:
        value = row_debt_usd(row)
        token = str(row[3] or "").lower()
        meta = token_metadata.get(token, {"symbol":str(row[5] or "unknown"),"address":row[3],"decimals":row[4]})
        try:
            decimals = int(row[4])
            raw_debt = Decimal(str(row[2]))
            debt_units = raw_debt / Decimal(10**decimals)
        except Exception:
            debt_units = None
        try:
            max_borrow_units = Decimal(str(row[8])) / Decimal(10**int(row[4]))
        except Exception:
            max_borrow_units = None
        if value is None:
            unpriced_profile += 1
            entry = unpriced_by_token.setdefault(token or "unknown", {
                "symbol":meta.get("symbol") or "unknown","address":meta.get("address"),
                "reason":token_price_errors.get(token,"missing token price or decimals"),
                "positions":0,
            })
            entry["positions"] += 1
            continue
        position_profile.append({
            "market_id":str(row[0]),"borrower":str(row[1]),
            "loan_token_symbol":meta.get("symbol") or "unknown",
            "loan_token_address":meta.get("address"),
            "debt_units":str(debt_units),"debt_usd":str(value),
            "max_borrow_units":None if max_borrow_units is None else str(max_borrow_units),
            "health_deficit_units":None if max_borrow_units is None or debt_units is None else str(max(Decimal(0),debt_units-max_borrow_units)),
            "health_deficit_usd":None if max_borrow_units is None or debt_units is None else str(max(Decimal(0),debt_units-max_borrow_units)*token_prices[token]),
            "observed_at":str(row[6]),
            "verified_block":int(row[9] or 0),
        })
        priced_profile.append(value)
        entry = token_profile.setdefault(token, {
            "symbol":meta.get("symbol") or "unknown","address":meta.get("address"),
            "decimals":meta.get("decimals"),"price_usd":str(token_prices[token]),
            "positions":0,"total_debt_usd":Decimal(0),"max_debt_usd":Decimal(0),
        })
        entry["positions"] += 1
        entry["total_debt_usd"] += value
        entry["max_debt_usd"] = max(entry["max_debt_usd"], value)

    debt_buckets = {
        "<$1":0,"$1-$10":0,"$10-$100":0,"$100-$1k":0,"$1k-$10k":0,">=$10k":0,
        "unpriced":unpriced_profile,
    }
    for value in priced_profile:
        label = "<$1" if value < 1 else "$1-$10" if value < 10 else "$10-$100" if value < 100 else "$100-$1k" if value < 1000 else "$1k-$10k" if value < 10000 else ">=$10k"
        debt_buckets[label] += 1
    sorted_profile = sorted(priced_profile)
    median_debt_usd = None if not sorted_profile else str(
        sorted_profile[len(sorted_profile)//2] if len(sorted_profile)%2 else
        (sorted_profile[len(sorted_profile)//2-1]+sorted_profile[len(sorted_profile)//2])/2
    )
    debt_profile = {
        "positions":len(profile_rows),
        "candidate_age_policy":"up to 7 days; selected candidates are reverified on-chain at the current block before planning",
        "priced_positions":len(priced_profile),
        "unpriced_positions":unpriced_profile,
        "borrowers":len({str(row[1]).lower() for row in profile_rows}),
        "markets":len({str(row[0]).lower() for row in profile_rows}),
        "total_priced_debt_usd":str(sum(priced_profile, Decimal(0))),
        "median_priced_debt_usd":median_debt_usd,
        "max_priced_debt_usd":None if not sorted_profile else str(sorted_profile[-1]),
        "debt_buckets_usd":debt_buckets,
        "by_loan_token":sorted(
            [{**value,"total_debt_usd":str(value["total_debt_usd"]),"max_debt_usd":str(value["max_debt_usd"])}
             for value in token_profile.values()],
            key=lambda item:Decimal(item["total_debt_usd"]),reverse=True
        ),
        "unpriced_by_token":sorted(unpriced_by_token.values(),key=lambda item:item["positions"],reverse=True),
        "largest_debt_positions":sorted(position_profile,key=lambda item:Decimal(item["debt_usd"]),reverse=True)[:25],
        "largest_health_deficits":sorted(
            [item for item in position_profile if item["health_deficit_usd"] is not None],
            key=lambda item:Decimal(item["health_deficit_usd"]),reverse=True
        )[:25],
    }

    ranked_pool = []
    for row in candidate_pool:
        value = row_debt_usd(row)
        # Unpriced/test-labelled positions remain discoverable, but follow
        # positions with a defensible USD debt value in planner priority.
        ranked_pool.append((value if value is not None else Decimal(-1), row))
    ranked_pool.sort(key=lambda item:(item[0],item[1][6]), reverse=True)
    selected = ranked_pool[:max(1, int(limit))] if limit is not None else ranked_pool
    candidates = [(row[0],row[1],None if score < 0 else score) for score,row in selected]
    debt_profile["selected_for_planning"] = len(candidates)
    debt_profile["candidate_pool_size"] = len(candidate_pool)
    debt_profile["candidate_limit"] = limit
    debt_profile["candidate_limit_policy"] = (
        "all_unhealthy_candidates_seen_within_7_days_ranked_by_usd_debt_and_reverified_onchain"
        if limit is None else "top_usd_debt_candidates_seen_within_7_days_reverified_onchain"
    )
    plans = []
    errors = []
    collateral_asset_diagnostics: dict[str, dict[str, Any]] = {}
    oracle_asset_diagnostics: dict[str, dict[str, Any]] = {}
    for raw_market_id, raw_borrower, candidate_priority_usd in candidates:
        market_id = str(raw_market_id).lower()
        borrower = Web3.to_checksum_address(raw_borrower)
        with store.connect() as conn:
            conn.execute("UPDATE morpho_liquidation_candidates SET planner_checked_at=now() WHERE market_id=%s AND borrower_address=%s",
                         (market_id, borrower))
        try:
            market_bytes = bytes.fromhex(market_id.removeprefix("0x"))
            params = tuple(morpho.functions.idToMarketParams(market_bytes).call(block_identifier=block))
            state, accrued_borrow_assets = _accrued_market(w3, morpho, market_bytes, params)
            position = morpho.functions.position(market_bytes, borrower).call(block_identifier=block)
            borrow_shares, collateral = int(position[1]), int(position[2])
            if borrow_shares <= 0 or collateral <= 0 or int(state[3]) <= 0:
                with store.connect() as conn:
                    conn.execute("""UPDATE morpho_liquidation_candidates SET status='no_debt',
                      verified_block=%s,observed_at=now() WHERE market_id=%s AND borrower_address=%s""",
                      (block, market_id, borrower))
                continue
            debt = Web3.to_checksum_address(params[0])
            collateral_token = Web3.to_checksum_address(params[1])
            asset_key = collateral_token.lower()
            if asset_key in FORENSIC_TARGET_COLLATERALS and asset_key not in collateral_asset_diagnostics:
                collateral_asset_diagnostics[asset_key] = _inspect_collateral_asset(
                    w3, collateral_token, collateral, block
                )
            collateral_diagnostic = collateral_asset_diagnostics.get(asset_key)
            oracle = w3.eth.contract(address=Web3.to_checksum_address(params[2]),
                                     abi=[{"type":"function","name":"price","stateMutability":"view",
                                           "inputs":[],"outputs":[{"type":"uint256"}]}])
            oracle_price = int(oracle.functions.price().call(block_identifier=block))
            oracle_key = str(params[2]).lower()
            if oracle_key in FORENSIC_TARGET_ORACLES and oracle_key not in oracle_asset_diagnostics:
                oracle_asset_diagnostics[oracle_key] = _inspect_oracle_contract(
                    w3, str(params[2]), block
                )
            oracle_diagnostic = oracle_asset_diagnostics.get(oracle_key)
            total_borrow_shares = int(state[3])
            current_debt = shares_to_assets_up(borrow_shares, accrued_borrow_assets, total_borrow_shares)
            max_borrow = (collateral * oracle_price // 10**36) * int(params[4]) // 10**18
            if max_borrow >= current_debt:
                with store.connect() as conn:
                    conn.execute("""UPDATE morpho_liquidation_candidates SET status='healthy',
                      is_healthy=true,verified_block=%s,observed_at=now()
                      WHERE market_id=%s AND borrower_address=%s""", (block, market_id, borrower))
                continue
            debt_decimals = _token_decimals(w3, debt)
            debt_usd = _debt_price_usd(w3, quoter, debt, debt_decimals)
            native_usd = _debt_price_usd(w3, quoter, WMATIC, 18)
            gas_cost_usd = None
            gas_cost_debt = None
            gas_path = b""
            gas_fees = []
            gas_quote_gas = None
            gas_route_tokens = []
            lif = liquidation_incentive_factor_wad(int(params[4]))
            market_plans = []
            candidate_route_errors = []
            for repay_bps in size_options:
                repay_shares = max(1, borrow_shares * repay_bps // 10_000)
                repay_shares = min(repay_shares, borrow_shares)
                repay_assets = shares_to_assets_up(repay_shares, accrued_borrow_assets, total_borrow_shares)
                if repay_assets <= 0:
                    continue
                seized = seized_assets_for_repay(repay_assets, lif, oracle_price)
                if seized <= 0 or seized > collateral:
                    continue
                polymarket_exit_assessment = None
                polymarket_diagnostic = (
                    collateral_diagnostic.get("polymarket_exit_diagnostic")
                    if isinstance(collateral_diagnostic, dict) else None
                )
                polymarket_quote = _polymarket_exit_quote(
                    polymarket_diagnostic, seized, debt_decimals,
                    flash_loan_amount(repay_assets), slippage_bps
                ) if isinstance(polymarket_diagnostic, dict) else None
                if polymarket_quote is not None:
                    (route_venue, quoted, amount_out_min, swap_path, route_fees,
                     quote_gas, route_tokens, polymarket_exit_assessment) = polymarket_quote
                else:
                    route_venue = "uniswap_v3"
                    try:
                        quoted, swap_path, route_fees, quote_gas, route_tokens = _best_route_quote(
                            w3, quoter, collateral_token, debt, seized
                        )
                    except Exception as uniswap_exc:
                        try:
                            quoted, swap_path, quote_gas, route_tokens = _best_quickswap_v2_route(
                                w3, collateral_token, debt, seized
                            )
                            route_fees = []
                            route_venue = "quickswap_v2"
                        except Exception as quickswap_exc:
                            route_error = {
                                "market_id": market_id, "borrower": borrower,
                                "stage": "route_quote", "repay_bps": repay_bps,
                                "error": type(quickswap_exc).__name__,
                                "message": (
                                    "Uniswap V3: " + redact_secrets(uniswap_exc)[:120] +
                                    "; QuickSwap V2: " + redact_secrets(quickswap_exc)[:120]
                                ),
                            }
                            candidate_route_errors.append(route_error)
                            errors.append(route_error)
                            continue
                    amount_out_min = quoted * (10_000 - slippage_bps) // 10_000
                flash_amount = flash_loan_amount(repay_assets)
                gross_token = amount_out_min - flash_amount
                gross_usd = Decimal(gross_token) / Decimal(10**debt_decimals) * debt_usd
                gas_cost_usd = None
                gas_cost_debt = None
                gas_cost_native = None
                net_usd = None
                gas_cost_error = None
                if gas_limit is not None and gas_price > 0:
                    gas_cost_native = int(gas_limit) * gas_price
                    gas_cost_usd = (Decimal(gas_cost_native) / Decimal(10**18)) * native_usd
                    try:
                        if debt.lower() == WMATIC.lower():
                            gas_cost_debt = gas_cost_native
                        else:
                            gas_cost_debt, _gas_path, _gas_fees, _gas_quote_gas, _gas_tokens = _best_route_quote(
                                w3, quoter, WMATIC, debt, gas_cost_native, allow_three_hop=False
                            )
                            gas_cost_debt = (int(gas_cost_debt) * 10_000 + (10_000 - slippage_bps) - 1) // (10_000 - slippage_bps)
                        net_token = gross_token - int(gas_cost_debt)
                        net_usd = Decimal(net_token) / Decimal(10**debt_decimals) * debt_usd
                    except Exception as gas_exc:
                        gas_cost_error = type(gas_exc).__name__
                repay_cost_usd = Decimal(flash_amount) / Decimal(10**debt_decimals) * debt_usd
                all_in_transaction_cost_usd = (
                    repay_cost_usd + gas_cost_usd if gas_cost_usd is not None else None
                )
                if polymarket_exit_assessment is not None:
                    exit_status = polymarket_exit_assessment.get("status")
                    if exit_status in (
                        "resolved_losing_outcome", "market_exit_unprofitable",
                        "clob_depth_insufficient", "clob_exit_positive_non_atomic",
                        "ctf_resolution_data_invalid",
                    ):
                        status = exit_status
                    elif exit_status == "ctf_redeem_route_found_unverified":
                        status = (
                            "ctf_redeem_route_found_unverified"
                            if gross_token > 0 else "ctf_redemption_unprofitable"
                        )
                    else:
                        status = "polymarket_exit_unverified"
                elif gross_token <= 0:
                    status = "gross_unprofitable_estimate"
                elif route_venue == "quickswap_v2":
                    # QuickSwap V2 is quote-discovered only until the dedicated
                    # multi-router executor and fork simulation are deployed.
                    # Never let its packed address path enter the Uniswap V3 executor.
                    status = "alternate_route_found_unverified"
                elif gas_limit is None:
                    status = "gas_estimate_unavailable"
                elif gas_cost_error or gas_cost_debt is None:
                    status = "gas_conversion_unavailable"
                elif net_usd is None or net_usd <= 0:
                    status = "net_unprofitable_estimate"
                else:
                    status = "awaiting_exact_transaction_simulation"
                evidence = {
                    "chain_id": 137, "block_number": block, "market_id": market_id,
                    "borrower": borrower, "repay_bps": repay_bps,
                    "current_debt_assets": str(current_debt), "repay_shares": str(repay_shares),
                    "repay_assets": str(repay_assets), "collateral_seized_estimate": str(seized),
                    "quoted_output": str(quoted), "minimum_output_after_slippage": str(amount_out_min),
                    "flash_loan_principal": str(flash_amount), "flash_loan_fee": "0",
                    "gas_price_wei": str(gas_price), "gas_price_gwei": str(Decimal(gas_price)/Decimal(10**9)),
                    "gas_fee_source": fee_data["source"], "gas_fee_sampled_at": fee_data["sampled_at"],
                    "gas_limit_estimate": gas_limit, "gas_estimate_source": (
                        "operator_configured_live_fee_estimate_with_margin" if gas_limit is not None
                        else "missing_MORPHO_ESTIMATED_GAS_UNITS"
                    ),
                    "gas_estimate_is_exact": False, "gas_estimate_margin_bps": gas_margin_bps,
                    "gas_cost_native": str(gas_cost_native) if gas_cost_native is not None else None,
                    "gas_cost_debt_token": str(gas_cost_debt) if gas_cost_debt is not None else None,
                    "gas_cost_usd": str(gas_cost_usd) if gas_cost_usd is not None else None,
                    "repay_principal_cost_usd": str(repay_cost_usd),
                    "all_in_repay_plus_gas_cost_usd": (
                        str(all_in_transaction_cost_usd) if all_in_transaction_cost_usd is not None else None
                    ),
                    "gas_cost_conversion_error": gas_cost_error,
                    "gross_profit_usd": str(gross_usd), "estimated_net_profit_usd": str(net_usd) if net_usd is not None else None,
                    "debt_token": debt, "collateral_token": collateral_token,
                    "collateral_asset_diagnostic": collateral_diagnostic,
                    "polymarket_exit_assessment": polymarket_exit_assessment,
                    "oracle_asset_diagnostic": oracle_diagnostic,
                    "historical_liquidation_diagnostics": historical_liquidation_diagnostics,
                    "debt_token_decimals": debt_decimals, "debt_token_price_usd": str(debt_usd),
                    "native_price_usd": str(native_usd), "swap_venue": route_venue,
                    "swap_route_tokens": route_tokens,
                    "swap_route_fee_tiers": route_fees,
                    "swap_path_format": (
                        "uniswap_v3_packed_fees" if route_venue == "uniswap_v3"
                        else "quickswap_v2_packed_addresses" if route_venue == "quickswap_v2"
                        else "none"
                    ),
                    "swap_path": ("0x"+swap_path.hex()) if route_venue == "uniswap_v3" else None,
                    "gas_conversion_route_tokens": [], "gas_conversion_fee_tiers": [], "gas_conversion_path": None,
                    "quoter_gas_estimate": quote_gas, "slippage_bps": slippage_bps,
                    "current_debt_usd": str(Decimal(current_debt) / Decimal(10**debt_decimals) * debt_usd),
                    "candidate_priority_debt_usd": str(candidate_priority_usd) if candidate_priority_usd is not None else None,
                    "market_lltv_wad": str(params[4]), "oracle_price_1e36": str(oracle_price),
                    "rpc_source": "configured" if rpc_source == os.getenv("POLYGON_RPC_URL","").strip() else "public_fallback",
                    "execution_gas_eligible": execution_gas_eligible,
                    "execution_gas_price_cap_wei": execution_gas_gate["gas_price_cap_wei"],
                    "execution_gas_gate_reason": execution_gas_gate["reason"],
                    "execution_authorized": False, "broadcast": False,
                }
                with store.connect() as conn:
                    conn.execute("""INSERT INTO morpho_liquidation_plans
                      (market_id,borrower_address,repay_bps,status,repay_shares,repay_assets,
                       collateral_seized,quoted_output,amount_out_minimum,gas_price_wei,gas_limit_estimate,
                       gas_cost_native,gas_cost_debt_token,gross_profit_usd,gas_cost_usd,net_profit_usd,evidence)
                      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                      (market_id,borrower,repay_bps,status,str(repay_shares),str(repay_assets),str(seized),
                       str(quoted),str(amount_out_min),str(gas_price),gas_limit,
                       str(gas_cost_native) if gas_cost_native is not None else None,
                       str(gas_cost_debt) if gas_cost_debt is not None else None,str(gross_usd),
                       str(gas_cost_usd) if gas_cost_usd is not None else None,
                       str(net_usd) if net_usd is not None else None,
                       json.dumps(evidence,default=str)))
                market_plans.append({"repay_bps":repay_bps,"status":status,"route_venue":route_venue,
                                     "gross_profit_usd":str(gross_usd),
                                     "estimated_net_profit_usd":str(net_usd) if net_usd is not None else None,
                                     "gas_cost_usd":str(gas_cost_usd) if gas_cost_usd is not None else None,
                                     "evidence":evidence})
            if market_plans:
                # Select the best size by estimated NET return after live gas,
                # not by gross quote output. Unpriced gas is never treated as
                # zero-cost or as a positive-net opportunity.
                best = max(
                    market_plans,
                    key=lambda x: (
                        Decimal(x["estimated_net_profit_usd"])
                        if x.get("estimated_net_profit_usd") is not None
                        else Decimal("-Infinity")
                    )
                )
                plans.append({"market_id":market_id,"borrower":borrower,"best_size":best,
                              "debt_notional_usd":str(Decimal(current_debt) / Decimal(10**debt_decimals) * debt_usd),
                              "sizes_tested":len(market_plans)})
            elif candidate_route_errors:
                # Preserve a durable per-candidate explanation when every
                # repayment size fails to obtain a collateral-to-debt route.
                with store.connect() as conn:
                    conn.execute(
                        """INSERT INTO morpho_liquidation_plans
                          (market_id,borrower_address,repay_bps,status,evidence)
                          VALUES(%s,%s,0,'route_unavailable',%s::jsonb)""",
                        (market_id, borrower, json.dumps({
                            "chain_id": 137, "block_number": block,
                            "market_id": market_id, "borrower": borrower,
                            "current_debt_assets": str(current_debt),
                            "current_debt_usd": str(Decimal(current_debt) / Decimal(10**debt_decimals) * debt_usd),
                            "debt_token": debt, "collateral_token": collateral_token,
                            "collateral_asset_diagnostic": collateral_diagnostic,
                            "oracle_asset_diagnostic": oracle_diagnostic,
                            "historical_liquidation_diagnostics": historical_liquidation_diagnostics,
                            "route_quote_failures": candidate_route_errors,
                            "simulation_performed": False, "broadcast": False,
                        }, default=str))
                    )
        except Exception as exc:
            error = {"market_id":market_id,"borrower":borrower,"error":type(exc).__name__,
                     "stage":"candidate_planning","message":redact_secrets(exc)[:300]}
            errors.append(error)
            # A zero-size diagnostic row makes failures visible in Neon and
            # prevents silent disappearance from the candidate-to-plan handoff.
            try:
                with store.connect() as conn:
                    conn.execute(
                        """INSERT INTO morpho_liquidation_plans
                          (market_id,borrower_address,repay_bps,status,evidence)
                          VALUES(%s,%s,0,'planner_error',%s::jsonb)""",
                        (market_id, borrower, json.dumps({
                            **error, "chain_id": 137, "block_number": block,
                            "simulation_performed": False, "broadcast": False,
                        }, default=str))
                    )
            except Exception as persist_exc:
                errors.append({"market_id":market_id,"borrower":borrower,
                               "stage":"persist_planner_error","error":type(persist_exc).__name__})
    plans.sort(key=lambda x:Decimal(x.get("debt_notional_usd","0")),reverse=True)
    result = {"ok":True,"chain_id":137,"block_number":block,"rpc_source":"configured" if rpc_source == os.getenv("POLYGON_RPC_URL","").strip() else "public_fallback",
              "candidates_considered":len(candidates),"plans_created":sum(x["sizes_tested"] for x in plans),
              "gross_positive_candidates":sum(1 for x in plans if Decimal(x["best_size"]["gross_profit_usd"]) > 0),
              "net_positive_estimate_candidates":sum(1 for x in plans if x["best_size"]["status"]=="awaiting_exact_transaction_simulation"),
              "top_opportunities":plans[:10],
              "errors":errors,"gas_price_wei":gas_price,"gas_fee_source":fee_data["source"],"gas_fee_sampled_at":fee_data["sampled_at"],
              "gas_price_cap_wei":execution_gas_gate["gas_price_cap_wei"],"execution_gas_gate":execution_gas_gate,"debt_profile":debt_profile,
              "gas_limit_estimate":gas_limit,"gas_estimate_is_exact":False,
              "gas_estimate_source":"operator_configured_live_fee_estimate_with_margin" if gas_limit is not None else "missing_MORPHO_ESTIMATED_GAS_UNITS",
              "gas_estimate_margin_bps":gas_margin_bps,
              "gas_estimate_warning":"Indicative cost only; exact executor calldata estimation and eth_call are still required.",
              "net_profit_authority":"morpho_execution_exact_simulation",
              "execution_authorized":False,"broadcast":False}
    if store is not None and run_id:
        # The database already stores each candidate and plan update. Keep the
        # raw artifact as a change-detected evidence snapshot, not a per-block log.
        gate = result.get("execution_gas_gate") or {}
        artifact_result = {
            "chain_id": result.get("chain_id"),
            "candidates_considered": result.get("candidates_considered"),
            "plans_created": result.get("plans_created"),
            "gross_positive_candidates": result.get("gross_positive_candidates"),
            "net_positive_estimate_candidates": result.get("net_positive_estimate_candidates"),
            "gas_price_cap_wei": result.get("gas_price_cap_wei"),
            "gas_fee_source": result.get("gas_fee_source"),
            "execution_gas_gate": {
                "eligible": gate.get("eligible"),
                "reason": gate.get("reason"),
                "gas_price_within_cap": gate.get("gas_price_within_cap"),
                "gas_price_cap_wei": gate.get("gas_price_cap_wei"),
            },
            "candidate_age_policy": (result.get("debt_profile") or {}).get("candidate_age_policy"),
            "top_opportunities": [
                {
                    "market_id": item.get("market_id"),
                    "borrower": item.get("borrower"),
                    "debt_notional_usd": item.get("debt_notional_usd"),
                    "best_size": item.get("best_size"),
                }
                for item in result.get("top_opportunities", [])
            ],
            "errors": result.get("errors", []),
            "execution_authorized": False,
            "broadcast": False,
        }
        store.artifact(run_id,"morpho_liquidation_planner","morpho-liquidation-plans.json",
                       json.dumps(artifact_result,sort_keys=True,default=str))
    return result
