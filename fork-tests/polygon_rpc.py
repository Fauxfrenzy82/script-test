"""Verified Polygon RPC endpoint discovery and shared transaction gas policy."""
from __future__ import annotations
import os
from datetime import datetime, timezone
from statistics import median
import requests
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from execution_policy import MAX_POLYGON_GAS_PRICE_WEI, max_gas_price_wei, gas_price_within_cap

POLYGON_CHAIN_ID = 137
# Keyless public endpoint advertises Polygon archive coverage and 10k-block
# eth_getLogs windows. It is best-effort and rate-limited; callers validate chain
# identity and only use it for historical gaps, never for transaction submission.
PUBLIC_POLYGON_ARCHIVE_RPCS = (
    "https://rpc-polygon.blockmachine.io",
)

PUBLIC_POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://polygon-rpc.com",
    "https://polygon.llamarpc.com",
)

def polygon_rpc_urls(include_archive: bool = False) -> list[str]:
    values = []
    if include_archive:
        if os.getenv("AAVE_ARCHIVE_RPC_URL"):
            values.append(os.getenv("AAVE_ARCHIVE_RPC_URL", "").strip())
        values.extend(PUBLIC_POLYGON_ARCHIVE_RPCS)
    configured = os.getenv("POLYGON_RPC_URL", "").strip()
    if configured:
        values.append(configured)
    extra = os.getenv("POLYGON_RPC_FALLBACK_URLS", "")
    values.extend(x.strip() for x in extra.split(",") if x.strip())
    values.extend(PUBLIC_POLYGON_RPCS)
    return list(dict.fromkeys(x for x in values if x))

def connect_polygon_web3(timeout: int = 15, require_code: tuple[str, ...] = ()):
    failures = []
    for url in polygon_rpc_urls():
        try:
            w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": timeout}))
            w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
            if not w3.is_connected():
                failures.append("unreachable")
                continue
            if int(w3.eth.chain_id) != POLYGON_CHAIN_ID:
                failures.append("wrong_chain")
                continue
            int(w3.eth.block_number)
            missing = [address for address in require_code if not w3.eth.get_code(Web3.to_checksum_address(address))]
            if missing:
                failures.append("missing_contract_code")
                continue
            return w3, url
        except Exception as exc:
            failures.append(type(exc).__name__)
    raise ConnectionError("No verified Polygon RPC endpoint passed chain, block and dependency checks: " + ",".join(failures[-8:]))


def live_polygon_fee_data(w3, timeout: float = 4.0) -> dict:
    """Return a fresh Polygon EIP-1559 fee quote; fall back to RPC fee history.

    The returned gas_price_wei is the conservative max fee used for profitability
    screening. It is not a configured constant. Every result records its source
    and sample time so stale or fallback fee data is visible in evidence.
    """
    sampled_at = datetime.now(timezone.utc).isoformat()
    errors = []
    try:
        response = requests.get("https://gasstation.polygon.technology/v2", timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        tier = payload.get("standard") or payload.get("fast") or payload.get("safeLow") or {}
        max_fee = int(float(tier["maxFee"]) * 10**9)
        priority = int(float(tier["maxPriorityFee"]) * 10**9)
        if max_fee <= 0 or priority <= 0 or priority > max_fee:
            raise ValueError("invalid Polygon Gas Station fee quote")
        return {
            "gas_price_wei": max_fee,
            "max_fee_per_gas": max_fee,
            "max_priority_fee_per_gas": priority,
            "tx_params": {"type": 2, "maxFeePerGas": max_fee, "maxPriorityFeePerGas": priority},
            "source": "polygon_gas_station_v2",
            "sampled_at": sampled_at,
            "block_number": int(payload.get("blockNumber")) if payload.get("blockNumber") is not None else None,
            "base_fee_gwei": payload.get("estimatedBaseFee"),
            "errors": errors,
        }
    except Exception as exc:
        errors.append("gas_station:" + type(exc).__name__)
    try:
        history = w3.eth.fee_history(5, "latest", [50])
        base_fees = history.get("baseFeePerGas") or []
        rewards = history.get("reward") or []
        base_fee = int(base_fees[-1]) if base_fees else 0
        priority_samples = [int(row[0]) for row in rewards if row and int(row[0]) > 0]
        if not priority_samples:
            priority_samples = [int(w3.eth.max_priority_fee)]
        priority = int(median(priority_samples))
        max_fee = base_fee * 2 + priority
        if max_fee <= 0:
            raise ValueError("empty Polygon fee history")
        return {
            "gas_price_wei": max_fee,
            "max_fee_per_gas": max_fee,
            "max_priority_fee_per_gas": priority,
            "tx_params": {"type": 2, "maxFeePerGas": max_fee, "maxPriorityFeePerGas": priority},
            "source": "polygon_rpc_eth_feeHistory",
            "sampled_at": sampled_at,
            "block_number": int(w3.eth.block_number),
            "base_fee_wei": base_fee,
            "errors": errors,
        }
    except Exception as exc:
        errors.append("fee_history:" + type(exc).__name__)
    # Last-resort live RPC quote; still never a hardcoded gas price.
    gas_price = int(w3.eth.gas_price)
    if gas_price <= 0:
        raise RuntimeError("Polygon RPC returned a non-positive live gas price")
    return {
        "gas_price_wei": gas_price,
        "max_fee_per_gas": gas_price,
        "max_priority_fee_per_gas": None,
        "tx_params": {"gasPrice": gas_price},
        "source": "polygon_rpc_eth_gasPrice",
        "sampled_at": sampled_at,
        "block_number": int(w3.eth.block_number),
        "errors": errors,
    }
