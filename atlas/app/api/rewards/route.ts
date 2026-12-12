import { db, json, errorResponse } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  try {
    const sql = db();
    const [summary, assessments, latest, history] = await Promise.all([
      sql.unsafe(`
        SELECT
          count(*)::int AS assessments,
          count(DISTINCT run_id)::int AS runs,
          count(*) FILTER (WHERE verdict = 'positive_estimate_after_gas_not_authorization')::int AS positive_estimates,
          count(*) FILTER (WHERE verdict = 'non_positive_after_gas')::int AS non_positive_estimates,
          count(*) FILTER (WHERE claimability_status = 'claimable_confirmed_by_api')::int AS confirmed_claims,
          count(*) FILTER (WHERE simulation_status = 'eth_call_and_gas_estimate_passed')::int AS simulations_passed,
          count(*) FILTER (WHERE simulation_status IS DISTINCT FROM 'eth_call_and_gas_estimate_passed')::int AS simulations_blocked,
          COALESCE(sum(gross_reward_usd) FILTER (WHERE run_id = (
            SELECT run_id FROM rewards.claim_profitability_assessments
            WHERE chain_key = 'polygon' AND source = 'merkl'
            ORDER BY assessed_at DESC, claim_assessment_id DESC LIMIT 1
          )), 0)::numeric AS gross_reward_usd,
          COALESCE(sum(gas_cost_native) FILTER (WHERE run_id = (
            SELECT run_id FROM rewards.claim_profitability_assessments
            WHERE chain_key = 'polygon' AND source = 'merkl'
            ORDER BY assessed_at DESC, claim_assessment_id DESC LIMIT 1
          )), 0)::numeric AS gas_cost_native,
          COALESCE(sum(gas_cost_usd) FILTER (WHERE run_id = (
            SELECT run_id FROM rewards.claim_profitability_assessments
            WHERE chain_key = 'polygon' AND source = 'merkl'
            ORDER BY assessed_at DESC, claim_assessment_id DESC LIMIT 1
          )), 0)::numeric AS gas_cost_usd,
          COALESCE(sum(net_claim_value_usd) FILTER (WHERE run_id = (
            SELECT run_id FROM rewards.claim_profitability_assessments
            WHERE chain_key = 'polygon' AND source = 'merkl'
            ORDER BY assessed_at DESC, claim_assessment_id DESC LIMIT 1
          )), 0)::numeric AS net_claim_value_usd,
          max(assessed_at) AS last_assessed_at,
          count(DISTINCT wallet_address)::int AS wallets,
          count(DISTINCT token_address)::int AS reward_tokens
        FROM rewards.claim_profitability_assessments
        WHERE chain_key = 'polygon' AND source = 'merkl'
      `),
      sql.unsafe(`
        SELECT claim_assessment_id, run_id, assessed_at, wallet_address,
          source, chain_key, reward_id, token_address, token_symbol, token_decimals,
          amount_raw, amount_units, token_price_usd, gross_reward_usd,
          gas_price_wei, gas_units, gas_cost_native, native_price_usd,
          gas_cost_usd, net_claim_value_usd, claimability_status,
          simulation_status, verdict, evidence
        FROM rewards.claim_profitability_assessments
        WHERE chain_key = 'polygon' AND source = 'merkl'
        ORDER BY assessed_at DESC, claim_assessment_id DESC
        LIMIT 100
      `),
      sql.unsafe(`
        SELECT claim_assessment_id, run_id, assessed_at, wallet_address,
          token_symbol, amount_units, gross_reward_usd, gas_cost_native,
          gas_cost_usd, net_claim_value_usd, claimability_status,
          simulation_status, verdict, evidence
        FROM rewards.claim_profitability_assessments
        WHERE chain_key = 'polygon' AND source = 'merkl'
        ORDER BY assessed_at DESC, claim_assessment_id DESC
        LIMIT 1
      `),
      sql.unsafe(`
        WITH daily AS (
          SELECT DISTINCT ON (date_trunc('day', assessed_at), reward_id, token_address)
            date_trunc('day', assessed_at) AS day, reward_id, token_address,
            gross_reward_usd, gas_cost_usd, net_claim_value_usd, verdict
          FROM rewards.claim_profitability_assessments
          WHERE chain_key = 'polygon' AND source = 'merkl'
            AND assessed_at > now() - interval '30 days'
          ORDER BY date_trunc('day', assessed_at), reward_id, token_address,
            assessed_at DESC, claim_assessment_id DESC
        )
        SELECT day, count(*)::int AS reward_rows,
          count(*) FILTER (WHERE verdict = 'positive_estimate_after_gas_not_authorization')::int AS positive,
          COALESCE(sum(gross_reward_usd), 0)::numeric AS gross_usd,
          COALESCE(sum(gas_cost_usd), 0)::numeric AS gas_usd,
          COALESCE(sum(net_claim_value_usd), 0)::numeric AS net_usd
        FROM daily GROUP BY day ORDER BY day DESC LIMIT 30
      `)
    ]);
    const totals = summary[0] || {};
    return json({
      ok: true,
      scope: { chain: 'polygon', chain_id: 137, source: 'merkl', execution_enabled: false },
      summary: totals,
      latest: latest[0] || null,
      assessments,
      history,
      empty: Number(totals.assessments || 0) === 0,
      interpretation: {
        gross: 'Latest run snapshot total of wallet-specific newly claimable reward valuations; not campaign budgets or APR.',
        gas: 'Latest run snapshot gas estimate from claim simulation, denominated in POL and USD.',
        net: 'Latest run snapshot gross reward valuation minus estimated claim gas. Not realized profit.',
        repeatChecks: 'Headline value uses only the latest run. Daily history deduplicates each reward/token to its latest assessment that day; repeated checks are never added as new income.',
        execution: 'Read-only simulation. No transaction is signed or broadcast.'
      }
    });
  } catch (e) {
    return errorResponse(e);
  }
}
