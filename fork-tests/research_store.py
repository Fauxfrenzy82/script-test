"""Append-only Neon research store. Secrets and raw RPC URLs are never persisted."""
from __future__ import annotations
import hashlib, json, os, re, time, math
from datetime import datetime, timezone
from typing import Any
import psycopg
from psycopg.types.json import Jsonb

DDL = [
"""CREATE TABLE IF NOT EXISTS schema_migrations (
 version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now(), description text NOT NULL
)""",
"""CREATE TABLE IF NOT EXISTS research_runs (
 run_id uuid PRIMARY KEY, started_at timestamptz NOT NULL, finished_at timestamptz,
 status text NOT NULL, git_sha text, service_name text NOT NULL,
 config_fingerprint text NOT NULL, config_public jsonb NOT NULL DEFAULT '{}'::jsonb,
 error_summary text
)""",
"""CREATE TABLE IF NOT EXISTS rpc_observations (
 observation_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, chain_key text NOT NULL, expected_chain_id bigint,
 actual_chain_id bigint, endpoint_label text NOT NULL, success boolean NOT NULL,
 latency_ms double precision, block_number bigint, block_hash text, block_timestamp timestamptz,
 gas_price_wei numeric(78,0), base_fee_wei numeric(78,0), client_version text,
 error_class text, error_message text, raw_response jsonb
)""",
"""CREATE INDEX IF NOT EXISTS rpc_observations_run_idx ON rpc_observations(run_id, observed_at)""",
"""CREATE TABLE IF NOT EXISTS protocol_observations (
 observation_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, source text NOT NULL, chain_key text, protocol text,
 product_id text, contract_address text, status text, tvl_usd numeric,
 apy numeric, apr numeric, last_harvest_block bigint, payload jsonb NOT NULL,
 payload_sha256 text NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS protocol_observations_lookup_idx ON protocol_observations(source, chain_key, product_id, observed_at)""",
"""CREATE TABLE IF NOT EXISTS simulation_results (
 simulation_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, suite text NOT NULL, chain_key text, chain_id bigint,
 fork_block bigint, target_address text, test_name text, outcome text NOT NULL,
 gas_used bigint, simulated_gas_price_wei numeric(78,0), estimated_gas_cost_native numeric,
 native_reward_delta_wei numeric(78,0), revert_selector text, revert_reason text,
 metrics jsonb NOT NULL DEFAULT '{}'::jsonb, evidence_artifact_id bigint
)""",
"""CREATE TABLE IF NOT EXISTS raw_artifacts (
 artifact_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, artifact_type text NOT NULL, artifact_name text NOT NULL,
 content_sha256 text NOT NULL, byte_length bigint NOT NULL, content_text text NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS raw_artifacts_run_idx ON raw_artifacts(run_id, artifact_type)""",
"""CREATE INDEX IF NOT EXISTS raw_artifacts_content_idx ON raw_artifacts(content_sha256)""",
"""CREATE TABLE IF NOT EXISTS raw_artifact_refs (
 ref_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 artifact_id bigint NOT NULL REFERENCES raw_artifacts(artifact_id),
 observed_at timestamptz NOT NULL, artifact_type text NOT NULL, artifact_name text NOT NULL
)""",
"""CREATE UNIQUE INDEX IF NOT EXISTS raw_artifact_refs_unique_idx
 ON raw_artifact_refs(run_id, artifact_type, artifact_name, artifact_id)""",
"""CREATE INDEX IF NOT EXISTS raw_artifact_refs_run_idx ON raw_artifact_refs(run_id, observed_at)""",
"""CREATE TABLE IF NOT EXISTS price_observations (
 price_observation_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, asset_key text NOT NULL, chain_key text NOT NULL,
 token_address text, symbol text, source text NOT NULL, price_usd numeric,
 source_timestamp timestamptz, block_number bigint, confidence double precision,
 payload jsonb NOT NULL, payload_sha256 text NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS price_observations_lookup_idx ON price_observations(asset_key, source, observed_at)""",
"""CREATE TABLE IF NOT EXISTS economic_estimates (
 estimate_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL, opportunity_key text NOT NULL, chain_key text NOT NULL,
 protocol text, gross_revenue_usd numeric, gas_cost_usd numeric, slippage_usd numeric,
 protocol_fees_usd numeric, other_costs_usd numeric, net_profit_usd numeric,
 capital_committed_usd numeric, duration_seconds numeric, annualized_return numeric,
 evidence_grade text NOT NULL, assumptions jsonb NOT NULL, source_observation_ids bigint[] NOT NULL DEFAULT '{}'
)""",
"""CREATE INDEX IF NOT EXISTS economic_estimates_key_idx ON economic_estimates(opportunity_key, observed_at)""",
"""CREATE TABLE IF NOT EXISTS system_settings (
 key text PRIMARY KEY, value text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
)"""
]

def utcnow():
    return datetime.now(timezone.utc)

def _json_safe(value: Any):
    def clean(item):
        if isinstance(item, float) and not math.isfinite(item): return None
        if isinstance(item, dict): return {str(k): clean(v) for k,v in item.items()}
        if isinstance(item, (list,tuple)): return [clean(v) for v in item]
        return item
    return json.loads(json.dumps(clean(value), default=str, allow_nan=False))

class ResearchStore:
    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.environ.get("DATABASE_URL")
        if not self.dsn:
            raise RuntimeError("DATABASE_URL is not configured")

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=10, application_name="script-test-research")

    def migrate(self):
        with self.connect() as conn:
            with conn.cursor() as cur:
                for statement in DDL:
                    cur.execute(statement)
                cur.execute(
                    "INSERT INTO schema_migrations(version, description) VALUES (1, %s) ON CONFLICT (version) DO NOTHING",
                    ("initial append-only research schema",)
                )
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (2, %s) ON CONFLICT (version) DO NOTHING", ("historical price evidence and USD economics",))
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (3, %s) ON CONFLICT (version) DO NOTHING", ("persistent active network selection",))
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (4, %s) ON CONFLICT (version) DO NOTHING", ("content-addressed raw artifacts with run references",))
                cur.execute("""INSERT INTO raw_artifact_refs(run_id,artifact_id,observed_at,artifact_type,artifact_name)
                    SELECT run_id,artifact_id,observed_at,artifact_type,artifact_name FROM raw_artifacts
                    ON CONFLICT DO NOTHING""")
                cur.execute("GRANT SELECT ON raw_artifact_refs TO kratos_atlas_ro")
                # Render deployments can terminate an in-flight worker. Preserve that run as interrupted
                # instead of leaving a permanent 'running' row that corrupts later run accounting.
                cur.execute("""UPDATE research_runs
                    SET status='interrupted', finished_at=now(),
                        error_summary=COALESCE(error_summary, 'Worker restarted before research cycle completed')
                    WHERE status='running' AND started_at < now() - interval '15 seconds'""")
            conn.commit()

    def start_run(self, run_id: str, config: dict, git_sha: str | None):
        public = {k: v for k, v in config.items() if not re.search(r"(KEY|TOKEN|SECRET|PASSWORD|URL|DATABASE)", k, re.I)}
        fingerprint = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO research_runs
                (run_id, started_at, status, git_sha, service_name, config_fingerprint, config_public)
                VALUES (%s, %s, 'running', %s, 'script-test', %s, %s)""",
                (run_id, utcnow(), git_sha, fingerprint, Jsonb(public)))
            conn.commit()

    def get_setting(self, key: str):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT value FROM system_settings WHERE key=%s", (key,))
            row=cur.fetchone()
            return row[0] if row else None

    def set_setting(self, key: str, value: str):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO system_settings(key,value,updated_at) VALUES (%s,%s,now())
                ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()""", (key,value))
            conn.commit()

    def finish_run(self, run_id: str, status: str, error: str | None = None):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE research_runs SET finished_at=%s,status=%s,error_summary=%s WHERE run_id=%s",
                        (utcnow(), status, (error or "")[:2000] or None, run_id))
            conn.commit()

    def database_size_bytes(self) -> int:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_database_size(current_database())")
            row=cur.fetchone()
            return int(row[0]) if row else 0

    def artifact(self, run_id: str, artifact_type: str, name: str, content: str) -> int:
        digest = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()
        observed=utcnow()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT artifact_id FROM raw_artifacts WHERE content_sha256=%s ORDER BY artifact_id LIMIT 1",(digest,))
            row=cur.fetchone()
            if row:
                artifact_id=row[0]
            else:
                cur.execute("""INSERT INTO raw_artifacts
                    (run_id, observed_at, artifact_type, artifact_name, content_sha256, byte_length, content_text)
                    VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING artifact_id""",
                    (run_id, observed, artifact_type, name, digest, len(content.encode("utf-8","replace")), content))
                artifact_id=cur.fetchone()[0]
            cur.execute("""INSERT INTO raw_artifact_refs
                (run_id,artifact_id,observed_at,artifact_type,artifact_name)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (run_id,artifact_id,observed,artifact_type,name))
            conn.commit()
            return artifact_id

    def rpc_observation(self, run_id: str, row: dict):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO rpc_observations
              (run_id,observed_at,chain_key,expected_chain_id,actual_chain_id,endpoint_label,success,
               latency_ms,block_number,block_hash,block_timestamp,gas_price_wei,base_fee_wei,
               client_version,error_class,error_message,raw_response)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
              (run_id, utcnow(), row.get("chain_key"), row.get("expected_chain_id"), row.get("actual_chain_id"),
               row.get("endpoint_label"), row.get("success",False), row.get("latency_ms"), row.get("block_number"),
               row.get("block_hash"), row.get("block_timestamp"), row.get("gas_price_wei"), row.get("base_fee_wei"),
               row.get("client_version"), row.get("error_class"), row.get("error_message"),
               Jsonb(_json_safe(row.get("raw_response"))) if row.get("raw_response") is not None else None))
            conn.commit()

    def protocol_observations(self, run_id: str, rows: list[dict]):
        prepared=[]
        for row in rows:
            payload=_json_safe(row.get("payload", {}))
            digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            prepared.append((run_id,utcnow(),row.get("source"),row.get("chain_key"),row.get("protocol"),
              row.get("product_id"),row.get("contract_address"),row.get("status"),row.get("tvl_usd"),
              row.get("apy"),row.get("apr"),row.get("last_harvest_block"),Jsonb(payload),digest))
        if not prepared: return 0
        with self.connect() as conn, conn.cursor() as cur:
            cur.executemany("""INSERT INTO protocol_observations
              (run_id,observed_at,source,chain_key,protocol,product_id,contract_address,status,tvl_usd,apy,apr,last_harvest_block,payload,payload_sha256)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",prepared)
            conn.commit()
        return len(prepared)

    def protocol_observation(self, run_id: str, row: dict):
        return self.protocol_observations(run_id,[row])

    def price_observation(self, run_id: str, row: dict) -> int:
        payload=_json_safe(row.get("payload", {}))
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO price_observations
              (run_id,observed_at,asset_key,chain_key,token_address,symbol,source,price_usd,
               source_timestamp,block_number,confidence,payload,payload_sha256)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING price_observation_id""",
              (run_id,utcnow(),row.get("asset_key"),row.get("chain_key"),row.get("token_address"),
               row.get("symbol"),row.get("source"),row.get("price_usd"),row.get("source_timestamp"),
               row.get("block_number"),row.get("confidence"),Jsonb(payload),digest))
            result=cur.fetchone()[0]; conn.commit(); return result

    def economic_estimate(self, run_id: str, row: dict) -> int:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO economic_estimates
              (run_id,observed_at,opportunity_key,chain_key,protocol,gross_revenue_usd,gas_cost_usd,
               slippage_usd,protocol_fees_usd,other_costs_usd,net_profit_usd,capital_committed_usd,
               duration_seconds,annualized_return,evidence_grade,assumptions,source_observation_ids)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
              RETURNING estimate_id""",
              (run_id,utcnow(),row.get("opportunity_key"),row.get("chain_key"),row.get("protocol"),
               row.get("gross_revenue_usd"),row.get("gas_cost_usd"),row.get("slippage_usd"),
               row.get("protocol_fees_usd"),row.get("other_costs_usd"),row.get("net_profit_usd"),
               row.get("capital_committed_usd"),row.get("duration_seconds"),row.get("annualized_return"),
               row.get("evidence_grade"),Jsonb(_json_safe(row.get("assumptions",{}))),
               row.get("source_observation_ids",[])))
            result=cur.fetchone()[0]; conn.commit(); return result

    def simulation(self, run_id: str, row: dict):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO simulation_results
              (run_id,observed_at,suite,chain_key,chain_id,fork_block,target_address,test_name,outcome,
               gas_used,simulated_gas_price_wei,estimated_gas_cost_native,native_reward_delta_wei,
               revert_selector,revert_reason,metrics)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
              (run_id,utcnow(),row.get("suite"),row.get("chain_key"),row.get("chain_id"),row.get("fork_block"),
               row.get("target_address"),row.get("test_name"),row.get("outcome"),row.get("gas_used"),
               row.get("simulated_gas_price_wei"),row.get("estimated_gas_cost_native"),row.get("native_reward_delta_wei"),
               row.get("revert_selector"),row.get("revert_reason"),Jsonb(_json_safe(row.get("metrics",{})))))
            conn.commit()
