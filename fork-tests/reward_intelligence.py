"""KRATOS reward intelligence: Beefy incentives, Merkl campaigns, wallet rewards and cautious valuation.

All collectors are read-only. They never sign, submit, or claim transactions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

BEEFY_API = "https://api.beefy.finance"
MERKL_API = "https://api.merkl.xyz/v4"
PRICE_API = "https://coins.llama.fi/prices/current"
CHAINS = {
    "ethereum": 1,
    "arbitrum": 42161,
    "base": 8453,
    "optimism": 10,
    "polygon": 137,
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _http_json(url, timeout=25):
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "KRATOS-reward-intelligence/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("data", "items", "opportunities", "campaigns", "results"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _address(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"0x[a-fA-F0-9]{40}", value) else None


def _epoch(value):
    n = _num(value)
    if n is None or n <= 0 or n > Decimal("4102444800"):
        return None
    try:
        return datetime.fromtimestamp(float(n), timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _merkl_wallet_rewards(response, chain_id):
    """Flatten Merkl's documented per-chain response without guessing claimability."""
    entries = response if isinstance(response, list) else []
    if isinstance(response, dict):
        candidate = response.get(str(chain_id)) or response.get("data") or []
        entries = candidate if isinstance(candidate, list) else [candidate]
    rewards = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        chain = entry.get("chain") or {}
        returned_chain_id = chain.get("id") if isinstance(chain, dict) else entry.get("chainId")
        if returned_chain_id is not None and int(returned_chain_id) != chain_id:
            continue
        nested = entry.get("rewards")
        if not isinstance(nested, list):
            nested = entry.get("campaignData")
        if isinstance(nested, list):
            rewards.extend(item for item in nested if isinstance(item, dict))
    return rewards


def _merkl_claimability(item):
    """Merkl amount/claimed are cumulative; only positive delta plus valid proofs is claimable."""
    amount = _num(item.get("amount"))
    claimed = _num(item.get("claimed"))
    proofs = item.get("proofs")
    valid_proofs = (
        isinstance(proofs, list) and len(proofs) > 0
        and all(isinstance(p, str) and re.fullmatch(r"0x[a-fA-F0-9]{64}", p) for p in proofs)
    )
    if amount is None or claimed is None or amount < 0 or claimed < 0 or claimed > amount:
        return None, False, "amount_or_claimed_invalid"
    unclaimed = amount - claimed
    if unclaimed <= 0:
        return unclaimed, False, "nothing_unclaimed"
    if not valid_proofs:
        return unclaimed, False, "missing_or_invalid_merkle_proof"
    return unclaimed, True, "claimable_amount_and_proof_confirmed"


def _base_row(source, chain, kind, identifier, protocol, status, payload, **extra):
    row = {
        "source": source, "chain_key": chain, "reward_kind": kind,
        "reward_id": str(identifier), "protocol": protocol, "status": str(status or "unknown"),
        "payload": payload, "observed_at": _now(),
    }
    row.update(extra)
    return row


def _campaign_row(chain, opportunity, campaign, index):
    token = campaign.get("rewardToken") or campaign.get("token") or {}
    if not isinstance(token, dict):
        token = {}
    campaign_id = campaign.get("campaignId") or campaign.get("id") or f"{opportunity}-{index}"
    amount = campaign.get("amount") or campaign.get("totalAmount")
    decimals = token.get("decimals")
    amount_units = None
    raw_amount = _num(amount)
    if raw_amount is not None and isinstance(decimals, int) and 0 <= decimals <= 36:
        amount_units = raw_amount / (Decimal(10) ** decimals)
    name = " ".join(str(x or "") for x in (
        campaign.get("name"), campaign.get("type"), campaign.get("campaignType"),
        (campaign.get("params") or {}).get("distributionMethod") if isinstance(campaign.get("params"), dict) else "",
    )).lower()
    airdrop = any(word in name for word in ("airdrop", "retroactive", "claim", "points"))
    start = campaign.get("startTimestamp") or campaign.get("start")
    end = campaign.get("endTimestamp") or campaign.get("end")
    return _base_row(
        "merkl", chain, "airdrop_watch" if airdrop else "campaign", campaign_id,
        "Merkl", "live", campaign,
        reward_token_address=_address(token.get("address") or campaign.get("rewardTokenAddress")),
        reward_token_symbol=token.get("symbol") or campaign.get("symbol"),
        reward_token_decimals=decimals if isinstance(decimals, int) else None,
        amount_raw=str(amount) if amount is not None else None,
        amount_units=str(amount_units) if amount_units is not None else None,
        start_at=_epoch(start), end_at=_epoch(end),
        contract_address=_address(campaign.get("distributionContract") or campaign.get("contractAddress")),
        eligibility_status="wallet_required" if campaign.get("params") or campaign.get("eligibility") else "unknown",
        claim_url="https://app.merkl.xyz/",
        airdrop_candidate=airdrop,
    )


def collect_beefy_rewards(store, run_id):
    summary = {"ok": True, "chains": {}, "boosts": 0, "bifi_records": 0, "successful_endpoints": 0, "errors": []}
    rows = []
    boost_chains = set(CHAINS)
    try:
        vaults = _http_json(BEEFY_API + "/vaults", timeout=35)
        if not isinstance(vaults, list):
            raise ValueError("Beefy /vaults response is not a list")
        summary["successful_endpoints"] += 1
        for vault in vaults:
            if not isinstance(vault, dict):
                continue
            chain = str(vault.get("chain") or "").lower()
            if chain:
                boost_chains.add(chain)
            text = " ".join(str(vault.get(k) or "") for k in ("id", "name", "token", "earnedToken", "platform")).lower()
            if not chain or "bifi" not in text:
                continue
            rows.append(_base_row(
                "beefy", chain, "bifi_pool", vault.get("id") or vault.get("vaultAddress") or len(rows),
                "Beefy", vault.get("status"), vault,
                reward_token_address=_address(vault.get("earnedTokenAddress")),
                reward_token_symbol=vault.get("earnedToken") or vault.get("token"),
                contract_address=_address(vault.get("earnContractAddress") or vault.get("vaultAddress")),
                claim_url="https://app.beefy.finance/",
                eligibility_status="deposit_or_stake_requirements_not_verified",
            ))
        summary["bifi_records"] += sum(1 for row in rows if row["reward_kind"] == "bifi_pool")
    except Exception as exc:
        summary["errors"].append("vaults:" + type(exc).__name__ + ":" + str(exc)[:180])

    for chain in sorted(boost_chains):
        chain_rows = []
        try:
            boosts = _items(_http_json(BEEFY_API + "/boosts/" + chain, timeout=25))
            summary["successful_endpoints"] += 1
            for boost in boosts:
                if not isinstance(boost, dict):
                    continue
                identifier = boost.get("id") or boost.get("earnContractAddress") or str(len(chain_rows))
                period_finish = boost.get("periodFinish")
                row = _base_row(
                    "beefy", chain, "boost", identifier, "Beefy Launchpool",
                    boost.get("status"), boost,
                    reward_token_address=_address(boost.get("earnedTokenAddress") or boost.get("earnTokenAddress")),
                    reward_token_symbol=boost.get("earnedToken"),
                    reward_token_decimals=boost.get("earnedTokenDecimals") if isinstance(boost.get("earnedTokenDecimals"), int) else None,
                    contract_address=_address(boost.get("earnContractAddress")),
                    start_at=None, end_at=_epoch(period_finish),
                    eligibility_status="stake_moo_token" if boost.get("isMooStaked") else "deposit_requirements_not_verified",
                    claim_url="https://app.beefy.finance/",
                )
                row["period_finish_raw"] = period_finish
                chain_rows.append(row)
            summary["boosts"] += len(chain_rows)
            summary["chains"][chain] = {"boosts": len(chain_rows), "endpoint": "/boosts/" + chain}
        except Exception as exc:
            summary["chains"][chain] = {"boosts": 0, "error": type(exc).__name__}
            summary["errors"].append("boosts:" + chain + ":" + type(exc).__name__ + ":" + str(exc)[:160])
        rows.extend(chain_rows)

    try:
        fees = _http_json(BEEFY_API + "/fees", timeout=25)
        summary["successful_endpoints"] += 1
        if isinstance(fees, dict):
            for key, fee in fees.items():
                if not isinstance(fee, dict):
                    continue
                stakers = _num(fee.get("stakers"))
                if stakers is None or stakers <= 0:
                    continue
                rows.append(_base_row(
                    "beefy", str(fee.get("chain") or "multi-chain"), "bifi_fee_share",
                    key, "Beefy BIFI revenue share", "configured", fee,
                    amount_units=str(stakers), reward_token_symbol="BIFI",
                    eligibility_status="bifi_staking_required",
                    claim_url="https://app.beefy.finance/",
                ))
                summary["bifi_records"] += 1
    except Exception as exc:
        summary["errors"].append("fees:" + type(exc).__name__ + ":" + str(exc)[:160])

    try:
        buybacks = _http_json(BEEFY_API + "/bifibuyback", timeout=25)
        summary["successful_endpoints"] += 1
        if isinstance(buybacks, dict):
            for chain, data in buybacks.items():
                if not isinstance(data, dict):
                    continue
                rows.append(_base_row(
                    "beefy", str(chain).lower(), "bifi_buyback", str(chain),
                    "Beefy BIFI buyback", "reported_daily", data,
                    amount_units=data.get("buybackTokenAmount"),
                    amount_usd=_num(data.get("buybackUsdAmount")),
                    reward_token_symbol="BIFI",
                    eligibility_status="protocol_level_metric_not_wallet_income",
                ))
                summary["bifi_records"] += 1
    except Exception as exc:
        summary["errors"].append("bifibuyback:" + type(exc).__name__ + ":" + str(exc)[:160])

    try:
        summary["persisted"] = store.reward_observations(run_id, rows)
    except Exception as exc:
        summary["ok"] = False
        summary["errors"].append("persist:" + type(exc).__name__ + ":" + str(exc)[:180])
    summary["ok"] = summary["ok"] and summary["successful_endpoints"] > 0 and not any(x.startswith("persist:") for x in summary["errors"])
    summary["interpretation"] = (
        "Beefy boosts and BIFI protocol-level fee/buyback indicators are discovered. "
        "A boost or protocol fee share is not wallet income; deposit, staking, lockup, "
        "reward balance, and claim transaction requirements still need wallet-specific verification."
    )
    return summary


def _merkl_supported_chains():
    """Discover Merkl's supported networks from its public, keyless API; retain a safe fallback."""
    try:
        response = _http_json(MERKL_API + "/chains", timeout=20)
        entries = _items(response)
        if isinstance(response, dict) and not entries:
            entries = response.get("chains") if isinstance(response.get("chains"), list) else []
        discovered = {}
        for item in entries:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("id", item.get("chainId", item.get("chain_id")))
            raw_name = item.get("name") or item.get("slug") or item.get("key") or item.get("network") or item.get("chain")
            try:
                chain_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            canonical_names = {1: "ethereum", 10: "optimism", 137: "polygon", 8453: "base", 42161: "arbitrum"}
            if chain_id in canonical_names:
                chain = canonical_names[chain_id]
            elif isinstance(raw_name, str) and raw_name.strip():
                chain = raw_name.strip().lower().replace(" ", "-")
            else:
                continue
            if chain_id > 0 and len(chain) <= 48:
                discovered[chain] = chain_id
        if discovered:
            return dict(sorted(discovered.items()))
    except Exception:
        pass
    return dict(CHAINS)


def collect_merkl_rewards(store, run_id):
    merkl_chains = _merkl_supported_chains()
    summary = {"ok": True, "chains": {}, "opportunities": 0, "campaigns": 0, "airdrop_candidates": 0, "errors": [],
               "supported_chains_source": "Merkl public /v4/chains" if merkl_chains != CHAINS else "static_fallback"}
    rows = []
    max_pages = max(1, min(20, int(os.getenv("MERKL_REWARD_MAX_PAGES", "5"))))
    for chain, chain_id in merkl_chains.items():
        page_count = 0
        opportunity_count = 0
        campaign_count = 0
        for page in range(1, max_pages + 1):
            params = urllib.parse.urlencode({
                "chainId": chain_id, "status": "LIVE", "campaigns": "true",
                "items": 100, "page": page,
            })
            try:
                response = _http_json(MERKL_API + "/opportunities?" + params, timeout=30)
                items = _items(response)
                if not items and not isinstance(response, (list, dict)):
                    raise ValueError("Merkl opportunities response shape is unsupported")
                page_count += 1
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if item.get("chainId") is not None and int(item.get("chainId")) != chain_id:
                        continue
                    opportunity_id = item.get("id") or item.get("identifier") or item.get("explorerAddress") or str(opportunity_count)
                    campaigns = item.get("campaigns") or []
                    if not isinstance(campaigns, list):
                        campaigns = []
                    opportunity_count += 1
                    payload = {
                        "raw": item, "chain_id": chain_id,
                        "reported_apr": item.get("apr"),
                        "reported_total_apr": item.get("totalApr"),
                        "reported_total_apy": item.get("totalApy"),
                        "tvl_usd": item.get("tvl") or item.get("tvlUsd") or item.get("tvlUSD"),
                        "campaign_count": len(campaigns),
                        "claimability_requires_wallet": True,
                        "reported_rates_are_not_net_yield": True,
                    }
                    rows.append(_base_row(
                        "merkl", chain, "opportunity", opportunity_id, "Merkl",
                        item.get("status") or "live", payload,
                        apr=_num(item.get("apr") or item.get("totalApr")),
                        tvl_usd=_num(item.get("tvl") or item.get("tvlUsd") or item.get("tvlUSD")),
                        contract_address=_address(item.get("explorerAddress")),
                        eligibility_status="wallet_and_position_required",
                        claim_url="https://app.merkl.xyz/",
                    ))
                    for index, campaign in enumerate(campaigns):
                        if not isinstance(campaign, dict):
                            continue
                        row = _campaign_row(chain, str(opportunity_id), campaign, index)
                        rows.append(row)
                        campaign_count += 1
                        if row.get("airdrop_candidate"):
                            summary["airdrop_candidates"] += 1
                if len(items) < 100:
                    break
            except Exception as exc:
                summary["errors"].append("opportunities:" + chain + ":page" + str(page) + ":" + type(exc).__name__ + ":" + str(exc)[:140])
                break
        summary["chains"][chain] = {
            "chain_id": chain_id, "pages_read": page_count,
            "opportunities": opportunity_count, "campaigns": campaign_count,
        }
        summary["opportunities"] += opportunity_count
        summary["campaigns"] += campaign_count

    wallet = (os.getenv("REWARD_WALLET_ADDRESS") or os.getenv("MERKL_WALLET_ADDRESS") or "").strip().lower()
    summary["claimability"] = {
        "wallet_configured": bool(wallet), "wallet_checks_completed": 0,
        "wallet_reward_records": 0 if wallet else None, "claimable_rewards_confirmed": 0 if wallet else None,
        "gross_claimable_usd": None, "net_claim_value_usd": None,
        "net_profitability_evaluated": False,
        "status": "wallet_address_required" if not wallet else "checking_wallet",
    }
    if wallet:
        if not _address(wallet):
            summary["claimability"]["status"] = "invalid_wallet_address"
            summary["errors"].append("wallet:configured reward wallet address is invalid")
        else:
            for chain, chain_id in merkl_chains.items():
                try:
                    url = MERKL_API + "/users/" + wallet + "/rewards?" + urllib.parse.urlencode({"chainId": chain_id})
                    response = _http_json(url, timeout=25)
                    items = _merkl_wallet_rewards(response, chain_id)
                    reward_records = []
                    claimable_count = 0
                    for index, item in enumerate(items):
                        reward_records.append(item)
                        token = item.get("token") or item.get("rewardToken") or {}
                        if not isinstance(token, dict):
                            token = {}
                        unclaimed_raw, is_claimable, claimability_reason = _merkl_claimability(item)
                        if is_claimable:
                            claimable_count += 1
                        decimals = token.get("decimals") if isinstance(token.get("decimals"), int) else None
                        unclaimed_units = (
                            unclaimed_raw / (Decimal(10) ** decimals)
                            if unclaimed_raw is not None and isinstance(decimals, int) and 0 <= decimals <= 36
                            else None
                        )
                        rid = item.get("campaignId") or item.get("opportunityId") or item.get("id")
                        if not rid:
                            rid = hashlib.sha256((str(chain_id) + "|" + str(token.get("address")) + "|" + str(index)).encode()).hexdigest()[:24]
                        evidence = dict(item)
                        evidence["_kratos_claimability"] = {
                            "reason": claimability_reason,
                            "claimable_raw": str(unclaimed_raw) if unclaimed_raw is not None else None,
                            "claim_amount_argument_raw": str(item.get("amount")) if item.get("amount") is not None else None,
                            "claimed_cumulative_raw": str(item.get("claimed")) if item.get("claimed") is not None else None,
                            "proof_count": len(item.get("proofs") or []) if isinstance(item.get("proofs"), list) else 0,
                        }
                        rows.append(_base_row(
                            "merkl", chain, "wallet_reward", rid, "Merkl",
                            "claimable_confirmed" if is_claimable else "not_claimable_or_unverified",
                            evidence, reward_token_address=_address(token.get("address") or item.get("tokenAddress")),
                            reward_token_symbol=token.get("symbol") or item.get("symbol"),
                            reward_token_decimals=decimals,
                            amount_raw=str(unclaimed_raw) if unclaimed_raw is not None else None,
                            amount_units=str(unclaimed_units) if unclaimed_units is not None else None,
                            wallet_address=wallet,
                            eligibility_status="claimable_confirmed_by_api" if is_claimable else claimability_reason,
                            claim_url="https://app.merkl.xyz/",
                        ))
                    store.reward_claim_check(run_id, {
                        "source": "merkl", "chain_key": chain, "wallet_address": wallet,
                        "status": "claimable_confirmed_by_api" if claimable_count else ("records_returned_claimability_unconfirmed" if reward_records else "no_records_returned"),
                        "reward_record_count": len(reward_records), "claimable_count": claimable_count, "payload": response,
                    })
                    summary["chains"][chain]["wallet_reward_records"] = len(reward_records)
                    summary["chains"][chain]["wallet_claimable_records_confirmed"] = claimable_count
                    summary["claimability"]["wallet_checks_completed"] += 1
                    summary["claimability"]["wallet_reward_records"] += len(reward_records)
                    summary["claimability"]["claimable_rewards_confirmed"] += claimable_count
                except Exception as exc:
                    summary["errors"].append("wallet:" + chain + ":" + type(exc).__name__ + ":" + str(exc)[:140])

    if wallet and _address(wallet):
        summary["claimability"]["status"] = (
            "scan_complete" if summary["claimability"]["wallet_checks_completed"] == len(merkl_chains)
            else "partial_scan"
        )
    summary["valuation"] = value_reward_tokens(store, run_id, rows)
    try:
        summary["persisted"] = store.reward_observations(run_id, rows)
    except Exception as exc:
        summary["ok"] = False
        summary["errors"].append("persist:" + type(exc).__name__ + ":" + str(exc)[:180])
    summary["ok"] = summary["ok"] and (summary["opportunities"] > 0 or not summary["errors"]) and not any(x.startswith("persist:") for x in summary["errors"])
    summary["interpretation"] = (
        "Live Merkl opportunities and campaign terms are discovery evidence. Wallet rewards are queried only "
        "when REWARD_WALLET_ADDRESS or MERKL_WALLET_ADDRESS is configured. A returned reward record is not "
        "treated as successfully claimed; no transaction is signed or submitted."
    )
    return summary


def value_reward_tokens(store, run_id, rows):
    """Attach current indicative token prices; never infer net profit from a campaign budget."""
    summary = {"ok": True, "priced": 0, "unpriced": 0, "errors": []}
    unique = {}
    for row in rows:
        address = row.get("reward_token_address")
        chain = row.get("chain_key")
        # The claim meter excludes APR campaigns, protocol budgets and unverified wallet records.
        if (row.get("reward_kind") == "wallet_reward"
                and row.get("eligibility_status") == "claimable_confirmed_by_api"
                and address and chain in CHAINS):
            unique[(chain, address.lower(), row.get("reward_id"))] = row
    max_tokens = max(1, min(100, int(os.getenv("REWARD_MAX_PRICE_TOKENS", "30"))))
    for (chain, address, reward_id), row in list(unique.items())[:max_tokens]:
        key = f"{chain}:{address}"
        try:
            data = _http_json(PRICE_API + "/" + urllib.parse.quote(key, safe=":"), timeout=18)
            coin = (data.get("coins") or {}).get(key) or {}
            price = _num(coin.get("price"))
            decimals = row.get("reward_token_decimals")
            raw = _num(row.get("amount_raw"))
            amount = None
            if raw is not None and isinstance(decimals, int) and 0 <= decimals <= 36:
                amount = raw / (Decimal(10) ** decimals)
            gross = amount * price if amount is not None and price is not None else None
            grade = "indicative_gross_only_costs_unknown" if gross is not None else "price_only_or_amount_unknown"
            store.reward_valuation(run_id, {
                "source": row.get("source"), "chain_key": chain,
                "reward_id": reward_id, "token_address": address,
                "token_symbol": row.get("reward_token_symbol") or coin.get("symbol"),
                "token_price_usd": price, "token_price_timestamp": _epoch(coin.get("timestamp")),
                "amount_units": amount, "gross_usd": gross,
                "estimated_gas_usd": None, "net_usd": None,
                "evidence_grade": grade,
                "assumptions": {"price_source": "DefiLlama current token price", "net_value_not_calculated": True},
            })
            if hasattr(store, "claim_profitability_assessment"):
                store.claim_profitability_assessment(run_id, {
                    "wallet_address": row.get("wallet_address"), "source": row.get("source"),
                    "chain_key": chain, "reward_id": reward_id, "token_address": address,
                    "token_symbol": row.get("reward_token_symbol") or coin.get("symbol"),
                    "token_decimals": decimals, "amount_raw": raw, "amount_units": amount,
                    "token_price_usd": price, "gross_reward_usd": gross,
                    "claimability_status": "confirmed_by_source_api",
                    "simulation_status": "awaiting_exact_claim_transaction_context",
                    "verdict": "not_evaluated_gas_unknown",
                    "evidence": {"price_source": "DefiLlama", "claim_source": "Merkl wallet rewards API",
                                 "gas_estimation": "not attempted; no verified complete claim transaction context"},
                })
            if price is not None:
                summary["priced"] += 1
            else:
                summary["unpriced"] += 1
        except Exception as exc:
            summary["unpriced"] += 1
            summary["errors"].append(chain + ":" + type(exc).__name__)
    summary["skipped_price_tokens"] = max(0, len(unique) - max_tokens)
    summary["interpretation"] = "Only wallet-specific, API-confirmed claimable rewards are priced for the claim meter. Gas and net value remain unevaluated until a complete source-provided claim transaction can be simulated."
    return summary


def collect_reward_intelligence(store, run_id):
    beefy = collect_beefy_rewards(store, run_id)
    merkl = collect_merkl_rewards(store, run_id)
    # Valuations are persisted by each source collector when token amount and decimals are present.
    valuation = {"ok": bool(merkl.get("valuation", {}).get("ok", True)),
                 "priced": merkl.get("valuation", {}).get("priced", 0),
                 "unpriced": merkl.get("valuation", {}).get("unpriced", 0),
                 "interpretation": "Current indicative prices only; gas and claim costs remain unknown."}
    result = {
        "ok": bool(beefy.get("ok")) and bool(merkl.get("ok")),
        "beefy": beefy, "merkl": merkl, "valuation": valuation,
        "claimability": {
            **(merkl.get("claimability") or {}),
            "wallet_configured": bool((os.getenv("REWARD_WALLET_ADDRESS") or os.getenv("MERKL_WALLET_ADDRESS") or "").strip()),
            "transactions_submitted": False,
            "note": "Only source-confirmed wallet claimables count. No signing, approvals, deposits, staking, or claims are performed.",
        },
        "collected_at": _now(),
    }
    store.artifact(run_id, "reward_intelligence_summary", "reward-intelligence.json", json.dumps(result, sort_keys=True, default=str))
    return result
