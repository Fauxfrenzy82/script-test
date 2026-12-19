"""Minimal Polygon-only Morpho core readiness evidence collector."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone

from polygon_rpc import connect_polygon_web3
from web3 import Web3
from security_utils import redact_secrets

MORPHO_BLUE_POLYGON="0x1bF0c2541F820E775182832f06c0B7Fc27A25f67"


def collect_morpho_polygon_readiness(store, run_id):
    observed_at=datetime.now(timezone.utc).isoformat()
    try:
        w3,rpc_url=connect_polygon_web3(timeout=15,require_code=(MORPHO_BLUE_POLYGON,))
        chain_id=int(w3.eth.chain_id)
        block=int(w3.eth.block_number)
        code=w3.eth.get_code(MORPHO_BLUE_POLYGON)
        code_hash=Web3.keccak(code).hex() if code else None
        result={"ok":chain_id==137 and bool(code),"chain_id":chain_id,"block_number":block,
                "address":MORPHO_BLUE_POLYGON,"runtime_code_bytes":len(code),
                "runtime_code_sha256":hashlib.sha256(bytes(code)).hexdigest() if code else None,
                "runtime_code_keccak256":code_hash,"rpc_source":"configured" if (os.getenv("POLYGON_RPC_URL") or "").strip()==rpc_url and (os.getenv("POLYGON_RPC_URL") or "").strip() else "public_fallback",
                "observed_at":observed_at}
    except Exception as exc:
        result={"ok":False,"chain_id":None,"address":MORPHO_BLUE_POLYGON,
                "error_class":type(exc).__name__,"error":redact_secrets(exc)[:250],
                "observed_at":observed_at}
    store.artifact(run_id,"morpho_polygon_readiness","morpho-polygon-readiness.json",
                   json.dumps(result,sort_keys=True,default=str))
    return result


def collect_advanced_research(store, run_id, include_base_markets=False):
    # Legacy Base, 0x, multi-chain solver and cross-DEX adapters have been removed.
    readiness=collect_morpho_polygon_readiness(store,run_id)
    result={"ok":bool(readiness.get("ok")),
            "scope":{"chain":"polygon","chain_id":137,"cross_chain":False,"cross_dex":False},
            "morpho_polygon_readiness":readiness}
    store.artifact(run_id,"advanced_research_summary","advanced-research.json",
                   json.dumps(result,sort_keys=True,default=str))
    return result
