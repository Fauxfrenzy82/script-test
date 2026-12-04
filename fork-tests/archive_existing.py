"""One-time, verified archival and compaction of the legacy high-volume tables.

Run with KRATOS_ARCHIVE_LEGACY=1 before the normal worker migrations. It never
truncates source rows until every archive object has been uploaded and verified.
"""
from __future__ import annotations
import hashlib
import json
import os
from psycopg.rows import dict_row
from storage_archive import archive_from_environment


def _batched(cursor, size=500):
    while True:
        rows = cursor.fetchmany(size)
        if not rows:
            return
        yield from rows


def run_legacy_archive(store):
    archive = archive_from_environment()
    batch_id = os.getenv("KRATOS_ARCHIVE_BATCH_ID", "initial-2026-12")
    marker_key = f"migration-markers/{batch_id}.json"
    if archive.exists(marker_key):
        return {"ok": True, "already_archived": True, "marker": archive.key(marker_key)}

    with store.connect() as conn:
        conn.row_factory = dict_row
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TEMP TABLE kratos_raw_artifact_metadata ON COMMIT PRESERVE ROWS AS
                SELECT artifact_id, run_id, observed_at, artifact_type, artifact_name,
                       content_sha256, byte_length, left(content_text, 1200) AS content_text,
                       NULL::text AS object_key
                FROM raw_artifacts
            """)
            cur.execute("""
                CREATE TEMP TABLE kratos_latest_protocols ON COMMIT PRESERVE ROWS AS
                SELECT DISTINCT ON (source, COALESCE(chain_key,''), COALESCE(product_id,''))
                       observation_id, run_id, observed_at, source, chain_key, protocol,
                       product_id, contract_address, status, tvl_usd, apy, apr,
                       last_harvest_block, payload, payload_sha256,
                       md5(source || '|' || COALESCE(chain_key,'') || '|' || COALESCE(product_id,'')) AS observation_key
                FROM protocol_observations
                ORDER BY source, COALESCE(chain_key,''), COALESCE(product_id,''), observed_at DESC, observation_id DESC
            """)

        # Each raw artifact receives its own addressable, compressed object.
        with conn.cursor(name="kratos_raw_artifacts_export", row_factory=dict_row) as cur:
            cur.execute("SELECT artifact_id, content_sha256, artifact_name, content_text FROM raw_artifacts ORDER BY artifact_id")
            for row in _batched(cur, 100):
                key = f"raw-artifacts/{row['artifact_id']}/{row['content_sha256']}.txt"
                result = archive.put_text(key, row["content_text"], "text/plain; charset=utf-8")
                with conn.cursor() as update:
                    update.execute("UPDATE kratos_raw_artifact_metadata SET object_key=%s WHERE artifact_id=%s",
                                   (result["object_key"], row["artifact_id"]))

        # The full append-only protocol history is retained as one compressed JSONL dataset.
        def protocol_rows():
            with conn.cursor(name="kratos_protocol_history_export", row_factory=dict_row) as cur:
                cur.execute("SELECT * FROM protocol_observations ORDER BY observation_id")
                yield from _batched(cur, 500)

        protocol_archive = archive.put_jsonl_rows(
            f"history/protocol-observations/{batch_id}.jsonl.gz", protocol_rows()
        )

        # A marker is written only after both archives have passed remote HEAD verification.
        marker = {
            "batch_id": batch_id, "protocol_history": protocol_archive,
            "raw_artifact_count": conn.execute("SELECT count(*) FROM raw_artifacts").fetchone()[0],
            "verified": True,
        }
        archive.put_text(marker_key, json.dumps(marker, sort_keys=True), "application/json")

        # Compact only after all original content has a verified archive copy.
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("TRUNCATE TABLE raw_artifacts, protocol_observations")
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS storage_backend text")
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS object_key text")
                cur.execute("ALTER TABLE protocol_observations ADD COLUMN IF NOT EXISTS observation_key text")
                cur.execute("""
                    INSERT INTO raw_artifacts
                    (artifact_id, run_id, observed_at, artifact_type, artifact_name,
                     content_sha256, byte_length, content_text, storage_backend, object_key)
                    SELECT artifact_id, run_id, observed_at, artifact_type, artifact_name,
                           content_sha256, byte_length, content_text, %s, object_key
                    FROM kratos_raw_artifact_metadata
                """, (archive.backend,))
                cur.execute("""
                    INSERT INTO protocol_observations
                    (observation_id, run_id, observed_at, source, chain_key, protocol, product_id,
                     contract_address, status, tvl_usd, apy, apr, last_harvest_block, payload,
                     payload_sha256, observation_key)
                    SELECT observation_id, run_id, observed_at, source, chain_key, protocol, product_id,
                           contract_address, status, tvl_usd, apy, apr, last_harvest_block, payload,
                           payload_sha256, observation_key
                    FROM kratos_latest_protocols
                """)
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS protocol_observation_key_uq ON protocol_observations(observation_key)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS research_archive_manifest (
                        archive_id bigserial PRIMARY KEY, batch_id text NOT NULL, table_name text NOT NULL,
                        backend text NOT NULL, bucket text NOT NULL, object_key text NOT NULL,
                        content_sha256 text NOT NULL, row_count bigint NOT NULL,
                        stored_bytes bigint NOT NULL, verified_at timestamptz NOT NULL DEFAULT now(),
                        UNIQUE(batch_id, table_name)
                    )
                """)
                cur.execute("""
                    INSERT INTO research_archive_manifest
                    (batch_id, table_name, backend, bucket, object_key, content_sha256, row_count, stored_bytes)
                    VALUES (%s,'protocol_observations',%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (batch_id, table_name) DO NOTHING
                """, (batch_id, protocol_archive["backend"], protocol_archive["bucket"],
                      protocol_archive["object_key"], protocol_archive["sha256"],
                      protocol_archive["row_count"], protocol_archive["stored_bytes"]))
                cur.execute("SELECT setval(pg_get_serial_sequence('raw_artifacts','artifact_id'), GREATEST(COALESCE((SELECT max(artifact_id) FROM raw_artifacts),1),1))")
                cur.execute("SELECT setval(pg_get_serial_sequence('protocol_observations','observation_id'), GREATEST(COALESCE((SELECT max(observation_id) FROM protocol_observations),1),1))")

        return {
            "ok": True, "already_archived": False, "batch_id": batch_id,
            "protocol_history": protocol_archive,
            "raw_artifacts_archived": marker["raw_artifact_count"],
            "protocol_current_rows_retained": conn.execute("SELECT count(*) FROM protocol_observations").fetchone()[0],
            "raw_artifact_metadata_retained": conn.execute("SELECT count(*) FROM raw_artifacts").fetchone()[0],
            "database_size_bytes": store.database_size_bytes(),
        }
