"""Polygon on-chain pool quotes and small-capital cycle-arbitrage research.

This module is deliberately read-only. It never signs, approves, or broadcasts a transaction.
All quote reads are pinned to one Polygon block. Positive results are indicative until a
route has been built, simulated end-to-end, and token/transfer behaviour is verified.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.request
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from collectors import rpc, http_json

PUBLIC_POLYGON_RPCS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://polygon-rpc.com",
    "https://polygon.llamarpc.com",
    "https://rpc.ankr.com/polygon",
)
UNISWAP_V3_QUOTER_V2 = "0x61fFE014bA17989E743c5F6cB21bF9697530B21e"
QUICKSWAP_V3_FACTORY = "0x411b0facc3489691f28ad58c47006af5e3ab3a28"
QUICKSWAP_V3_QUOTER = "0xa15f0d7377b2a0c0c10db057f641bed21028fc89"
ALGEBRA_QUOTE_SELECTOR = "0x2d9ebd1d"
TOKEN0_SELECTOR = "0x0dfe1681"
TOKEN1_SELECTOR = "0xd21220a7"
RESERVES_SELECTOR = "0x0902f1ac"
DECIMALS_SELECTOR = "0x313ce567"
FEE_SELECTOR = "0xddca3f43"
V3_QUOTE_SELECTOR = "0xc6a5026a"
POLYGON_NATIVE_PRICE_ID = "coingecko:polygon-ecosystem-token"
_RPC_VALIDATED = set()
_RPC_FAILOVERS = []

# Only venues whose V2 swap fee is a known protocol parameter are admitted.
# Unknown fee schedules are skipped rather than guessed.
V2_FEE_BPS = {
    "quickswap": 30,
    "quickswap-v2": 30,
    "quickswap_v2": 30,
    "sushiswap": 30,
    "sushi": 30,
    "uniswap": 30,
    "uniswap-v2": 30,
    "uniswap_v2": 30,
}
V3_DEX_IDS = {"uniswap", "uniswap-v3", "uniswap_v3"}
FACTORY_SELECTOR = "0xc45a0155"
V2_FACTORIES = {
    "quickswap": "0x5757371414417b8c6caad45baef941abc7d3ab32",
    "quickswap-v2": "0x5757371414417b8c6caad45baef941abc7d3ab32",
    "quickswap_v2": "0x5757371414417b8c6caad45baef941abc7d3ab32",
    "sushiswap": "0xc35dadb65012ec5796536bd9864ed8773abc74c4",
    "sushi": "0xc35dadb65012ec5796536bd9864ed8773abc74c4",
    "uniswap": "0x9e5a52f57b3038f1b8eee45f28b3c1967e22799c",
    "uniswap-v2": "0x9e5a52f57b3038f1b8eee45f28b3c1967e22799c",
    "uniswap_v2": "0x9e5a52f57b3038f1b8eee45f28b3c1967e22799c",
}
UNISWAP_V3_FACTORY = "0x1f98431c8ad98523631ae4a59f267346ea31f984"
DEFAULT_NOTIONALS_USD = (0.50, 1.0, 2.0, 5.0, 10.0, 25.0)


def _addr(value):
    if not isinstance(value, str) or len(value) != 42 or not value.startswith("0x"):
        return None
    try:
        int(value[2:], 16)
        return value.lower()
    except ValueError:
        return None


def _word(data, index=0):
    if not isinstance(data, str) or not data.startswith("0x"):
        raise ValueError("malformed eth_call return data")
    raw = data[2:]
    start = index * 64
    if len(raw) < start + 64:
        raise ValueError("short eth_call return data")
    return int(raw[start:start + 64], 16)


def _address_word(data):
    return "0x" + data[-40:].lower()


def resolve_polygon_rpc():
    configured = os.getenv("POLYGON_RPC_URL")
    candidates = ([configured] if configured else []) + list(PUBLIC_POLYGON_RPCS)
    errors = []
    for url in candidates:
        try:
            if int(rpc(url, "eth_chainId"), 16) == 137:
                _RPC_VALIDATED.add(url)
                return url, "configured" if url == configured else "public_fallback"
            errors.append("chain_id_mismatch")
        except Exception as exc:
            errors.append(type(exc).__name__)
    raise RuntimeError("No usable Polygon RPC endpoint: " + ",".join(errors[-5:]))


def _rpc_read(preferred, method, params=None):
    configured=os.getenv("POLYGON_RPC_URL")
    candidates=[]
    for endpoint in ([preferred] if preferred else [])+([configured] if configured else [])+list(PUBLIC_POLYGON_RPCS):
        if endpoint and endpoint not in candidates:
            candidates.append(endpoint)
    errors=[]
    for endpoint in candidates:
        try:
            if endpoint not in _RPC_VALIDATED:
                chain=int(rpc(endpoint,"eth_chainId"),16)
                if chain!=137:
                    errors.append(endpoint+":chain_id_mismatch")
                    continue
                _RPC_VALIDATED.add(endpoint)
            result=rpc(endpoint,method,params)
            if preferred and endpoint!=preferred:
                _RPC_FAILOVERS.append(endpoint)
            return result
        except Exception as exc:
            errors.append(endpoint+":"+type(exc).__name__)
    raise RuntimeError("All Polygon RPC endpoints failed for "+method+": "+", ".join(errors[-5:]))


def _call(url, to, data, block_tag):
    return _rpc_read(url, "eth_call", [{"to": to, "data": data}, block_tag])


def _token_decimals(url, token, block_tag, cache):
    if token not in cache:
        code = _rpc_read(url, "eth_getCode", [token, block_tag])
        if not isinstance(code, str) or len(code) <= 2:
            raise ValueError("token address has no bytecode at pinned block")
        value = _word(_call(url, token, DECIMALS_SELECTOR, block_tag))
        if value > 36:
            raise ValueError("token decimals outside 0..36")
        cache[token] = value
    return cache[token]


def _token_prices(payload):
    base = _addr(payload.get("base_token_address"))
    quote = _addr(payload.get("quote_token_address"))
    try:
        base_price = Decimal(str(payload.get("base_token_price_usd")))
        quote_price = Decimal(str(payload.get("quote_token_price_usd")))
    except (InvalidOperation, TypeError):
        return {}
    if not base or not quote or base_price <= 0 or quote_price <= 0:
        return {}
    cross=payload.get("cross_source") or {}
    max_divergence=Decimal(os.getenv("OPPORTUNITY_MAX_TOKEN_PRICE_DIVERGENCE_PCT","15"))/100
    try:
        dex_price=Decimal(str(cross.get("price_usd")))
        dex_quote_price=Decimal(str(cross.get("quote_price_usd")))
        if dex_price<=0 or dex_quote_price<=0:
            return {}
        if abs(base_price-dex_price)/max(base_price,dex_price)>max_divergence:
            return {}
        if abs(quote_price-dex_quote_price)/max(quote_price,dex_quote_price)>max_divergence:
            return {}
    except (InvalidOperation, TypeError, ZeroDivisionError):
        return {}
    return {base: base_price, quote: quote_price}


def _read_pool(url, row, block_tag, decimals_cache):
    payload = row["payload"]
    pool_address = _addr(row.get("product_id"))
    if not pool_address:
        return None
    token0 = _addr(_address_word(_call(url, pool_address, TOKEN0_SELECTOR, block_tag)))
    token1 = _addr(_address_word(_call(url, pool_address, TOKEN1_SELECTOR, block_tag)))
    if not token0 or not token1 or token0 == token1:
        return None
    d0 = _token_decimals(url, token0, block_tag, decimals_cache)
    d1 = _token_decimals(url, token1, block_tag, decimals_cache)
    prices = _token_prices(payload)
    if token0 not in prices or token1 not in prices:
        return None
    dex = str((payload.get("cross_source") or {}).get("dex_id") or payload.get("dex_id") or row.get("protocol") or "").lower()
    code = _rpc_read(url, "eth_getCode", [pool_address, block_tag])
    if not isinstance(code, str) or len(code) <= 2:
        return None
    factory = _addr(_address_word(_call(url, pool_address, FACTORY_SELECTOR, block_tag)))
    expected_v2_factory = V2_FACTORIES.get(dex)
    if factory == QUICKSWAP_V3_FACTORY:
        result = {
            "address": pool_address, "token0": token0, "token1": token1,
            "decimals0": d0, "decimals1": d1, "price0_usd": prices[token0],
            "price1_usd": prices[token1], "dex_id": "quickswap-v3-algebra",
            "tvl_usd": row.get("tvl_usd"), "quote_type": "quickswap_v3_algebra",
            "fee_bps": None, "gas_estimate": None, "reserves0": None, "reserves1": None,
            "quoter": QUICKSWAP_V3_QUOTER, "source_payload": payload, "source_observed_at": row.get("source_observed_at"),
        }
        return result
    if expected_v2_factory and factory != expected_v2_factory and not (dex in V3_DEX_IDS and factory == UNISWAP_V3_FACTORY):
        return None
    if dex in V3_DEX_IDS and factory != UNISWAP_V3_FACTORY:
        return None
    result = {
        "address": pool_address, "token0": token0, "token1": token1,
        "decimals0": d0, "decimals1": d1, "price0_usd": prices[token0],
        "price1_usd": prices[token1], "dex_id": dex, "tvl_usd": row.get("tvl_usd"),
        "quote_type": None, "fee_bps": None, "gas_estimate": None,
        "reserves0": None, "reserves1": None, "source_payload": payload, "source_observed_at": row.get("source_observed_at"),
    }
    try:
        reserves = _call(url, pool_address, RESERVES_SELECTOR, block_tag)
        r0, r1 = _word(reserves, 0), _word(reserves, 1)
        if r0 <= 0 or r1 <= 0:
            return None
        fee = V2_FEE_BPS.get(dex)
        if fee is None:
            # Some DexScreener IDs have a suffix, but do not infer a fee from an
            # arbitrary name. Only exact, known IDs are admitted.
            return None
        result.update({"quote_type": "constant_product_v2", "fee_bps": fee,
                       "reserves0": r0, "reserves1": r1})
        # Reject stale or mismatched USD price metadata against the pool's own reserve ratio.
        reserve_ratio = (Decimal(r1) / (Decimal(10) ** d1)) / (Decimal(r0) / (Decimal(10) ** d0))
        external_ratio = prices[token0] / prices[token1]
        divergence = abs(reserve_ratio - external_ratio) / max(reserve_ratio, external_ratio)
        result["price_divergence_pct"] = float(divergence * 100)
        if divergence > Decimal(os.getenv("OPPORTUNITY_MAX_PRICE_DIVERGENCE_PCT", "25")) / 100:
            return None
        return result
    except Exception:
        # A Uniswap V3 pool has token0/token1 and fee(), but no getReserves().
        if dex not in V3_DEX_IDS:
            return None
    try:
        fee = _word(_call(url, pool_address, FEE_SELECTOR, block_tag))
        if fee <= 0 or fee >= 1_000_000:
            return None
        result.update({"quote_type": "uniswap_v3_quoter_v2", "fee_bps": fee / 100,
                       "quoter": UNISWAP_V3_QUOTER_V2})
        return result
    except Exception:
        return None


def _quote_v2(pool, token_in, amount_in):
    if token_in == pool["token0"]:
        reserve_in, reserve_out = pool["reserves0"], pool["reserves1"]
    elif token_in == pool["token1"]:
        reserve_in, reserve_out = pool["reserves1"], pool["reserves0"]
    else:
        return 0
    amount_with_fee = amount_in * (10_000 - int(pool["fee_bps"]))
    denominator = reserve_in * 10_000 + amount_with_fee
    if amount_in <= 0 or denominator <= 0:
        return 0
    return (amount_with_fee * reserve_out) // denominator


def _quote_v3(url, pool, token_in, token_out, amount_in, block_tag):
    # IQuoterV2 quoteExactInputSingle((address,address,uint256,uint24,uint160)).
    words = [token_in[2:].rjust(64, "0"), token_out[2:].rjust(64, "0"),
             format(amount_in, "064x"), format(int(pool["fee_bps"] * 100), "064x"),
             format(0, "064x")]
    calldata = V3_QUOTE_SELECTOR + "".join(words)
    returned = _call(url, pool["quoter"], calldata, block_tag)
    amount_out = _word(returned, 0)
    gas_estimate = _word(returned, 3)
    return amount_out, gas_estimate, {"fee_bps": pool["fee_bps"]}


def _quote_algebra(url, pool, token_in, token_out, amount_in, block_tag):
    # QuickSwap's deployed Algebra Quoter returns amountOut and the dynamic fee.
    words = [token_in[2:].rjust(64, "0"), token_out[2:].rjust(64, "0"),
             format(amount_in, "064x"), format(0, "064x")]
    returned = _call(url, pool["quoter"], ALGEBRA_QUOTE_SELECTOR + "".join(words), block_tag)
    return _word(returned, 0), 180_000, {"dynamic_fee_raw": _word(returned, 1)}


def _quote_pool(url, pool, token_in, token_out, amount_in, block_tag, cache):
    key = (pool["address"], token_in, token_out, amount_in)
    if key in cache:
        return cache[key]
    if pool["quote_type"] == "constant_product_v2":
        amount_out = _quote_v2(pool, token_in, amount_in)
        result = (amount_out, 150_000, {"fee_bps": pool["fee_bps"]})
    elif pool["quote_type"] == "quickswap_v3_algebra":
        try:
            result = _quote_algebra(url, pool, token_in, token_out, amount_in, block_tag)
        except Exception:
            result = (0, 180_000, {})
    else:
        try:
            result = _quote_v3(url, pool, token_in, token_out, amount_in, block_tag)
        except Exception:
            result = (0, 180_000, {})
    cache[key] = result
    return result


def _goplus_security(token_addresses):
    addresses = sorted(set(_addr(a) for a in token_addresses if _addr(a)))
    if not addresses:
        return {}, "empty"
    result = {}
    errors = []
    # Public GoPlus endpoint; batches remain small and no API key is required.
    for start in range(0, len(addresses), 20):
        batch = addresses[start:start + 20]
        try:
            query = urlencode({"contract_addresses": ",".join(batch)})
            data = http_json("https://api.gopluslabs.io/api/v1/token_security/137?" + query, timeout=15)
            items = data.get("result") or {}
            if isinstance(items, dict):
                for address, item in items.items():
                    if isinstance(item, dict):
                        result[address.lower()] = item
        except Exception as exc:
            errors.append(type(exc).__name__)
    return result, "partial" if errors else "ok"


def _security_grade(addresses, security):
    checks = {}
    for address in addresses:
        item = security.get(address.lower())
        if not item:
            checks[address] = {"status": "unknown"}
            continue
        def truth(value):
            return str(value).strip().lower() in ("1", "true", "yes")
        def tax(value):
            try:
                return Decimal(str(value or "0"))
            except InvalidOperation:
                return None
        buy_tax, sell_tax = tax(item.get("buy_tax")), tax(item.get("sell_tax"))
        safe = (not truth(item.get("is_honeypot")) and not truth(item.get("is_blacklisted"))
                and not truth(item.get("cannot_sell_all")) and buy_tax is not None
                and sell_tax is not None and buy_tax <= Decimal("0.01") and sell_tax <= Decimal("0.01"))
        checks[address] = {"status": "screen_pass" if safe else "screen_fail",
            "is_honeypot": item.get("is_honeypot"), "is_blacklisted": item.get("is_blacklisted"),
            "cannot_sell_all": item.get("cannot_sell_all"), "buy_tax": str(buy_tax) if buy_tax is not None else None,
            "sell_tax": str(sell_tax) if sell_tax is not None else None,
            "is_open_source": item.get("is_open_source"), "is_proxy": item.get("is_proxy"),
            "owner_change_balance": item.get("owner_change_balance")}
    return checks


def _cycles(pools, max_cycles, max_hops=2):
    """Only two-pool, same-pair, cross-DEX round trips. Never triangular routes."""
    adjacency = defaultdict(list)
    for pool in pools:
        adjacency[pool["token0"]].append((pool, pool["token1"]))
        adjacency[pool["token1"]].append((pool, pool["token0"]))
    cycles, seen = [], set()
    for start, first_edges in adjacency.items():
        for p1, mid in first_edges:
            for p2, end in adjacency.get(mid, []):
                if p1["address"] == p2["address"] or end != start:
                    continue
                if {p1["token0"], p1["token1"]} != {p2["token0"], p2["token1"]}:
                    continue
                if str(p1.get("dex_id", "")).lower() == str(p2.get("dex_id", "")).lower():
                    continue
                key = (start, p1["address"], mid, p2["address"])
                reverse = (start, p2["address"], mid, p1["address"])
                canonical = min(key, reverse)
                if canonical in seen:
                    continue
                seen.add(canonical)
                cycles.append((start, [(p1, mid), (p2, start)]))
                if len(cycles) >= max_cycles:
                    return cycles
    return cycles


def collect_opportunities(store, run_id, chain_key="polygon"):
    if chain_key != "polygon":
        return {"ok": True, "skipped": True, "reason": "On-chain cycle scanner currently Polygon-specific"}
    try:
        url, rpc_mode = resolve_polygon_rpc()
        block_number = int(_rpc_read(url, "eth_blockNumber"), 16)
        block_tag = hex(block_number)
        gas_price_wei = int(_rpc_read(url, "eth_gasPrice"), 16)
        with store.connect() as conn:
            rows = conn.execute("""SELECT DISTINCT ON (product_id)
                product_id,protocol,status,tvl_usd,payload,observed_at
                FROM protocol_observations
                WHERE chain_key='polygon'
                  AND source IN ('geckoterminal','dexscreener','dexpaprika')
                  AND observed_at > now() - interval '24 hours'
                ORDER BY product_id,observed_at DESC""").fetchall()
        candidates = []
        low_tvl=Decimal(os.getenv("OPPORTUNITY_MIN_POOL_TVL_USD","500"))
        low_volume=Decimal(os.getenv("OPPORTUNITY_MIN_POOL_VOLUME_24H_USD","250"))
        low_tx=int(os.getenv("OPPORTUNITY_MIN_POOL_TRANSACTIONS_24H","10"))
        for product_id, protocol, status, tvl, payload, source_observed_at in rows:
            if not isinstance(payload, dict):
                payload = json.loads(payload)
            tx=payload.get("transactions_24h") or {}
            activity=int(tx.get("total") or ((tx.get("buys") or 0)+(tx.get("sells") or 0)))
            try:
                liquidity = Decimal(str(tvl or 0))
                low_capital_ok=(low_tvl <= liquidity <= Decimal(os.getenv("OPPORTUNITY_SMALL_POOL_MAX_TVL_USD", "50000"))
                    and Decimal(str(payload.get("volume_usd_24h") or 0))>=low_volume
                    and activity>=low_tx)
            except (InvalidOperation, TypeError):
                low_capital_ok=False
            # Strict scope: verified, independently corroborated small Polygon pools only.
            # Candidate status never bypasses liquidity/activity bounds.
            if not low_capital_ok:
                continue
            if payload.get("contract_verification", {}).get("status") != "verified":
                continue
            if not payload.get("cross_source", {}).get("corroborated"):
                continue
            candidates.append({"product_id": product_id, "protocol": protocol, "status": status,
                               "tvl_usd": tvl, "payload": payload, "source_observed_at": source_observed_at})
        max_pools = max(2, min(500, int(os.getenv("OPPORTUNITY_MAX_POOLS", "200"))))
        # Prioritise low-liquidity pools with measured short-window price movement.
        def pool_rank(row):
            payload = row.get("payload") or {}
            changes = (payload.get("cross_source") or {}).get("price_change_pct") or {}
            vals = []
            for key in ("m5", "h1", "h6", "h24"):
                try:
                    vals.append(abs(float(changes.get(key) or 0)))
                except (TypeError, ValueError):
                    pass
            volatility = max(vals) if vals else -1.0
            liquidity = float(row.get("tvl_usd") or 1e30)
            small_pool = 1 if liquidity <= float(os.getenv("OPPORTUNITY_SMALL_POOL_MAX_TVL_USD", "50000")) else 0
            return (small_pool, volatility, -liquidity)
        candidates = sorted(candidates, key=pool_rank, reverse=True)[:max_pools]
        decimals_cache = {}
        pools, pool_errors = [], []
        for row in candidates:
            try:
                pool = _read_pool(url, row, block_tag, decimals_cache)
                if pool:
                    pools.append(pool)
            except Exception as exc:
                pool_errors.append(row["product_id"] + ":" + type(exc).__name__)
        if len(pools) < 2:
            summary = {"ok": True, "rpc_mode": rpc_mode, "block_number": block_number,
                "candidate_pools": len(candidates), "quoteable_pools": len(pools),
                "cycles_tested": 0, "opportunities": 0, "reason": "Fewer than two independently verified, quoteable pools"}
            store.artifact(run_id, "opportunity_scan_summary", "polygon-opportunity-scan.json",
                           json.dumps(summary, sort_keys=True))
            return summary

        token_addresses = [t for p in pools for t in (p["token0"], p["token1"])]
        security, security_source_status = _goplus_security(token_addresses)
        security_checks = _security_grade(token_addresses, security)
        price_response = http_json("https://coins.llama.fi/prices/current/" + POLYGON_NATIVE_PRICE_ID, timeout=15)
        native_coin = (price_response.get("coins") or {}).get(POLYGON_NATIVE_PRICE_ID) or {}
        native_price = Decimal(str(native_coin.get("price") or "0"))
        if native_price <= 0:
            raise ValueError("DefiLlama current POL price unavailable; refusing USD gas conversion")

        notional_values = [float(x.strip()) for x in os.getenv(
            "OPPORTUNITY_NOTIONALS_USD", ",".join(str(x) for x in DEFAULT_NOTIONALS_USD)).split(",")
            if x.strip()]
        notional_values = sorted(set(x for x in notional_values if math.isfinite(x) and 0.001 <= x <= 1000))
        if not notional_values:
            notional_values = list(DEFAULT_NOTIONALS_USD)
        cycles = _cycles(pools, max(1, min(20000, int(os.getenv("OPPORTUNITY_MAX_CYCLES", "5000")))),
                         max_hops=2)
        # Defensive invariant: every simulated route is exactly two pools on two distinct DEXes.
        cycles = [(start, hops) for start, hops in cycles
                  if len(hops) == 2
                  and hops[0][0]["address"] != hops[1][0]["address"]
                  and str(hops[0][0].get("dex_id", "")).lower() != str(hops[1][0].get("dex_id", "")).lower()
                  and {hops[0][0]["token0"], hops[0][0]["token1"]} == {hops[1][0]["token0"], hops[1][0]["token1"]}]
        quote_cache, observations = {}, []
        max_results = max(1, min(200, int(os.getenv("OPPORTUNITY_MAX_RESULTS", "100"))))
        for start_token, hops in cycles:
            token_meta = next((p for p in pools if start_token in (p["token0"], p["token1"])), None)
            if not token_meta:
                continue
            start_decimals = token_meta["decimals0"] if start_token == token_meta["token0"] else token_meta["decimals1"]
            start_price = token_meta["price0_usd"] if start_token == token_meta["token0"] else token_meta["price1_usd"]
            security_for_route = [start_token] + [target for _, target in hops]
            route_security = [security_checks.get(a, {"status": "unknown"}) for a in security_for_route]
            for notional in notional_values:
                amount_in = int((Decimal(str(notional)) / start_price) * (Decimal(10) ** start_decimals))
                if amount_in <= 0:
                    continue
                amount = amount_in
                gas_estimates = []
                fee_evidence = []
                valid = True
                current_token = start_token
                for pool, next_token in hops:
                    quoted, gas_estimate, fee_data = _quote_pool(url, pool, current_token, next_token, amount, block_tag, quote_cache)
                    if quoted <= 0:
                        valid = False
                        break
                    amount = quoted
                    gas_estimates.append(gas_estimate)
                    fee_evidence.append(fee_data)
                    current_token = next_token
                if not valid or current_token != start_token:
                    continue
                final_usd = (Decimal(amount) / (Decimal(10) ** start_decimals)) * start_price
                gross_usd = final_usd - Decimal(str(notional))
                # Conservative execution envelope: one transaction intrinsic cost plus 25% gas margin.
                gas_units = 21_000 + sum(max(140_000, int(x)) for x in gas_estimates)
                gas_units = int(gas_units * 1.25)
                gas_native = (Decimal(gas_price_wei) * gas_units) / Decimal(10**18)
                gas_usd = gas_native * native_price
                uncertainty_buffer = max(Decimal(0), gross_usd) * Decimal("0.25")
                net_usd = gross_usd - gas_usd - uncertainty_buffer
                token_screen_ok = all(x.get("status") == "screen_pass" for x in route_security)
                status = "indicative_positive" if net_usd > 0 else "negative_after_costs"
                route = [{"pool": p["address"], "dex": p["dex_id"], "type": p["quote_type"],
                          "fee_bps": fee_evidence[i].get("fee_bps"),
                          "dynamic_fee_raw": fee_evidence[i].get("dynamic_fee_raw"),
                          "token_out": target} for i, (p, target) in enumerate(hops)]
                identity = json.dumps([block_number, start_token, route, notional], sort_keys=True)
                product_id = hashlib.sha256(identity.encode()).hexdigest()
                payload = {
                    "kind": "cycle_arbitrage", "chain_id": 137, "block_number": block_number,
                    "block_tag": block_tag, "rpc_mode": rpc_mode, "rpc_failover_endpoints": sorted(set(x.split("/")[2] for x in _RPC_FAILOVERS)), "market_observation_at": str(token_meta.get("source_observed_at")),
                    "token_price_source": "GeckoTerminal, with DexScreener base-token cross-check where available",
                    "start_token": start_token,
                    "start_token_decimals": start_decimals, "start_token_price_usd": str(start_price),
                    "notional_usd": notional, "amount_in_base_units": str(amount_in),
                    "amount_in_original_base_units": str(amount_in), "amount_out_base_units": str(amount),
                    "route": route, "route_hops": len(hops), "gross_profit_usd": str(gross_usd),
                    "gas_price_wei": str(gas_price_wei), "gas_units_estimate_with_buffer": gas_units,
                    "gas_cost_native": str(gas_native), "gas_cost_usd": str(gas_usd),
                    "uncertainty_buffer_usd": str(uncertainty_buffer), "net_profit_estimate_usd": str(net_usd),
                    "net_return_pct": str((net_usd / Decimal(str(notional))) * 100),
                    "token_security_source": "GoPlus public token security API",
                    "token_security_source_status": security_source_status,
                    "token_security": route_security, "token_screen_pass": token_screen_ok,
                    "execution_eligible": False,
                    "execution_blockers": ["No end-to-end router calldata simulation",
                        "Token security is a screening signal, not a guarantee",
                        "No measured transfer-tax/fee-on-transfer behaviour",
                        "No wallet-specific balance/allowance validation",
                        "No private transaction / MEV protection assessment"],
                    "quote_method": "pinned-block on-chain pool quotes; V2 reserve math, Uniswap V3 QuoterV2, or QuickSwap Algebra Quoter eth_call",
                    "quote_cache_key": str(block_number),
                    "note": "Indicative cycle result only. Never broadcast without exact router simulation and fresh re-quote."
                }
                observations.append({"source": "cycle-arbitrage", "chain_key": "polygon",
                    "protocol": "kratos-cycle-scanner", "product_id": product_id,
                    "contract_address": hops[0][0]["address"], "status": status,
                    "tvl_usd": None, "payload": payload})
        observations.sort(key=lambda x: Decimal(x["payload"]["net_profit_estimate_usd"]), reverse=True)
        observations = observations[:max_results]
        persisted = store.protocol_observations(run_id, observations) if observations else 0
        positives = [x for x in observations if x["status"] == "indicative_positive"]
        summary = {"ok": True, "chain_key": "polygon", "chain_id": 137, "block_number": block_number,
            "rpc_mode": rpc_mode, "rpc_failover_endpoints": sorted(set(x.split("/")[2] for x in _RPC_FAILOVERS)), "candidate_pools": len(candidates), "quoteable_pools": len(pools),
            "quote_types": {kind: sum(1 for p in pools if p["quote_type"] == kind)
                            for kind in sorted(set(p["quote_type"] for p in pools))},
            "cycles_tested": len(cycles), "sizes_tested": len(notional_values),
            "opportunities": len(positives), "positive_estimates": len(positives),
            "top_net_estimate_usd": positives[0]["payload"]["net_profit_estimate_usd"] if positives else None,
            "persisted": persisted, "token_security_source_status": security_source_status,
            "pool_read_errors": pool_errors[:20], "native_price_usd": str(native_price),
            "gas_price_wei": str(gas_price_wei), "notionals_usd": notional_values,
            "execution_eligible": 0,
            "interpretation": "Positive estimates are not execution-ready. Transfer taxes, router calldata, full fork simulation, wallet constraints, and MEV remain hard gates."}
        store.artifact(run_id, "opportunity_scan_summary", "polygon-opportunity-scan.json",
                       json.dumps(summary, sort_keys=True))
        return summary
    except Exception as exc:
        error = type(exc).__name__ + ": " + str(exc)[:400]
        store.artifact(run_id, "opportunity_scan_error", "polygon-opportunity-scan-error.txt", error)
        return {"ok": False, "error": error}
