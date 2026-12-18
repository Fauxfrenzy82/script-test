"""Private transaction submission guard for Polygon strategy execution."""
import os
from web3 import Web3

CHAIN_ID=137

def private_submission_status():
    url=os.getenv("POLYGON_PRIVATE_TX_RPC_URL")
    if not url:
        return {"ok":False,"configured":False,"reason":"Polygon private transaction endpoint is not configured"}
    try:
        sender=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":12}))
        if not sender.is_connected():
            return {"ok":False,"configured":True,"reason":"private transaction endpoint is unreachable"}
        chain=int(sender.eth.chain_id)
        if chain!=CHAIN_ID:
            return {"ok":False,"configured":True,"reason":"private transaction endpoint is not Polygon","chain_id":chain}
        return {"ok":True,"configured":True,"chain_id":chain}
    except Exception as exc:
        return {"ok":False,"configured":True,"reason":type(exc).__name__}

def send_private_raw_transaction(raw_transaction):
    status=private_submission_status()
    if not status["ok"]:
        raise RuntimeError(status["reason"])
    url=os.getenv("POLYGON_PRIVATE_TX_RPC_URL")
    sender=Web3(Web3.HTTPProvider(url,request_kwargs={"timeout":20}))
    return sender.eth.send_raw_transaction(raw_transaction)
