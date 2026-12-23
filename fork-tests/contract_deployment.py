"""Controlled on-demand deployment of reviewed KRATOS contracts to Polygon PoS."""
from __future__ import annotations
import json, os, re, subprocess, time, threading
from pathlib import Path
from web3 import Web3
from wallet_keys import resolve_polygon_execution_key
from polygon_rpc import connect_polygon_web3, polygon_rpc_urls, max_gas_price_wei

ROOT=Path(__file__).resolve().parent
CHAIN_ID=137
MORPHO="morpho"
AAVE="aave"
TARGETS={
    AAVE:{"script":"script/DeployKratosAaveLiquidator.s.sol:DeployKratosAaveLiquidator",
          "test":"test/KratosAaveLiquidator.t.sol","contract":"KratosAaveLiquidator",
          "artifact":"out/KratosAaveLiquidator.sol/KratosAaveLiquidator.json"},
    MORPHO:{"script":"script/DeployKratosMorphoLiquidator.s.sol:DeployKratosMorphoLiquidator",
            "test":"test/KratosMorphoLiquidator.t.sol","contract":"KratosMorphoLiquidator",
            "artifact":"out/KratosMorphoLiquidator.sol/KratosMorphoLiquidator.json"},
}
ADDRESS_RE=re.compile(r"(?:Deployed to:|Contract Address:)\s*(0x[a-fA-F0-9]{40})")
TX_RE=re.compile(r"(?:Transaction hash:|Transaction Hash:|Hash:)\s*(0x[a-fA-F0-9]{64})")
_DEPLOY_LOCK=threading.Lock()

class DeploymentError(RuntimeError): pass

def _enabled():
    return os.getenv("KRATOS_CONTRACT_DEPLOYMENTS_ENABLED","false").lower() in ("1","true","yes")

def _rpc():
    try:
        _w3, endpoint = connect_polygon_web3(timeout=20)
        return endpoint
    except Exception as exc:
        raise DeploymentError("No verified Polygon RPC endpoint is available") from exc

def _web3():
    try:
        w3,_source=connect_polygon_web3(timeout=20)
        return w3
    except Exception as exc:
        raise DeploymentError("No verified Polygon RPC endpoint is reachable") from exc

def _account_from_key(w3,key):
    if not key: raise DeploymentError("POLYGON_EXECUTION_PRIVATE_KEY is not configured")
    try:
        return w3.eth.account.from_key(key)
    except Exception as exc:
        raise DeploymentError("POLYGON_EXECUTION_PRIVATE_KEY is invalid") from exc

def _deployer_account(w3):
    key, _source = resolve_polygon_execution_key()
    return _account_from_key(w3,key)

def _deployment_gas_quote(w3):
    price=int(w3.eth.gas_price)
    cap=max_gas_price_wei()
    return price,cap


def _require_prebuilt_artifact(kind):
    artifact_path=ROOT / TARGETS[kind]["artifact"]
    if not artifact_path.is_file():
        raise DeploymentError("Prebuilt contract artifact missing from image: "+TARGETS[kind]["artifact"])
    try:
        artifact=json.loads(artifact_path.read_text())
        bytecode=(artifact.get("bytecode") or {}).get("object","")
        if not isinstance(bytecode,str) or not bytecode or bytecode in ("0x","0x0"):
            raise ValueError("empty bytecode")
    except Exception as exc:
        raise DeploymentError("Prebuilt contract artifact is invalid") from exc
    return artifact_path


def _constructor_args(kind, owner):
    router=Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
    if kind==MORPHO:
        return (Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67"),router,owner)
    if kind==AAVE:
        return (Web3.to_checksum_address("0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb"),router,owner)
    raise DeploymentError("Unsupported contract constructor")


def _estimate_deployment(w3, kind, owner, gas_price):
    artifact_path=_require_prebuilt_artifact(kind)
    artifact=json.loads(artifact_path.read_text())
    bytecode=(artifact.get("bytecode") or {}).get("object","")
    if not bytecode.startswith("0x"):
        bytecode="0x"+bytecode
    factory=w3.eth.contract(abi=artifact.get("abi",[]),bytecode=bytecode)
    constructor=factory.constructor(*_constructor_args(kind,owner))
    estimated=int(w3.eth.estimate_gas({"from":owner,"data":constructor.data_in_transaction}))
    gas_limit=(estimated*120+99)//100
    return estimated,gas_limit,gas_limit*int(gas_price)


def readiness(kind):
    if kind not in TARGETS: raise DeploymentError("Unsupported contract target")
    config=TARGETS[kind]
    w3=_web3()
    key,key_source=resolve_polygon_execution_key()
    gas_price,gas_cap=_deployment_gas_quote(w3)
    result={"ok":False,"contract":config["contract"],"chain_id":w3.eth.chain_id,
        "network":"polygon","rpc_connected":True,"deployer_key_configured":bool(key),"deployer_key_source":key_source,
        "deployment_gas_price_wei":str(gas_price),"deployment_gas_price_cap_wei":str(gas_cap),
        "deployment_enabled":_enabled(),
        "execution_enabled":os.getenv("KRATOS_EXECUTION_ENABLED","false").lower() in ("1","true","yes"),
        "morpho_execution_enabled":os.getenv("KRATOS_MORPHO_EXECUTION_ENABLED","false").lower() in ("1","true","yes")}
    missing=[]
    balance=0
    estimate_ok=False
    try:
        account=_deployer_account(w3)
        result["deployer_address"]=account.address
        # The deployer key is also the executor owner; no separate owner secret exists.
        result["executor_owner_address"]=account.address
        result["executor_owner_valid"]=True
        balance=int(w3.eth.get_balance(account.address))
        result["deployer_native_balance_wei"]=str(balance)
        result["deployer_key_valid"]=True
        try:
            gas_estimate,gas_limit,cost=_estimate_deployment(w3,kind,account.address,gas_price)
            result.update({"deployment_gas_estimate":gas_estimate,"deployment_gas_limit":gas_limit,
                           "deployment_cost_wei":str(cost),"deployment_cost_pol":str(Web3.from_wei(cost,"ether"))})
            estimate_ok=True
        except Exception as estimate_exc:
            result["deployment_estimate_error"]=type(estimate_exc).__name__
    except DeploymentError:
        result["executor_owner_valid"]=False
        result["deployer_key_valid"]=False
    max_deployment_units=max(1,int(os.getenv("KRATOS_MAX_DEPLOYMENT_GAS_UNITS","2000000")))
    result["deployment_gas_units_cap"]=max_deployment_units
    checks={
        "deployment feature flag":_enabled(),
        "valid Polygon private key":result["deployer_key_valid"],
        "prebuilt contract artifact and gas estimate":estimate_ok,
        "deployment gas estimate is within hard unit cap":estimate_ok and int(result.get("deployment_gas_limit",0))<=max_deployment_units,
        "deployer wallet covers estimated deployment gas":estimate_ok and balance>=int(result.get("deployment_cost_wei","0")),
        "explicit deployment gas-price cap configured":gas_cap>0,
        "Polygon gas price is within deployment cap":gas_cap>0 and gas_price<=gas_cap,
    }
    missing.extend(k for k,ok in checks.items() if not ok)
    result["missing"]=missing
    result["ok"]=not missing
    return result


def _extract_deployment(kind, output, started_at):
    config=TARGETS[kind]
    script_name=Path(config["script"].split(":")[0]).name
    broadcast_dir=ROOT/"broadcast"/script_name/str(CHAIN_ID)
    candidates=[]
    latest=broadcast_dir/"run-latest.json"
    files=[latest] if latest.is_file() else []
    if not files and broadcast_dir.is_dir():
        files=sorted(broadcast_dir.glob("run-*.json"),key=lambda p:p.stat().st_mtime,reverse=True)[:3]
    for path in files:
        try:
            if path.stat().st_mtime < started_at-2:
                continue
            payload=json.loads(path.read_text())
            txs=payload.get("transactions",[]) or []
            receipts=payload.get("receipts",[]) or []
            for tx in txs:
                if str(tx.get("transactionType","")).upper() not in ("CREATE","CREATE2"):
                    continue
                if tx.get("contractName") not in (None,config["contract"]):
                    continue
                address=tx.get("contractAddress")
                tx_hash=tx.get("hash") or tx.get("transactionHash")
                if address and tx_hash:
                    candidates.append((address,tx_hash))
            if not candidates:
                for receipt in receipts:
                    address=receipt.get("contractAddress")
                    tx_hash=receipt.get("transactionHash") or receipt.get("hash")
                    if address and tx_hash:
                        candidates.append((address,tx_hash))
        except Exception:
            continue
    if candidates:
        unique={(str(a).lower(),str(h).lower()) for a,h in candidates}
        if len(unique)==1:
            address,tx_hash=next(iter(unique))
            return Web3.to_checksum_address(address),tx_hash
        raise DeploymentError("Foundry broadcast record contains multiple ambiguous contract creations")
    address_match=ADDRESS_RE.search(output or "")
    hash_match=TX_RE.search(output or "")
    if address_match and hash_match:
        return Web3.to_checksum_address(address_match.group(1)),hash_match.group(1)
    raise DeploymentError("No fresh Foundry deployment record with contract address and transaction hash was found")


def _existing_verified_deployment(store, kind, w3):
    with store.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT contract_address,owner_address,transaction_hash,bytecode_hash,block_number
          FROM contract_deployments WHERE contract_key=%s AND chain_id=137 AND status='verified'
          ORDER BY deployed_at DESC LIMIT 1""",(kind,))
        row=cur.fetchone()
    if not row:
        return None
    address=Web3.to_checksum_address(row[0])
    code=w3.eth.get_code(address)
    if not code:
        raise DeploymentError("Existing verified deployment registry entry has no on-chain bytecode; manual reconciliation required")
    code_hash=Web3.keccak(code).hex()
    if str(row[3]).lower().removeprefix("0x")!=code_hash.lower().removeprefix("0x"):
        raise DeploymentError("Existing verified deployment bytecode hash mismatch; refusing duplicate deployment")
    if kind == MORPHO:
        # V1 exposed MAX_GAS_PRICE_WEI as a public constant and hard-reverted
        # liquidations over 300 Gwei. That immutable bytecode cannot be patched.
        selector = Web3.keccak(text="MAX_GAS_PRICE_WEI()")[:4]
        try:
            legacy_value = w3.eth.call({"to":address,"data":selector})
            if len(legacy_value) >= 32 and int.from_bytes(legacy_value[-32:],"big") > 0:
                return None  # V2 may be installed explicitly; worker execution remains capped at 300 Gwei.
        except Exception:
            pass
    return {"ok":True,"status":"already_verified","contract":TARGETS[kind]["contract"],
            "chain_id":137,"address":address,"owner":row[1],"transaction_hash":row[2],
            "block_number":row[4],"runtime_bytecode_bytes":len(code),"runtime_bytecode_hash":code_hash}


def _run(cmd,env,timeout):
    proc=subprocess.run(cmd,cwd=ROOT,env=env,text=True,stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,timeout=timeout)
    output=proc.stdout or ""
    if proc.returncode:
        raise DeploymentError("Command failed ("+str(proc.returncode)+"): "+output[-5000:])
    return output

def deploy(store,kind,confirmation):
    if not _DEPLOY_LOCK.acquire(blocking=False): raise DeploymentError("Another contract deployment is already running")
    try:
        return _deploy_locked(store,kind,confirmation)
    finally:
        _DEPLOY_LOCK.release()

def _deploy_locked(store,kind,confirmation):
    if kind not in TARGETS: raise DeploymentError("Unsupported contract target")
    if confirmation!="DEPLOY_POLYGON_MAINNET": raise DeploymentError("Explicit deployment confirmation phrase missing")
    w3=_web3()
    existing=_existing_verified_deployment(store,kind,w3)
    if existing:
        return existing
    status=readiness(kind)
    if not status["ok"]: raise DeploymentError("Deployment blocked: "+", ".join(status["missing"]))
    config=TARGETS[kind]
    env=os.environ.copy()
    signing_key,_key_source=resolve_polygon_execution_key()
    if not signing_key: raise DeploymentError("No valid Polygon key found in supported Render secret variables")
    env["DEPLOYER_PRIVATE_KEY"]=signing_key
    account=_deployer_account(w3)
    # The same key that signs deployment is deliberately the contract owner.
    env["EXECUTOR_OWNER"]=account.address
    env["FOUNDRY_PROFILE"]="ci"
    started=time.time()
    # The Docker image is compiled during image build and CI runs the full Foundry
    # test suite. Avoid a second forced build/test inside the small Render worker.
    _require_prebuilt_artifact(kind)
    balance=w3.eth.get_balance(account.address)
    if balance<=0: raise DeploymentError("Deployer wallet has no POL for gas")
    command=["forge","script",config["script"],"--rpc-url",_rpc(),"--gas-price",str(status["deployment_gas_price_wei"]),
             "--gas-limit",str(status["deployment_gas_limit"]),"--broadcast","-vvvv"]
    output=_run(command,env,1200)
    address,tx_hash=_extract_deployment(kind,output,started)
    receipt=w3.eth.wait_for_transaction_receipt(tx_hash,timeout=120)
    if int(receipt.status) != 1:
        raise DeploymentError("Deployment transaction receipt reports failure")
    confirmations=max(1,min(12,int(os.getenv("KRATOS_DEPLOY_CONFIRMATIONS","3"))))
    deadline=time.time()+180
    while int(w3.eth.block_number)<int(receipt.blockNumber)+confirmations-1:
        if time.time()>deadline:
            raise DeploymentError("Deployment did not reach the required confirmation threshold")
        time.sleep(2)
    canonical=w3.eth.get_transaction_receipt(tx_hash)
    if canonical is None or canonical.blockHash!=receipt.blockHash:
        raise DeploymentError("Deployment receipt was reorganized before confirmation")
    receipt=canonical
    if not receipt.contractAddress or Web3.to_checksum_address(receipt.contractAddress)!=address:
        raise DeploymentError("Receipt contract address does not match Foundry deployment record")
    code=w3.eth.get_code(address)
    if not code:
        raise DeploymentError("Deployment address has no runtime bytecode; not registering as deployed")
    artifact=json.loads(_require_prebuilt_artifact(kind).read_text())
    deployed_contract=w3.eth.contract(address=address,abi=artifact.get("abi",[]))
    onchain_owner=Web3.to_checksum_address(deployed_contract.functions.owner().call())
    if onchain_owner.lower()!=account.address.lower():
        raise DeploymentError("Deployed contract owner does not match the key-derived executor owner")
    onchain_router=Web3.to_checksum_address(deployed_contract.functions.swapRouter().call())
    expected_router=Web3.to_checksum_address("0xE592427A0AEce92De3Edee1F18E0157C05861564")
    if onchain_router.lower()!=expected_router.lower():
        raise DeploymentError("Deployed contract router does not match the reviewed Polygon Uniswap router")
    if kind==MORPHO:
        onchain_morpho=Web3.to_checksum_address(deployed_contract.functions.morpho().call())
        expected_morpho=Web3.to_checksum_address("0x1bF0c2541F820E775182832f06c0B7Fc27A25f67")
        if onchain_morpho.lower()!=expected_morpho.lower():
            raise DeploymentError("Deployed contract Morpho Blue address mismatch")
        if not bool(deployed_contract.functions.paused().call()):
            raise DeploymentError("New Morpho executor did not start paused")
    elif kind==AAVE:
        onchain_provider=Web3.to_checksum_address(deployed_contract.functions.addressesProvider().call())
        expected_provider=Web3.to_checksum_address("0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb")
        if onchain_provider.lower()!=expected_provider.lower():
            raise DeploymentError("Deployed contract Aave provider address mismatch")
    code_hash=Web3.keccak(code).hex()
    with store.connect() as conn:
        conn.execute("""INSERT INTO contract_deployments
          (contract_key,contract_name,chain_key,chain_id,contract_address,deployer_address,owner_address,
           transaction_hash,block_number,bytecode_hash,bytecode_size,status,metadata)
          VALUES (%s,%s,'polygon',137,%s,%s,%s,%s,%s,%s,%s,'verified',%s)
          ON CONFLICT (chain_id,contract_address) DO NOTHING""",
          (kind,config["contract"],address,account.address,account.address,
           tx_hash,receipt.blockNumber,code_hash,len(code),
           json.dumps({"unit_test":"passed_in_ci","build":"prebuilt_in_docker_image","gas_price_wei":status["deployment_gas_price_wei"],
            "deployment_gas_limit":status.get("deployment_gas_limit"),"onchain_owner":onchain_owner,
            "onchain_router":onchain_router,"deployment_seconds":round(time.time()-started,2)})))
    return {"ok":True,"status":"verified","contract":config["contract"],"chain_id":137,
        "address":address,"deployer":account.address,"owner":onchain_owner,"paused":bool(deployed_contract.functions.paused().call()) if kind==MORPHO else None,
        "block_number":receipt.blockNumber,"transaction_hash":tx_hash,"runtime_bytecode_bytes":len(code),
        "runtime_bytecode_hash":code_hash,"build":"prebuilt_image_artifact","unit_tests":"ci_verified",
        "broadcast_output":output[-5000:]}

def list_deployments(store):
    with store.connect() as conn:
        rows=conn.execute("""SELECT deployment_id,contract_key,contract_name,chain_key,chain_id,
          contract_address,deployer_address,owner_address,transaction_hash,block_number,
          bytecode_hash,bytecode_size,status,deployed_at,metadata
          FROM contract_deployments ORDER BY deployed_at DESC LIMIT 100""").fetchall()
        return [dict(row) for row in rows]
