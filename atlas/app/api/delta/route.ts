import { db, json, errorResponse } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  try {
    const sql = db();
    const result = await sql.unsafe(`
      WITH ordered AS (
        SELECT run_id, started_at,
               row_number() OVER (ORDER BY started_at DESC) AS rn
        FROM research_runs
        WHERE finished_at IS NOT NULL
          AND status IN ('completed','completed_partial')
          AND config_public->>'ACTIVE_CHAIN'='polygon'
          AND config_public->>'RESEARCH_LAYER'='discovery'
        ORDER BY started_at DESC
        LIMIT 2
      ),
      pair AS (
        SELECT max(run_id::text) FILTER (WHERE rn=1)::uuid AS current_run,
               max(run_id::text) FILTER (WHERE rn=2)::uuid AS prior_run,
               max(started_at) FILTER (WHERE rn=1) AS current_at,
               max(started_at) FILTER (WHERE rn=2) AS prior_at
        FROM ordered
      ),
      current_obs AS (
        SELECT DISTINCT ON (source,COALESCE(chain_key,''),COALESCE(product_id,''))
               source,chain_key,product_id,payload_sha256
        FROM protocol_observations,pair
        WHERE run_id=pair.current_run AND chain_key='polygon'
          AND source IN ('morpho-blue-market','morpho-polygon-contracts','defillama-polygon-lending','kratos-live-scan','gas-intelligence')
        ORDER BY source,COALESCE(chain_key,''),COALESCE(product_id,''),observed_at DESC
      ),
      prior_obs AS (
        SELECT DISTINCT ON (source,COALESCE(chain_key,''),COALESCE(product_id,''))
               source,chain_key,product_id,payload_sha256
        FROM protocol_observations,pair
        WHERE run_id=pair.prior_run AND chain_key='polygon'
          AND source IN ('morpho-blue-market','morpho-polygon-contracts','defillama-polygon-lending','kratos-live-scan','gas-intelligence')
        ORDER BY source,COALESCE(chain_key,''),COALESCE(product_id,''),observed_at DESC
      ),
      joined AS (
        SELECT COALESCE(c.source,p.source) AS source,
               COALESCE(c.chain_key,p.chain_key) AS chain_key,
               COALESCE(c.product_id,p.product_id) AS product_id,
               c.payload_sha256 AS current_hash,
               p.payload_sha256 AS prior_hash
        FROM current_obs c
        FULL OUTER JOIN prior_obs p
          ON c.source=p.source
         AND COALESCE(c.chain_key,'')=COALESCE(p.chain_key,'')
         AND COALESCE(c.product_id,'')=COALESCE(p.product_id,'')
      )
      SELECT pair.current_run,pair.prior_run,pair.current_at,pair.prior_at,
             CASE WHEN pair.prior_run IS NULL THEN 0 ELSE count(*) FILTER (WHERE prior_hash IS NULL AND current_hash IS NOT NULL)::int END AS added,
             CASE WHEN pair.prior_run IS NULL THEN 0 ELSE count(*) FILTER (WHERE current_hash IS NULL AND prior_hash IS NOT NULL)::int END AS removed,
             CASE WHEN pair.prior_run IS NULL THEN 0 ELSE count(*) FILTER (WHERE current_hash IS NOT NULL AND prior_hash IS NOT NULL AND current_hash<>prior_hash)::int END AS changed,
             CASE WHEN pair.prior_run IS NULL THEN 0 ELSE count(*) FILTER (WHERE current_hash IS NOT NULL AND prior_hash IS NOT NULL AND current_hash=prior_hash)::int END AS unchanged
      FROM pair
      LEFT JOIN joined ON true
      GROUP BY pair.current_run,pair.prior_run,pair.current_at,pair.prior_at
    `);
    const bySource = await sql.unsafe(`
      SELECT source,count(*)::int AS observations,
             count(DISTINCT product_id)::int AS product_ids,
             count(DISTINCT payload_sha256)::int AS payload_fingerprints,
             max(observed_at) AS last_observed
      FROM protocol_observations
      WHERE chain_key='polygon'
        AND source IN ('morpho-blue-market','morpho-polygon-contracts','defillama-polygon-lending','kratos-live-scan','gas-intelligence')
      GROUP BY source
      ORDER BY source
    `);
    return json({
      ok: true,
      scope: { chain: 'polygon', chainId: 137 },
      comparison: result[0] ?? null,
      baseline_only: !result[0]?.prior_run,
      sources: bySource,
      note: result[0]?.prior_run
        ? 'Comparison uses the two latest finished Polygon discovery runs. It excludes other scheduler layers; a changed payload is not automatically a new discovery.'
        : 'No prior comparable Polygon discovery run exists yet; this snapshot establishes the Polygon baseline.',
    });
  } catch (error) {
    return errorResponse(error);
  }
}
