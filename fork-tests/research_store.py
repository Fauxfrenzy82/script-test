"""Append-only Neon research store. Secrets and raw RPC URLs are never persisted."""
from __future__ import annotations
import hashlib, json, os, re, time, math
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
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
 payload_sha256 text NOT NULL, observation_key text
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
 content_sha256 text NOT NULL, byte_length bigint NOT NULL, content_text text NOT NULL,
 storage_backend text, object_key text
)""",
"""CREATE INDEX IF NOT EXISTS raw_artifacts_run_idx ON raw_artifacts(run_id, artifact_type)""",
"""CREATE INDEX IF NOT EXISTS raw_artifacts_content_idx ON raw_artifacts(content_sha256)""",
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
"""CREATE TABLE IF NOT EXISTS research_archive_manifest (
 archive_id bigserial PRIMARY KEY, batch_id text NOT NULL, table_name text NOT NULL,
 backend text NOT NULL, bucket text NOT NULL, object_key text NOT NULL,
 content_sha256 text NOT NULL, row_count bigint NOT NULL, stored_bytes bigint NOT NULL,
 verified_at timestamptz NOT NULL DEFAULT now(), UNIQUE(batch_id, table_name)
)""",
"""CREATE TABLE IF NOT EXISTS contract_deployments (
 deployment_id bigserial PRIMARY KEY,
 contract_key text NOT NULL,
 contract_name text NOT NULL,
 chain_key text NOT NULL,
 chain_id bigint NOT NULL,
 contract_address text NOT NULL,
 deployer_address text NOT NULL,
 owner_address text NOT NULL,
 transaction_hash text,
 block_number bigint,
 bytecode_hash text NOT NULL,
 bytecode_size integer NOT NULL,
 status text NOT NULL,
 deployed_at timestamptz NOT NULL DEFAULT now(),
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 UNIQUE(chain_id,contract_address)
)""",
"""CREATE INDEX IF NOT EXISTS contract_deployments_lookup_idx
 ON contract_deployments(chain_key,contract_key,deployed_at DESC)""",
"""CREATE TABLE IF NOT EXISTS system_settings (
 key text PRIMARY KEY, value text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
)""",
"""CREATE SCHEMA IF NOT EXISTS rewards""",
"""CREATE TABLE IF NOT EXISTS rewards.reward_observations (
 reward_observation_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL DEFAULT now(),
 source text NOT NULL, chain_key text NOT NULL, reward_kind text NOT NULL,
 reward_id text NOT NULL, protocol text, status text,
 reward_token_address text, reward_token_symbol text, reward_token_decimals integer,
 amount_raw numeric(78,0), amount_units numeric, amount_usd numeric,
 apr numeric, tvl_usd numeric, start_at timestamptz, end_at timestamptz,
 contract_address text, claim_url text, wallet_address text, eligibility_status text,
 payload jsonb NOT NULL, payload_sha256 text NOT NULL,
 UNIQUE(run_id, source, chain_key, reward_kind, reward_id)
)""",
"""CREATE INDEX IF NOT EXISTS reward_observations_lookup_idx
 ON rewards.reward_observations(source, chain_key, reward_kind, observed_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.claim_checks (
 claim_check_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 checked_at timestamptz NOT NULL DEFAULT now(),
 source text NOT NULL, chain_key text NOT NULL, wallet_address text NOT NULL,
 status text NOT NULL, reward_record_count integer NOT NULL DEFAULT 0,
 claimable_count integer NOT NULL DEFAULT 0, total_usd_estimate numeric, payload jsonb NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS reward_claim_checks_wallet_idx
 ON rewards.claim_checks(wallet_address, source, checked_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.valuations (
 valuation_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 valued_at timestamptz NOT NULL DEFAULT now(),
 source text NOT NULL, chain_key text NOT NULL, reward_id text NOT NULL,
 token_address text NOT NULL, token_symbol text, token_price_usd numeric,
 token_price_timestamp timestamptz, amount_units numeric, gross_usd numeric,
 estimated_gas_usd numeric, net_usd numeric, evidence_grade text NOT NULL,
 assumptions jsonb NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS reward_valuations_lookup_idx
 ON rewards.valuations(source, chain_key, reward_id, valued_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.chain_gas_observations (
 gas_observation_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 observed_at timestamptz NOT NULL,
 chain_key text NOT NULL,
 chain_id bigint NOT NULL,
 block_number bigint,
 block_hash text,
 gas_price_wei numeric(78,0) NOT NULL,
 base_fee_wei numeric(78,0),
 priority_fee_wei numeric(78,0),
 native_symbol text NOT NULL,
 rpc_latency_ms double precision,
 endpoint_class text NOT NULL,
 status text NOT NULL,
 gas_market_condition text,
 median_24h_gas_price_wei numeric(78,0),
 vs_24h_median_percent double precision,
 payload jsonb NOT NULL
)""",
"""CREATE INDEX IF NOT EXISTS chain_gas_observations_lookup_idx
 ON rewards.chain_gas_observations(chain_key, observed_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.opportunity_simulations (
 opportunity_simulation_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 reward_observation_id bigint NOT NULL REFERENCES rewards.reward_observations(reward_observation_id),
 source text NOT NULL,
 chain_key text NOT NULL,
 chain_id bigint,
 reward_kind text NOT NULL,
 reward_id text NOT NULL,
 protocol text,
 gas_observation_id bigint REFERENCES rewards.chain_gas_observations(gas_observation_id),
 block_number bigint,
 gas_price_wei numeric(78,0),
 base_fee_wei numeric(78,0),
 priority_fee_wei numeric(78,0),
 target_address text,
 simulation_type text NOT NULL,
 status text NOT NULL,
 gas_limit bigint,
 gas_used bigint,
 gas_cost_wei numeric(78,0),
 gas_cost_native numeric,
 revert_reason text,
 payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
)""",
"""CREATE UNIQUE INDEX IF NOT EXISTS opportunity_simulations_run_reward_uq
 ON rewards.opportunity_simulations(run_id,reward_observation_id)""",
"""CREATE INDEX IF NOT EXISTS opportunity_simulations_status_idx
 ON rewards.opportunity_simulations(status, chain_key, created_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.claim_profitability_assessments (
 claim_assessment_id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES research_runs(run_id),
 assessed_at timestamptz NOT NULL DEFAULT now(), wallet_address text NOT NULL,
 source text NOT NULL, chain_key text NOT NULL, reward_id text NOT NULL, token_address text,
 token_symbol text, token_decimals integer, amount_raw numeric(78,0), amount_units numeric,
 token_price_usd numeric, gross_reward_usd numeric, gas_price_wei numeric(78,0), gas_units bigint,
 gas_cost_native numeric, native_price_usd numeric, gas_cost_usd numeric, net_claim_value_usd numeric,
 claimability_status text NOT NULL, simulation_status text NOT NULL, verdict text NOT NULL,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb
)""",
"""CREATE INDEX IF NOT EXISTS claim_profitability_wallet_idx
 ON rewards.claim_profitability_assessments(wallet_address, assessed_at DESC)""",
"""CREATE TABLE IF NOT EXISTS rewards.permissionless_harvest_assessments (
 assessment_id bigserial PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES research_runs(run_id),
 assessed_at timestamptz NOT NULL DEFAULT now(),
 chain_key text NOT NULL CHECK (chain_key='polygon'),
 chain_id bigint NOT NULL CHECK (chain_id=137),
 vault_id text NOT NULL, vault_address text NOT NULL, strategy_address text NOT NULL,
 recipient_address text NOT NULL, block_number bigint, caller_reward_wei numeric(78,0),
 gas_price_wei numeric(78,0), gas_units bigint, gas_cost_native numeric, native_price_usd numeric,
 gross_reward_usd numeric, gas_cost_usd numeric, expected_net_usd numeric, call_method text,
 simulation_status text NOT NULL, verdict text NOT NULL, reason text, strategy_code_hash text,
 evidence jsonb NOT NULL DEFAULT '{}'::jsonb, UNIQUE(run_id,vault_id)
)""",
"""CREATE INDEX IF NOT EXISTS permissionless_harvest_lookup_idx
 ON rewards.permissionless_harvest_assessments(chain_key, verdict, assessed_at DESC)"""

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

def protocol_observation_key(source, chain_key, protocol, product_id):
    raw = "|".join(str(value or "") for value in (source, chain_key, protocol, product_id)).encode()
    return hashlib.md5(raw).hexdigest()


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
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (4, %s) ON CONFLICT (version) DO NOTHING", ("isolated reward intelligence observations, claim checks and valuations",))
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (5, %s) ON CONFLICT (version) DO NOTHING", ("live chain gas snapshots and per-opportunity simulation/preflight evidence",))
                cur.execute("ALTER TABLE rewards.opportunity_simulations DROP CONSTRAINT IF EXISTS opportunity_simulations_source_chain_key_reward_kind_reward_id_key")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS opportunity_simulations_run_reward_uq ON rewards.opportunity_simulations(run_id,reward_observation_id)")
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (6, %s) ON CONFLICT (version) DO NOTHING", ("retry transiently unavailable opportunity simulations and preserve each attempt",))
                cur.execute("ALTER TABLE rewards.opportunity_simulations DROP CONSTRAINT IF EXISTS opportunity_simulations_source_chain_key_reward_kind_reward_key")
                cur.execute("ALTER TABLE rewards.opportunity_simulations DROP CONSTRAINT IF EXISTS opportunity_simulations_source_chain_key_reward_kind_reward_id_key")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS opportunity_simulations_run_reward_uq ON rewards.opportunity_simulations(run_id,reward_observation_id)")
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (7, %s) ON CONFLICT (version) DO NOTHING", ("drop legacy truncated uniqueness constraint so transient RPC failures can be retried",))
                cur.execute("INSERT INTO schema_migrations(version, description) VALUES (8, %s) ON CONFLICT (version) DO NOTHING", ("wallet-specific claim profitability assessments, isolated from APR discovery",))
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS storage_backend text")
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS object_key text")
                cur.execute("ALTER TABLE protocol_observations ADD COLUMN IF NOT EXISTS observation_key text")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS protocol_observation_key_uq ON protocol_observations(observation_key)")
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

    def require_neon_storage_headroom(self, operation: str):
        threshold=max(1,int(os.getenv("KRATOS_NEON_WRITE_LIMIT_BYTES","900000000")))
        current=self.database_size_bytes()
        if current>=threshold:
            raise RuntimeError(
                f"Neon storage safety gate blocked {operation}: database size "
                f"{current} bytes is at/above write threshold {threshold} bytes; "
                "enable the external evidence archive or archive legacy evidence first"
            )

    def artifact(self, run_id: str, artifact_type: str, name: str, content: str) -> int:
        # Preserve complete evidence in object storage; PostgreSQL keeps searchable metadata and a preview.
        original_content=content
        encoded=original_content.encode("utf-8","replace")
        original_byte_length=len(encoded)
        digest=hashlib.sha256(encoded).hexdigest()
        observed=utcnow()
        storage_backend=None
        object_key=None
        preview=original_content[:1200]
        try:
            from storage_archive import EvidenceArchive
            archive=EvidenceArchive()
            if archive.enabled:
                safe_name=re.sub(r"[^a-zA-Z0-9._-]+","-",name).strip("-")[:100] or "artifact"
                stored=archive.put_text(f"artifacts/{artifact_type}/{digest}/{safe_name}",original_content)
                storage_backend=stored["backend"]
                object_key=stored["object_key"]
            else:
                self.require_neon_storage_headroom("database-only raw artifact write")
                max_bytes=max(32768,int(os.getenv("RAW_ARTIFACT_MAX_BYTES","262144")))
                if len(encoded)>max_bytes:
                    original_content="[TRUNCATED FOR STORAGE BUDGET; original_bytes="+str(len(encoded))+"]\\n"+encoded[-max_bytes:].decode("utf-8","replace")
                    encoded=original_content.encode("utf-8","replace")
                preview=original_content[:1200]
        except Exception as exc:
            raise RuntimeError("Evidence archive upload failed; refusing database-only artifact write: "+type(exc).__name__) from exc
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT artifact_id FROM raw_artifacts WHERE content_sha256=%s AND artifact_type=%s AND artifact_name=%s ORDER BY artifact_id LIMIT 1",(digest,artifact_type,name))
            row=cur.fetchone()
            if row: return int(row[0])
            cur.execute("""INSERT INTO raw_artifacts
                (run_id, observed_at, artifact_type, artifact_name, content_sha256, byte_length, content_text, storage_backend, object_key)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING artifact_id""",
                (run_id,observed,artifact_type,name,digest,original_byte_length,preview,storage_backend,object_key))
            artifact_id=cur.fetchone()[0]
            conn.commit()
            return artifact_id


    def reward_observations(self, run_id: str, rows: list[dict]):
        if not rows:
            return 0
        def dec(value):
            if value is None or value == "":
                return None
            try:
                number = Decimal(str(value))
                return number if number.is_finite() else None
            except (InvalidOperation, ValueError, TypeError):
                return None
        def dt(value):
            if not value:
                return None
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                return None
        inserted = 0
        with self.connect() as conn, conn.cursor() as cur:
            for row in rows:
                payload = _json_safe(row.get("payload", row))
                digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                source = str(row.get("source") or "unknown")
                chain_key = str(row.get("chain_key") or "unknown")
                reward_kind = str(row.get("reward_kind") or "unknown")
                reward_id = str(row.get("reward_id") or digest[:24])
                # Keep append-only history when evidence changes; do not write an identical
                # payload again on every block-triggered scan.
                cur.execute("""SELECT 1 FROM rewards.reward_observations
                    WHERE source=%s AND chain_key=%s AND reward_kind=%s
                      AND reward_id=%s AND payload_sha256=%s LIMIT 1""",
                    (source, chain_key, reward_kind, reward_id, digest))
                if cur.fetchone():
                    continue
                cur.execute("""INSERT INTO rewards.reward_observations
                    (run_id,source,chain_key,reward_kind,reward_id,protocol,status,
                     reward_token_address,reward_token_symbol,reward_token_decimals,
                     amount_raw,amount_units,amount_usd,apr,tvl_usd,start_at,end_at,
                     contract_address,claim_url,wallet_address,eligibility_status,payload,payload_sha256)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (run_id,source,chain_key,reward_kind,reward_id) DO NOTHING""",
                    (run_id, source, chain_key, reward_kind, reward_id,
                     row.get("protocol"), row.get("status"), row.get("reward_token_address"),
                     row.get("reward_token_symbol"), row.get("reward_token_decimals"),
                     dec(row.get("amount_raw")), dec(row.get("amount_units")), dec(row.get("amount_usd")),
                     dec(row.get("apr")), dec(row.get("tvl_usd")), dt(row.get("start_at")), dt(row.get("end_at")),
                     row.get("contract_address"), row.get("claim_url"), row.get("wallet_address"),
                     row.get("eligibility_status"), Jsonb(payload), digest))
                inserted += cur.rowcount
            conn.commit()
        return inserted

    def reward_claim_check(self, run_id: str, row: dict):
        with self.connect() as conn, conn.cursor() as cur:
            source = row.get("source") or "unknown"
            chain_key = row.get("chain_key") or "unknown"
            wallet = row.get("wallet_address")
            status = row.get("status") or "unknown"
            reward_count = int(row.get("reward_record_count") or 0)
            claimable_count = int(row.get("claimable_count") or 0)
            total_usd = row.get("total_usd_estimate")
            payload = _json_safe(row.get("payload") or {})
            # Identical empty-wallet results are not new discoveries. Retain a heartbeat
            # at most every five minutes, or immediately when any evidence changes.
            cur.execute("""SELECT 1 FROM rewards.claim_checks
                WHERE source=%s AND chain_key=%s AND wallet_address IS NOT DISTINCT FROM %s
                  AND status=%s AND reward_record_count=%s AND claimable_count=%s
                  AND total_usd_estimate IS NOT DISTINCT FROM %s
                  AND payload=%s::jsonb
                  AND checked_at > now() - interval '5 minutes'
                LIMIT 1""",
                (source, chain_key, wallet, status, reward_count, claimable_count,
                 total_usd, json.dumps(payload, sort_keys=True)))
            if cur.fetchone():
                conn.commit()
                return 0
            cur.execute("""INSERT INTO rewards.claim_checks
                (run_id,source,chain_key,wallet_address,status,reward_record_count,claimable_count,total_usd_estimate,payload)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING claim_check_id""",
                (run_id, source, chain_key, wallet, status, reward_count, claimable_count,
                 total_usd, Jsonb(payload)))
            result = cur.fetchone()[0]
            conn.commit()
            return result


    def permissionless_harvest_assessments(self, run_id: str, rows: list[dict]):
        """Persist immutable Polygon-only caller-fee assessments."""
        def dec(value):
            if value is None or value == "":
                return None
            try:
                number = Decimal(str(value))
                return number if number.is_finite() else None
            except (InvalidOperation, ValueError, TypeError):
                return None
        inserted = 0
        with self.connect() as conn, conn.cursor() as cur:
            for row in rows:
                if row.get("chain_key") != "polygon" or int(row.get("chain_id") or 0) != 137:
                    raise ValueError("permissionless harvest assessments are Polygon-only")
                # Repeated block scans should only append changed per-vault evidence.
                cur.execute("""SELECT caller_reward_wei,gas_price_wei,gas_units,expected_net_usd,
                    verdict,simulation_status,reason,strategy_code_hash
                    FROM rewards.permissionless_harvest_assessments
                    WHERE vault_id=%s ORDER BY assessed_at DESC LIMIT 1""",
                    (row["vault_id"],))
                previous = cur.fetchone()
                current = (dec(row.get("caller_reward_wei")), dec(row.get("gas_price_wei")),
                    row.get("gas_units"), dec(row.get("expected_net_usd")), row.get("verdict"),
                    row.get("simulation_status"), row.get("reason"), row.get("strategy_code_hash"))
                if previous and tuple(previous) == current:
                    continue
                cur.execute("""INSERT INTO rewards.permissionless_harvest_assessments
                    (run_id,chain_key,chain_id,vault_id,vault_address,strategy_address,recipient_address,
                     block_number,caller_reward_wei,gas_price_wei,gas_units,gas_cost_native,native_price_usd,
                     gross_reward_usd,gas_cost_usd,expected_net_usd,call_method,simulation_status,verdict,
                     reason,strategy_code_hash,evidence)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (run_id,vault_id) DO NOTHING""",
                    (run_id,row["chain_key"],row["chain_id"],row["vault_id"],row["vault_address"],
                     row["strategy_address"],row["recipient_address"],row.get("block_number"),
                     dec(row.get("caller_reward_wei")),dec(row.get("gas_price_wei")),row.get("gas_units"),
                     dec(row.get("gas_cost_native")),dec(row.get("native_price_usd")),
                     dec(row.get("gross_reward_usd")),dec(row.get("gas_cost_usd")),
                     dec(row.get("expected_net_usd")),row.get("call_method"),row.get("simulation_status"),
                     row.get("verdict"),row.get("reason"),row.get("strategy_code_hash"),
                     Jsonb(_json_safe(row.get("evidence") or {}))))
                inserted += cur.rowcount
            conn.commit()
        return inserted

    def claim_profitability_assessment(self, run_id: str, row: dict):
        def dec(value):
            if value is None or value == "":
                return None
            try:
                number = Decimal(str(value))
                return number if number.is_finite() else None
            except (InvalidOperation, ValueError, TypeError):
                return None
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO rewards.claim_profitability_assessments
              (run_id,wallet_address,source,chain_key,reward_id,token_address,token_symbol,token_decimals,
               amount_raw,amount_units,token_price_usd,gross_reward_usd,gas_price_wei,gas_units,
               gas_cost_native,native_price_usd,gas_cost_usd,net_claim_value_usd,
               claimability_status,simulation_status,verdict,evidence)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
              RETURNING claim_assessment_id""",
              (run_id,row.get("wallet_address"),row.get("source"),row.get("chain_key"),row.get("reward_id"),
               row.get("token_address"),row.get("token_symbol"),row.get("token_decimals"),
               dec(row.get("amount_raw")),dec(row.get("amount_units")),dec(row.get("token_price_usd")),
               dec(row.get("gross_reward_usd")),dec(row.get("gas_price_wei")),row.get("gas_units"),
               dec(row.get("gas_cost_native")),dec(row.get("native_price_usd")),dec(row.get("gas_cost_usd")),
               dec(row.get("net_claim_value_usd")),row.get("claimability_status") or "unknown",
               row.get("simulation_status") or "not_simulated",row.get("verdict") or "not_evaluated",
               Jsonb(_json_safe(row.get("evidence") or {}))))
            result=cur.fetchone()
            conn.commit()
            return result[0] if result else None

    def reward_valuation(self, run_id: str, row: dict):
        def dec(value):
            if value is None or value == "":
                return None
            try:
                number = Decimal(str(value))
                return number if number.is_finite() else None
            except (InvalidOperation, ValueError, TypeError):
                return None
        timestamp = row.get("token_price_timestamp")
        try:
            timestamp = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")) if timestamp else None
        except (ValueError, TypeError):
            timestamp = None
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO rewards.valuations
                (run_id,source,chain_key,reward_id,token_address,token_symbol,token_price_usd,
                 token_price_timestamp,amount_units,gross_usd,estimated_gas_usd,net_usd,evidence_grade,assumptions)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                RETURNING valuation_id""",
                (run_id, row.get("source") or "unknown", row.get("chain_key") or "unknown",
                 row.get("reward_id") or "unknown", row.get("token_address"), row.get("token_symbol"),
                 dec(row.get("token_price_usd")), timestamp, dec(row.get("amount_units")),
                 dec(row.get("gross_usd")), dec(row.get("estimated_gas_usd")), dec(row.get("net_usd")),
                 row.get("evidence_grade") or "unknown", Jsonb(_json_safe(row.get("assumptions") or {}))))
            result = cur.fetchone()[0]
            conn.commit()
            return result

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
        observed=utcnow()
        archive_rows=[]
        for row in rows:
            payload=_json_safe(row.get("payload", {}))
            digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            source=row.get("source") or ""
            chain=row.get("chain_key") or ""
            product=row.get("product_id") or ""
            observation_key=protocol_observation_key(source,chain,row.get("protocol"),product)
            record={"run_id":run_id,"observed_at":observed.isoformat(),"source":source,
                "chain_key":row.get("chain_key"),"protocol":row.get("protocol"),
                "product_id":row.get("product_id"),"contract_address":row.get("contract_address"),
                "status":row.get("status"),"tvl_usd":row.get("tvl_usd"),"apy":row.get("apy"),
                "apr":row.get("apr"),"last_harvest_block":row.get("last_harvest_block"),
                "payload":payload,"payload_sha256":digest,"observation_key":observation_key}
            archive_rows.append(record)
            prepared.append((run_id,observed,source,row.get("chain_key"),row.get("protocol"),
                row.get("product_id"),row.get("contract_address"),row.get("status"),row.get("tvl_usd"),
                row.get("apy"),row.get("apr"),row.get("last_harvest_block"),Jsonb(payload),digest,observation_key))
        if not prepared:return 0

        # Do not archive or rewrite an unchanged snapshot on every scan. Neon keeps
        # the latest row per observation key; R2 receives only genuinely changed payloads.
        changed=[]
        with self.connect() as conn, conn.cursor() as cur:
            for row in prepared:
                cur.execute("SELECT payload_sha256 FROM protocol_observations WHERE observation_key=%s",
                            (row[14],))
                previous=cur.fetchone()
                if previous and previous[0] == row[13]:
                    continue
                changed.append(row)
        prepared=changed
        if not prepared:
            return 0
        changed_keys={row[14] for row in prepared}
        archive_rows=[record for record in archive_rows if record["observation_key"] in changed_keys]

        try:
            from storage_archive import EvidenceArchive
            archive=EvidenceArchive()
            if archive.enabled:
                batch_digest=hashlib.sha256(json.dumps(archive_rows,sort_keys=True,separators=(",",":"),default=str).encode()).hexdigest()
                day=observed.strftime("%Y/%m/%d")
                batch_archive=archive.put_jsonl_rows(f"history/protocol-batches/{day}/{batch_digest}.jsonl.gz",archive_rows)
                with self.connect() as conn, conn.cursor() as cur:
                    cur.execute("""INSERT INTO research_archive_manifest
                      (batch_id,table_name,backend,bucket,object_key,content_sha256,row_count,stored_bytes)
                      VALUES (%s,'protocol_observation_batch',%s,%s,%s,%s,%s,%s)
                      ON CONFLICT (batch_id,table_name) DO NOTHING""",
                      (batch_digest,batch_archive["backend"],batch_archive["bucket"],batch_archive["object_key"],
                       batch_archive["sha256"],batch_archive["row_count"],batch_archive["stored_bytes"]))
                    for row in prepared:
                        cur.execute("""INSERT INTO protocol_observations
                          (run_id,observed_at,source,chain_key,protocol,product_id,contract_address,status,
                           tvl_usd,apy,apr,last_harvest_block,payload,payload_sha256,observation_key)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                          ON CONFLICT (observation_key) DO UPDATE SET
                           run_id=EXCLUDED.run_id,observed_at=EXCLUDED.observed_at,protocol=EXCLUDED.protocol,
                           contract_address=EXCLUDED.contract_address,status=EXCLUDED.status,tvl_usd=EXCLUDED.tvl_usd,
                           apy=EXCLUDED.apy,apr=EXCLUDED.apr,last_harvest_block=EXCLUDED.last_harvest_block,
                           payload=EXCLUDED.payload,payload_sha256=EXCLUDED.payload_sha256
                          WHERE protocol_observations.observed_at<=EXCLUDED.observed_at""",row)
                    conn.commit()
                return len(prepared)
        except Exception as exc:
            raise RuntimeError("Protocol evidence archive failed; refusing unarchived history write: "+type(exc).__name__) from exc

        # Compatibility mode: without object storage, keep the previous bounded 24-hour deduplication,
        # but never grow a Neon database that is already near its hard storage ceiling.
        self.require_neon_storage_headroom("database-only protocol observation write")
        inserted=0
        with self.connect() as conn, conn.cursor() as cur:
            for row in prepared:
                cur.execute("""INSERT INTO protocol_observations
                  (run_id,observed_at,source,chain_key,protocol,product_id,contract_address,status,tvl_usd,apy,apr,last_harvest_block,payload,payload_sha256)
                  SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                  WHERE NOT EXISTS (SELECT 1 FROM protocol_observations
                    WHERE source=%s AND chain_key IS NOT DISTINCT FROM %s
                      AND protocol IS NOT DISTINCT FROM %s AND product_id IS NOT DISTINCT FROM %s AND payload_sha256=%s
                      AND observed_at>now()-interval '24 hours')""",
                  tuple(row[:14])+(row[2],row[3],row[4],row[5],row[13]))
                inserted+=max(0,cur.rowcount)
            conn.commit()
        return inserted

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
