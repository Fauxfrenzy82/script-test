import { db, errorResponse, json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

let cached: { at: number; body: any } | null = null;

export async function GET() {
  if (cached && Date.now() - cached.at < 30000) return json(cached.body);

  try {
    const sql = db();
    const [
      markets,
      marketTiers,
      highRiskMarkets,
      borrowers,
      protocols,
      protocolSummary,
      candidates,
      freshCandidates,
      plans,
      recentPlans,
      simulations,
      attempts,
      liquidationHistory,
      topLiquidators,
      topMarkets,
    ] = await Promise.all([
      sql.unsafe(`
        SELECT count(*)::int AS total_markets,
               count(*) FILTER (WHERE last_seen_at > now()-interval '24 hours')::int AS seen_24h,
               count(DISTINCT loan_token)::int AS loan_tokens,
               count(DISTINCT collateral_token)::int AS collateral_tokens,
               max(last_seen_at) AS latest
        FROM morpho_market_inventory
        WHERE chain_id=137
      `),
      sql.unsafe(`
        SELECT lltv_tier, count(*)::int AS markets
        FROM morpho_market_inventory
        WHERE chain_id=137
        GROUP BY lltv_tier
        ORDER BY lltv_tier
      `),
      sql.unsafe(`
        SELECT market_id,loan_token,collateral_token,lltv_tier,lltv_wad::text AS lltv_wad,
               listed,last_seen_at
        FROM morpho_market_inventory
        WHERE chain_id=137 AND lltv_tier IN ('medium','high','very_high')
        ORDER BY CASE lltv_tier WHEN 'very_high' THEN 3 WHEN 'high' THEN 2 ELSE 1 END DESC,
                 lltv_wad DESC
        LIMIT 25
      `),
      sql.unsafe(`
        SELECT count(*)::int AS active_borrowers,
               count(DISTINCT b.market_id)::int AS active_markets,
               count(*) FILTER (WHERE b.updated_at > now()-interval '30 minutes')::int AS recently_updated
        FROM morpho_known_borrowers b
        WHERE b.active=true
          AND EXISTS (
            SELECT 1 FROM morpho_market_inventory m
            WHERE m.market_id=b.market_id AND m.chain_id=137
          )
      `),
      sql.unsafe(`
        SELECT protocol_name, adapter_family, liquidation_model, discovery_mode,
               adapter_status, borrower_scan_enabled, execution_enabled, tvl_usd, observed_at
        FROM protocol_catalog
        WHERE chain_id=137 AND borrower_scan_enabled=true
        ORDER BY tvl_usd DESC NULLS LAST, protocol_name
      `),
      sql.unsafe(`
        SELECT count(*)::int AS total_targets,
               count(*) FILTER (WHERE borrower_scan_enabled)::int AS borrower_scanners,
               count(*) FILTER (WHERE adapter_status='borrower_discovery_partial')::int AS partial_adapters,
               count(*) FILTER (WHERE adapter_status='metadata_integrated_deployment_unverified')::int AS metadata_only,
               count(*) FILTER (WHERE adapter_status='historical_only')::int AS historical_only,
               count(*) FILTER (WHERE execution_enabled)::int AS execution_enabled
        FROM protocol_catalog
        WHERE chain_id=137
      `),
      sql.unsafe(`
        SELECT c.status, c.is_healthy, count(*)::int AS records,
               count(*) FILTER (WHERE c.observed_at > now()-interval '30 minutes')::int AS fresh,
               count(*) FILTER (WHERE c.observed_at <= now()-interval '30 minutes')::int AS stale,
               max(c.observed_at) AS latest
        FROM morpho_liquidation_candidates c
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
        GROUP BY c.status,c.is_healthy
        ORDER BY records DESC
      `),
      sql.unsafe(`
        SELECT c.market_id, c.borrower_address,
               c.evidence->'loan_token'->>'symbol' AS debt_token,
               ((c.evidence->'health'->>'borrowed_assets')::numeric /
                 power(10::numeric,(c.evidence->'loan_token'->>'decimals')::int))::text AS debt_units,
               ((c.evidence->'health'->>'max_borrow_assets')::numeric /
                 power(10::numeric,(c.evidence->'loan_token'->>'decimals')::int))::text AS max_borrow_units,
               c.observed_at, c.verified_block::text AS verified_block
        FROM morpho_liquidation_candidates c
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
          AND c.status='unhealthy_candidate'
          AND c.is_healthy=false
          AND c.observed_at > now()-interval '30 minutes'
        ORDER BY ((c.evidence->'health'->>'max_borrow_assets')::numeric /
                  power(10::numeric,(c.evidence->'loan_token'->>'decimals')::int)) DESC
        LIMIT 25
      `),
      sql.unsafe(`
        SELECT p.status, count(*)::int AS plans,
               count(*) FILTER (WHERE p.gross_profit_usd>0)::int AS gross_positive,
               count(*) FILTER (WHERE p.net_profit_usd>0)::int AS net_positive,
               max(p.gross_profit_usd)::text AS max_gross_usd,
               max(p.net_profit_usd)::text AS max_net_usd,
               max(p.gas_cost_usd)::text AS max_gas_usd,
               max(p.created_at) AS latest
        FROM morpho_liquidation_plans p
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
        GROUP BY p.status
        ORDER BY plans DESC
      `),
      sql.unsafe(`
        SELECT p.plan_id::text AS plan_id, p.market_id, p.borrower_address,
               p.repay_bps, p.status, p.gross_profit_usd::text AS gross_profit_usd,
               p.gas_cost_usd::text AS gas_cost_usd, p.net_profit_usd::text AS net_profit_usd,
               p.gas_price_wei::text AS gas_price_wei,
               p.gas_limit_estimate::text AS gas_limit_estimate, p.created_at,
               COALESCE(p.evidence->'loan_token'->>'symbol', c.evidence->'loan_token'->>'symbol') AS debt_token
        FROM morpho_liquidation_plans p
        JOIN morpho_market_inventory m USING (market_id)
        LEFT JOIN LATERAL (
          SELECT evidence FROM morpho_liquidation_candidates
          WHERE market_id=p.market_id AND lower(borrower_address)=lower(p.borrower_address)
          ORDER BY observed_at DESC LIMIT 1
        ) c ON true
        WHERE m.chain_id=137
        ORDER BY p.created_at DESC
        LIMIT 30
      `),
      sql.unsafe(`
        SELECT s.status, count(*)::int AS simulations,
               count(*) FILTER (WHERE s.estimated_net_profit_usd>0)::int AS positive_net,
               max(s.estimated_net_profit_usd)::text AS max_net_usd,
               max(s.created_at) AS latest
        FROM morpho_liquidation_simulations s
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
        GROUP BY s.status
        ORDER BY simulations DESC
      `),
      sql.unsafe(`
        SELECT a.status, count(*)::int AS attempts,
               count(*) FILTER (WHERE a.net_profit_usd>0)::int AS positive_realized,
               max(a.net_profit_usd)::text AS max_net_usd,
               max(a.created_at) AS latest
        FROM morpho_liquidation_attempts a
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
        GROUP BY a.status
        ORDER BY attempts DESC
      `),
      sql.unsafe(`
        SELECT count(*)::int AS liquidation_events,
               count(DISTINCT e.market_id)::int AS markets,
               count(DISTINCT e.borrower_address)::int AS borrowers,
               count(DISTINCT lower(e.event_data->>'caller_address'))::int AS liquidators,
               max(e.indexed_block)::text AS latest_block
        FROM morpho_market_events e
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137 AND e.event_type='liquidate'
      `),
      sql.unsafe(`
        SELECT lower(e.event_data->>'caller_address') AS address,
               count(*)::int AS liquidations,
               count(DISTINCT e.market_id)::int AS markets,
               count(DISTINCT e.borrower_address)::int AS borrowers,
               max(e.indexed_block)::text AS latest_block
        FROM morpho_market_events e
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137
          AND e.event_type='liquidate'
          AND e.event_data ? 'caller_address'
        GROUP BY 1
        ORDER BY liquidations DESC
        LIMIT 10
      `),
      sql.unsafe(`
        SELECT e.market_id, m.loan_token, m.collateral_token,
               count(*)::int AS liquidations,
               count(DISTINCT lower(e.event_data->>'caller_address'))::int AS liquidators,
               count(DISTINCT e.borrower_address)::int AS borrowers,
               max(e.indexed_block)::text AS latest_block
        FROM morpho_market_events e
        JOIN morpho_market_inventory m USING (market_id)
        WHERE m.chain_id=137 AND e.event_type='liquidate'
        GROUP BY e.market_id,m.loan_token,m.collateral_token
        ORDER BY liquidations DESC
        LIMIT 10
      `),
    ]);

    const body = {
      ok: true,
      generatedAt: new Date().toISOString(),
      scope: { chain: 'polygon', chainId: 137, protocol: 'Morpho Blue' },
      markets: markets[0] || {},
      marketTiers,
      highRiskMarkets,
      borrowers: borrowers[0] || {},
      protocols,
      protocolSummary: protocolSummary[0] || {},
      candidates,
      freshCandidates,
      plans,
      recentPlans,
      simulations,
      attempts,
      liquidationHistory: liquidationHistory[0] || {},
      topLiquidators,
      topMarkets,
      policy: {
        maxGasGwei: 300,
        researchContinuesAboveGasCap: true,
        staleCandidatesReverifiedOnChain: true,
        liveExecutionEnabled: false,
      },
    };
    cached = { at: Date.now(), body };
    return json(body);
  } catch (error) {
    return errorResponse(error);
  }
}
