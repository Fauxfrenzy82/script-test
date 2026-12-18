"""Resolve supported Polygon signing-key secret names without exposing secret values."""
from __future__ import annotations
import os
from web3 import Web3

# Canonical name first. Legacy Foundry/deployer names are accepted as fallbacks.
KEY_ENV_NAMES = (
    "POLYGON_EXECUTION_PRIVATE_KEY",
    "DEPLOYER_PRIVATE_KEY",
    "MORPHO_DEPLOYER_PRIVATE_KEY",
    "POLYGON_DEPLOYER_PRIVATE_KEY",
    "POLYGON_PRIVATE_KEY",
    "MORPHO_PRIVATE_KEY",
    "DEPLOYER_KEY",
    "KRATOS_PRIVATE_KEY",
    "EXECUTION_PRIVATE_KEY",
    "WALLET_PRIVATE_KEY",
    "PRIVATE_KEY",  # last-resort legacy name; accepted only if it parses as an EVM key
)

def resolve_polygon_execution_key():
    """Return (valid_key, source_env_name); never return/log a key in diagnostics."""
    account_api = Web3().eth.account
    for name in KEY_ENV_NAMES:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            continue
        value = raw.strip('"').strip("'")
        if value.startswith("0X"):
            value = "0x" + value[2:]
        try:
            account_api.from_key(value)
            return value, name
        except Exception:
            # A malformed higher-priority variable must not mask a valid legacy alias.
            continue
    return None, None
