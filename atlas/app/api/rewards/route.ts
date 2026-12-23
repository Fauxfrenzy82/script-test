import { db, errorResponse, json } from '@/lib/db';
import { getLiveGasSnapshot } from '@/lib/gas';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

let cached: { at: number; body: any } | null = null;

export async function GET() {
  if (cached && Date.now() - cached.at < 30000) return json(cached.body);

  try {
    const sql = db();
    const [campaigns, latestClaimCheck, claimEconomics, recentRewards, liveGas] = await Promise.all([
      sql.unsafe(`
        SELECT count(*)::int AS records,
               count(DISTINCT reward_id)::int AS reward_ids,
               count(*) FILTER (WHERE end_at IS NULL OR end_at > now())::int AS not_expired,
               max(observed_at) AS latest
        FROM rewards.reward_observations
        WHERE chain_key='polygon' AND source='merkl'
      `),
      sql.unsafe(`
        SELECT checked_at, status, reward_record_count, claimable_count, total_usd_estimate::text
        FROM rewards.claim_checks
        WHERE chain_key='polygon' AND source='merkl'
        ORDER BY checked_at DESC
        LIMIT 1
      `),
      sql.unsafe(`
        SELECT count(*)::int AS assessments,
               count(*) FILTER (WHERE verdict='net_positive_claim')::int AS positive_claims,
               sum(gross_reward_usd)::text AS gross_reward_usd,
               sum(gas_cost_usd)::text AS gas_cost_usd,
               sum(net_claim_value_usd)::text AS net_claim_value_usd,
               max(assessed_at) AS latest
        FROM rewards.claim_profitability_assessments
        WHERE chain_key='polygon' AND source='merkl'
      `),
      sql.unsafe(`
        SELECT reward_id, protocol, reward_kind, status, reward_token_symbol,
               amount_units::text AS amount_units, amount_usd::text AS amount_usd,
               apr::text AS apr, tvl_usd::text AS tvl_usd, start_at, end_at,
               eligibility_status, observed_at
        FROM rewards.reward_observations
        WHERE chain_key='polygon' AND source='merkl'
        ORDER BY observed_at DESC
        LIMIT 20
      `),
      getLiveGasSnapshot('polygon').catch(() => null),
    ]);

    const check = latestClaimCheck[0] || null;
    const economics = claimEconomics[0] || {};
    const assessmentCount = Number(economics.assessments || 0);
    const body = {
      ok: true,
      generatedAt: new Date().toISOString(),
      scope: { chain: 'polygon', chainId: 137, source: 'Merkl' },
      campaigns: campaigns[0] || {},
      latestClaimCheck: check,
      claimEconomics: {
        assessments: assessmentCount,
        positiveClaims: Number(economics.positive_claims || 0),
        grossRewardUsd: assessmentCount ? economics.gross_reward_usd : null,
        gasCostUsd: assessmentCount ? economics.gas_cost_usd : null,
        netClaimValueUsd: assessmentCount ? economics.net_claim_value_usd : null,
        latest: economics.latest || null,
      },
      claimableValueUsd: check && Number(check.claimable_count || 0) > 0
        ? check.total_usd_estimate
        : null,
      claimableRecords: Number(check?.claimable_count || 0),
      recentRewards,
      liveGas,
      policy: {
        maxGasGwei: 300,
        executionEnabled: false,
        beefyResearchEnabled: false,
        scope: 'Polygon Merkl only',
        noClaimIsNotZeroProfit: true,
      },
      interpretation: check?.status === 'no_records_returned'
        ? 'The latest Polygon wallet check returned no claimable Merkl records. Claim gas and net claim value are therefore not estimated.'
        : 'Only source-confirmed wallet claimables are included. Gross reward, exact claim gas and net value remain separate fields.',
    };
    cached = { at: Date.now(), body };
    return json(body);
  } catch (error) {
    return errorResponse(error);
  }
}
