import { db, json, errorResponse } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  try {
    const sql = db();
    const [runs, catalogue, sims, economics, rpc, latest, lastCompletedRun] = await Promise.all([
      sql.unsafe(`
        SELECT count(*)::int AS total,
               count(*) FILTER (WHERE status='completed')::int AS completed,
               count(*) FILTER (WHERE status='completed_partial')::int AS partial,
               count(*) FILTER (WHERE status='completed_with_errors')::int AS with_errors,
               count(*) FILTER (WHERE status='failed')::int AS failed,
               count(*) FILTER (WHERE status='interrupted')::int AS interrupted,
               max(finished_at) AS latest_finished,
               min(started_at) AS first_started
        FROM research_runs
        WHERE config_public->>'ACTIVE_CHAIN'='polygon'
      `),
      sql.unsafe(`
        SELECT count(*)::int AS observations,
               count(DISTINCT (source,product_id))::int AS distinct_source_products,
               count(DISTINCT product_id)::int AS distinct_product_ids,
               count(DISTINCT source)::int AS sources,
               count(*) FILTER (WHERE tvl_usd IS NULL)::int AS tvl_missing,
               count(*) FILTER (WHERE tvl_usd=0)::int AS tvl_zero,
               count(*) FILTER (WHERE tvl_usd>0)::int AS tvl_positive,
               count(*) FILTER (WHERE status ILIKE '%eol%' OR status ILIKE '%end%')::int AS marked_ended
        FROM protocol_observations
        WHERE chain_key='polygon'
      `),
      sql.unsafe(`
        SELECT count(*)::int AS total,
               count(*) FILTER (WHERE outcome='passed')::int AS passed,
               count(*) FILTER (WHERE outcome='passed_no_candidate')::int AS passed_no_candidate,
               count(*) FILTER (WHERE outcome='failed')::int AS failed,
               count(*) FILTER (WHERE outcome='error')::int AS errors,
               count(*) FILTER (WHERE outcome='skipped')::int AS skipped
        FROM simulation_results
        WHERE chain_key='polygon'
      `),
      sql.unsafe(`
        SELECT estimate_id, opportunity_key, chain_key, protocol, gross_revenue_usd,
               gas_cost_usd, net_profit_usd, evidence_grade, observed_at, assumptions
        FROM economic_estimates
        WHERE chain_key='polygon'
        ORDER BY observed_at DESC
        LIMIT 5
      `),
      sql.unsafe(`
        SELECT DISTINCT ON (chain_key) chain_key, expected_chain_id, actual_chain_id,
               success, latency_ms, block_number, block_timestamp, observed_at,
               endpoint_label, error_class, error_message
        FROM rpc_observations
        WHERE chain_key='polygon'
        ORDER BY chain_key, observed_at DESC
      `),
      sql.unsafe(`
        SELECT run_id, started_at, finished_at, status, git_sha, error_summary,
               EXTRACT(EPOCH FROM (finished_at-started_at))::int AS duration_seconds
        FROM research_runs
        WHERE config_public->>'ACTIVE_CHAIN'='polygon'
        ORDER BY started_at DESC
        LIMIT 1
      `),
      sql.unsafe(`
        SELECT run_id, started_at, finished_at, status
        FROM research_runs
        WHERE finished_at IS NOT NULL
          AND status IN ('completed','completed_partial')
          AND config_public->>'ACTIVE_CHAIN'='polygon'
        ORDER BY started_at DESC
        LIMIT 1
      `),
    ]);

    return json({
      ok: true,
      generatedAt: new Date().toISOString(),
      scope: { chain: 'polygon', chainId: 137 },
      runs: runs[0],
      catalogue: catalogue[0],
      simulations: sims[0],
      economics,
      rpc,
      latestRun: latest[0] ?? null,
      lastCompletedRun: lastCompletedRun[0] ?? null,
      interpretation: {
        protocolObservationsAreSnapshots: true,
        distinctProductCountIsNotDiscoveryCount: true,
        tvlIsNotPoolDepth: true,
        forkPassIsNotProfitability: true,
        crossChainSourcesExcluded: true,
      },
    });
  } catch (error) {
    return errorResponse(error);
  }
}
