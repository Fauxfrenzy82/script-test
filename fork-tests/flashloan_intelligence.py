"""Read-only flash-loan provider readiness checks for KRATOS.

This module verifies chain identity and provider bytecode. It never signs or sends
transactions. Provider presence is not proof of liquidity or profitable execution.
"""
from __future__ import annotations

import os
import json
import hashlib
import time
from typing import Any

_LAST_ARTIFACT_FINGERPRINT = None
_LAST_ARTIFACT_AT = 0.0

POLYGON_CHAIN_ID = 137
AAVE_V3_POLYGON_POOL = "0x794a61358D6845594F94dc1DB02A252b5b4814aD"
MORPHO_FLASHLOAN_SIGNATURE = "flashLoan(address,uint256,bytes)"
MORPHO_BLUE_POLYGON = "0x1bF0c2541F820E775182832f06c0B7Fc27A25f67"
AAVE_FLASHLOAN_SIGNATURE = "flashLoanSimple(address,address,uint256,bytes,uint16)"


def _checksum(web3, address: str) -> str:
    if not web3.is_address(address):
        raise ValueError("invalid provider address")
    return web3.to_checksum_address(address)


def scan_flashloan_providers(store: Any, run_id: str, network: str = "polygon") -> dict:
    from web3 import Web3

    network = (network or "polygon").lower()
    if network != "polygon":
        return {"ok": True, "status": "network_not_enabled", "chain": network, "providers": []}
    rpc_url = (os.getenv("POLYGON_RPC_URL") or "").strip()
    if not rpc_url:
        return {"ok": False, "status": "rpc_not_configured", "chain_id": POLYGON_CHAIN_ID, "providers": [], "broadcast": False}
    try:
        w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 15}))
        if not w3.is_connected():
            raise ConnectionError("Polygon RPC unavailable")
        chain_id = int(w3.eth.chain_id)
        if chain_id != POLYGON_CHAIN_ID:
            raise ValueError(f"chain ID mismatch: expected {POLYGON_CHAIN_ID}, got {chain_id}")

        configured = {
            "aave_v3": AAVE_V3_POLYGON_POOL,
            # Never guess this address. Populate only from Morpho's official deployment registry.
            "morpho_blue": (os.getenv("MORPHO_BLUE_ADDRESS_POLYGON") or MORPHO_BLUE_POLYGON).strip(),
        }
        providers = []
        for name, raw_address in configured.items():
            if not raw_address:
                providers.append({"provider": name, "status": "not_configured", "address": None,
                                  "reason": "no verified Polygon deployment address configured"})
                continue
            try:
                address = _checksum(w3, raw_address)
                code = w3.eth.get_code(address)
                providers.append({"provider": name, "address": address,
                    "bytecode_present": bool(code),
                    "bytecode_hash": Web3.keccak(code).hex() if code else None,
                    "status": "contract_verified" if code else "no_bytecode",
                    "capability": "flash-loan endpoint requires callback executor and live fork test"})
            except Exception as exc:
                providers.append({"provider": name, "address": raw_address, "status": "verification_failed",
                                  "reason": type(exc).__name__ + ": " + str(exc)[:180]})
        result = {
            "ok": True, "chain": "polygon", "chain_id": chain_id,
            "latest_block": int(w3.eth.block_number),
            "executor_deployed": bool((os.getenv("KRATOS_FLASHLOAN_EXECUTOR_ADDRESS") or "").strip()),
            "execution_enabled": False,
            "providers": providers,
            "readiness": "provider_presence_only_executor_not_verified",
            "broadcast": False,
        }
        global _LAST_ARTIFACT_FINGERPRINT, _LAST_ARTIFACT_AT
        fingerprint = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        now = time.monotonic()
        if store is not None and run_id and (fingerprint != _LAST_ARTIFACT_FINGERPRINT or now - _LAST_ARTIFACT_AT >= 900):
            store.artifact(run_id, "flashloan_provider_readiness", "flashloan-provider-readiness.json", json.dumps(result, sort_keys=True))
            _LAST_ARTIFACT_FINGERPRINT = fingerprint
            _LAST_ARTIFACT_AT = now
        return result
    except Exception as exc:
        return {"ok": False, "chain": network, "chain_id": POLYGON_CHAIN_ID,
                "status": "provider_scan_failed", "error": type(exc).__name__ + ": " + str(exc)[:300],
                "broadcast": False}
