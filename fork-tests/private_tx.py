"""Polygon transaction submission policy.

Prefer a configured private submission endpoint. A verified public Polygon RPC can
be used as a controlled fallback; public fallback exposes the signed transaction to
the public mempool and may increase liquidation competition/front-running risk.
"""
import os
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from polygon_rpc import polygon_rpc_urls

CHAIN_ID=137

def _allow_public_fallback() -> bool:
    return os.getenv("KRATOS_ALLOW_PUBLIC_TX_FALLBACK","false").strip().lower() in ("1","true","yes","on")

def private_submission_status():
    url=(os.getenv("POLYGON_PRIVATE_TX_RPC_URL") or "").strip()
    if url:
        try:
            declared_chain=int(os.getenv("POLYGON_PRIVATE_TX_CHAIN_ID","137"))
        except ValueError:
            declared_chain=0
        if declared_chain==CHAIN_ID:
            return {"ok":True,"configured":True,"mode":"private","chain_id":declared_chain,
                    "verification":"chain declaration checked here; endpoint chain ID is verified again immediately before submission"}
        private_error="private endpoint is not declared as Polygon chain 137"
    else:
        private_error="private endpoint is not configured"
    if _allow_public_fallback():
        return {"ok":True,"configured":False,"mode":"public_fallback","chain_id":CHAIN_ID,
                "warning":"public mempool submission exposes the signed transaction",
                "private_endpoint_status":private_error}
    return {"ok":False,"configured":bool(url),"mode":"disabled","reason":private_error,
            "public_fallback_enabled":False}

def _send_public_fallback(raw_transaction, web3=None):
    expected_hash=Web3.keccak(raw_transaction)
    errors=[]
    providers=[]
    if web3 is not None:
        providers.append(web3)
    seen=set()
    for url in polygon_rpc_urls():
        if url in seen: continue
        seen.add(url)
        try:
            candidate=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":15}))
            candidate.middleware_onion.inject(ExtraDataToPOAMiddleware,layer=0)
            providers.append(candidate)
        except Exception:
            continue
    for provider in providers:
        try:
            if int(provider.eth.chain_id)!=CHAIN_ID:
                errors.append("wrong_chain")
                continue
            return provider.eth.send_raw_transaction(raw_transaction)
        except Exception as exc:
            message=str(exc).lower()
            if "already known" in message or "known transaction" in message:
                return expected_hash
            errors.append(type(exc).__name__)
    raise RuntimeError("Polygon public transaction submission failed across verified endpoints: "+",".join(errors[-8:]))

def send_polygon_raw_transaction(raw_transaction, web3=None):
    status=private_submission_status()
    if not status["ok"]:
        raise RuntimeError(status.get("reason","Polygon transaction submission is disabled"))
    if status["mode"]=="private":
        sender=None
        expected_hash=Web3.keccak(raw_transaction)
        try:
            sender=Web3(Web3.HTTPProvider(os.getenv("POLYGON_PRIVATE_TX_RPC_URL"),request_kwargs={"timeout":20}))
            if int(sender.eth.chain_id)!=CHAIN_ID:
                raise RuntimeError("Private transaction endpoint chain ID is not Polygon")
            return sender.eth.send_raw_transaction(raw_transaction)
        except Exception as exc:
            message=str(exc).lower()
            if "already known" in message or "known transaction" in message:
                return expected_hash
            # A timeout or dropped HTTP response is ambiguous: the relay may have
            # accepted the signed transaction. Return its deterministic hash so the
            # worker records it as pending and reconciles before any new attempt.
            ambiguous=("timeout","timed out","connection reset","connection aborted",
                       "temporarily unavailable","bad gateway","gateway timeout",
                       "service unavailable","remote end closed","nonce too low")
            if any(term in message for term in ambiguous):
                if sender is not None:
                    try:
                        sender.eth.get_transaction(expected_hash)
                        return expected_hash
                    except Exception:
                        pass
                return expected_hash
            if not _allow_public_fallback():
                raise
    if not _allow_public_fallback() and status["mode"]!="private":
        raise RuntimeError("Public Polygon transaction fallback is disabled")
    if web3 is None:
        raise RuntimeError("Verified Polygon Web3 instance is required for public RPC fallback")
    if int(web3.eth.chain_id)!=CHAIN_ID:
        raise RuntimeError("Public transaction fallback refused: Web3 is not connected to Polygon")
    return _send_public_fallback(raw_transaction,web3)

# Backwards-compatible alias for existing adapters.
def send_private_raw_transaction(raw_transaction, web3=None):
    return send_polygon_raw_transaction(raw_transaction,web3)
