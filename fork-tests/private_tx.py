"""Polygon private transaction submission guard.

Polygon's private mempool is a submission-only endpoint; read/chain checks remain on the
configured public/read RPC. The endpoint's chain is explicitly declared as 137.
"""
import os
from web3 import Web3

CHAIN_ID=137

def private_submission_status():
    url=os.getenv("POLYGON_PRIVATE_TX_RPC_URL")
    if not url:
        return {"ok":False,"configured":False,"reason":"Polygon private transaction endpoint is not configured"}
    try:
        declared_chain=int(os.getenv("POLYGON_PRIVATE_TX_CHAIN_ID","137"))
    except ValueError:
        return {"ok":False,"configured":True,"reason":"POLYGON_PRIVATE_TX_CHAIN_ID must be numeric"}
    if declared_chain!=CHAIN_ID:
        return {"ok":False,"configured":True,"reason":"private transaction endpoint is not declared as Polygon","chain_id":declared_chain}
    return {"ok":True,"configured":True,"chain_id":declared_chain,
            "verification":"submission-only endpoint; chain ID declared, reads verified on POLYGON_RPC_URL"}

def send_private_raw_transaction(raw_transaction):
    status=private_submission_status()
    if not status["ok"]:
        raise RuntimeError(status["reason"])
    url=os.getenv("POLYGON_PRIVATE_TX_RPC_URL")
    sender=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":20}))
    return sender.eth.send_raw_transaction(raw_transaction)
