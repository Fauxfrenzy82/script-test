"""Verified Polygon RPC endpoint discovery and shared transaction gas policy."""
from __future__ import annotations
import os
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

POLYGON_CHAIN_ID = 137
MAX_POLYGON_GAS_PRICE_WEI = 300_000_000_000
PUBLIC_POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://polygon-rpc.com",
    "https://polygon.llamarpc.com",
)

def polygon_rpc_urls(include_archive: bool = False) -> list[str]:
    values = []
    if include_archive and os.getenv("AAVE_ARCHIVE_RPC_URL"):
        values.append(os.getenv("AAVE_ARCHIVE_RPC_URL", "").strip())
    configured = os.getenv("POLYGON_RPC_URL", "").strip()
    if configured:
        values.append(configured)
    extra = os.getenv("POLYGON_RPC_FALLBACK_URLS", "")
    values.extend(x.strip() for x in extra.split(",") if x.strip())
    values.extend(PUBLIC_POLYGON_RPCS)
    return list(dict.fromkeys(x for x in values if x))

def max_gas_price_wei(env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> int:
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return MAX_POLYGON_GAS_PRICE_WEI
    try:
        configured = int(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{env_name} must be an integer number of wei") from exc
    if configured <= 0:
        return 0
    return min(configured, MAX_POLYGON_GAS_PRICE_WEI)

def gas_price_within_cap(gas_price_wei: int, env_name: str = "MORPHO_MAX_GAS_PRICE_WEI") -> bool:
    cap = max_gas_price_wei(env_name)
    return cap > 0 and 0 < int(gas_price_wei) <= cap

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
