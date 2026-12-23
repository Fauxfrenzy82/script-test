import { db, json, errorResponse } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const ACTIVE_EVIDENCE_TYPES = [
  'morpho_liquidation_planner',
  'morpho_polygon_readiness',
  'reward_intelligence_summary',
  'wallet_diagnostic',
  'morpho_scan_error',
  'morpho_event_index_error',
  'morpho_market_skip',
  'scheduled_layer_summary',
  'scheduled_layer_error',
  'run_summary',
  'advanced_research_summary',
  'gas_intelligence_summary',
];

const activeTypesSql = ACTIVE_EVIDENCE_TYPES.map((type) => "'" + type + "'").join(',');

export async function GET(request: Request) {
  try {
    const id = new URL(request.url).searchParams.get('id');
    if (id && /^\\d+$/.test(id)) {
      const rows = await db().unsafe(
        "SELECT a.artifact_id,a.run_id,a.observed_at,a.artifact_type,a.artifact_name,a.content_sha256,a.byte_length,a.content_text " +
        "FROM raw_artifacts a JOIN research_runs r ON r.run_id=a.run_id " +
        "WHERE a.artifact_id=" + id +
        " AND r.config_public->>'ACTIVE_CHAIN'='polygon' " +
        "AND a.artifact_type IN (" + activeTypesSql + ") " +
        "ORDER BY a.observed_at DESC LIMIT 1"
      );
      return rows[0] ? json({ ok: true, artifact: rows[0] }) : json({ ok: false, error: 'Artifact not found in active Polygon evidence' }, 404);
    }

    const rows = await db().unsafe(`
      WITH ranked AS (
        SELECT a.artifact_id,a.run_id,a.observed_at,a.artifact_type,a.artifact_name,
               a.content_sha256,a.byte_length,
               row_number() OVER (PARTITION BY a.artifact_type ORDER BY a.observed_at DESC) AS type_rank
        FROM raw_artifacts a
        JOIN research_runs r ON r.run_id=a.run_id
        WHERE r.config_public->>'ACTIVE_CHAIN'='polygon'
          AND a.artifact_type IN (${activeTypesSql})
      )
      SELECT artifact_id,run_id,observed_at,artifact_type,artifact_name,content_sha256,byte_length
      FROM ranked
      WHERE (artifact_type='scheduled_layer_summary' AND type_rank<=12)
         OR (artifact_type='reward_intelligence_summary' AND type_rank<=12)
         OR (artifact_type IN ('morpho_liquidation_planner','morpho_polygon_readiness','wallet_diagnostic') AND type_rank<=8)
         OR (artifact_type IN ('morpho_scan_error','morpho_event_index_error','morpho_market_skip','scheduled_layer_error','run_summary','advanced_research_summary','gas_intelligence_summary') AND type_rank<=6)
      ORDER BY observed_at DESC
      LIMIT 60
    `);
    return json({ ok: true, scope: { chain: 'polygon', chainId: 137 }, artifacts: rows });
  } catch (error) {
    return errorResponse(error);
  }
}
