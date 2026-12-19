"""One-time verified archival of legacy high-volume research tables.

This migration deliberately avoids PostgreSQL temp tables: the source project may
already be at its logical-size ceiling. It streams source rows to object storage,
keeps only the latest compact protocol state in worker memory, then truncates and
repopulates the two oversized tables in one transaction.
"""
from __future__ import annotations
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from storage_archive import archive_from_environment
from research_store import protocol_observation_key


def _batched(cursor, size=500):
    while True:
        rows = cursor.fetchmany(size)
        if not rows:
            return
        yield from rows


def _observation_key(row):
    return protocol_observation_key(row["source"],row["chain_key"],row["protocol"],row["product_id"])


def run_legacy_archive(store):
    archive = archive_from_environment()
    if not archive.enabled:
        raise RuntimeError("External evidence archive is not enabled or R2 credentials are incomplete")
    batch_id = os.getenv("KRATOS_ARCHIVE_BATCH_ID", "initial-2026-12")
    marker_relative = f"migration-markers/{batch_id}.json"
    marker_key = marker_relative + ".gz"

    with store.connect() as check:
        compacted = check.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
            "AND table_name='raw_artifacts' AND column_name='storage_backend'"
        ).fetchone()
        if compacted and archive.exists(marker_key):
            return {"ok": True, "already_archived": True, "marker": archive.key(marker_key)}

    storage_status=archive.usage_status(refresh=True)
    if not storage_status.get("writes_allowed",False):
        raise RuntimeError("External evidence archive is at its hard storage limit")

    raw_metadata = []
    latest_protocols = {}
    with store.connect() as conn:
        conn.row_factory = dict_row
        # Freeze writes to both source tables before streaming so rows created during
        # upload cannot be lost by the final TRUNCATE. Reads remain available.
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('kratos-legacy-evidence-archive'))")
        conn.execute("LOCK TABLE raw_artifacts, protocol_observations IN SHARE ROW EXCLUSIVE MODE")

        # Archive each raw artifact to an addressable object. Deterministic keys make retries safe.
        marker_exists = archive.exists(marker_key)
        def upload_raw_artifact(row):
            relative = f"raw-artifacts/{row['artifact_id']}/{row['content_sha256']}.txt"
            if archive.exists(relative + ".gz"):
                head = archive.head(relative + ".gz")
                if head.get("Metadata", {}).get("content_sha256") != row["content_sha256"]:
                    raise IOError("Existing raw artifact archive checksum metadata does not match source row")
                return row, archive.key(relative + ".gz")
            stored = archive.put_text(relative, row["content_text"], "text/plain; charset=utf-8")
            return row, stored["object_key"]

        with conn.cursor(name="kratos_raw_artifacts_export", row_factory=dict_row) as cur:
            cur.execute("SELECT artifact_id, run_id, observed_at, artifact_type, artifact_name, "
                        "content_sha256, byte_length, content_text FROM raw_artifacts ORDER BY artifact_id")
            if marker_exists:
                for row in _batched(cur, 100):
                    object_key = archive.key(f"raw-artifacts/{row['artifact_id']}/{row['content_sha256']}.txt.gz")
                    raw_metadata.append((
                        row["artifact_id"], row["run_id"], row["observed_at"], row["artifact_type"],
                        row["artifact_name"], row["content_sha256"], row["byte_length"],
                        (row["content_text"] or "")[:1200], archive.backend, object_key,
                    ))
            else:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    pending = []
                    for row_batch in _batched(cur, 32):
                        pending.extend(pool.submit(upload_raw_artifact, item) for item in row_batch)
                        if len(pending) >= 32:
                            for future in as_completed(pending):
                                item, object_key = future.result()
                                raw_metadata.append((
                                    item["artifact_id"], item["run_id"], item["observed_at"], item["artifact_type"],
                                    item["artifact_name"], item["content_sha256"], item["byte_length"],
                                    (item["content_text"] or "")[:1200], archive.backend, object_key,
                                ))
                            pending = []
                    for future in as_completed(pending):
                        item, object_key = future.result()
                        raw_metadata.append((
                            item["artifact_id"], item["run_id"], item["observed_at"], item["artifact_type"],
                            item["artifact_name"], item["content_sha256"], item["byte_length"],
                            (item["content_text"] or "")[:1200], archive.backend, object_key,
                        ))

        print(f"[archive] raw artifact objects verified={len(raw_metadata)}", flush=True)

        def protocol_rows():
            with conn.cursor(name="kratos_protocol_history_export", row_factory=dict_row) as cur:
                cur.execute("SELECT * FROM protocol_observations ORDER BY observation_id")
                for row in _batched(cur, 500):
                    key = (row["source"] or "", row["chain_key"] or "", row["protocol"] or "", row["product_id"] or "")
                    previous = latest_protocols.get(key)
                    if previous is None or row["observed_at"] >= previous["observed_at"]:
                        latest = dict(row)
                        latest["observation_key"] = _observation_key(row)
                        latest_protocols[key] = latest
                    yield row

        if marker_exists:
            # Rebuild compact state from the still-intact source tables after an interrupted attempt.
            for _ in protocol_rows():
                pass
            marker = json.loads(archive.get_text(marker_relative))
            protocol_archive = marker["protocol_history"]
            raw_count = marker["raw_artifact_count"]
        else:
            print(f"[archive] raw artifact metadata prepared={len(raw_metadata)}", flush=True)
            protocol_archive = archive.put_jsonl_rows(
                f"history/protocol-observations/{batch_id}.jsonl.gz", protocol_rows()
            )
            raw_count = len(raw_metadata)
            marker = {
                "batch_id": batch_id, "protocol_history": protocol_archive,
                "raw_artifact_count": raw_count, "verified": True,
            }
            archive.put_text(marker_relative, json.dumps(marker, sort_keys=True), "application/json")

        print(f"[archive] protocol history verified rows={protocol_archive.get('row_count', 0)}", flush=True)
        # All original content is now remotely archived and HEAD-verified. Compact atomically.
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("TRUNCATE TABLE raw_artifacts, protocol_observations")
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS storage_backend text")
                cur.execute("ALTER TABLE raw_artifacts ADD COLUMN IF NOT EXISTS object_key text")
                cur.execute("ALTER TABLE protocol_observations ADD COLUMN IF NOT EXISTS observation_key text")
                cur.executemany("""
                    INSERT INTO raw_artifacts
                    (artifact_id, run_id, observed_at, artifact_type, artifact_name,
                     content_sha256, byte_length, content_text, storage_backend, object_key)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, raw_metadata)
                protocol_values = []
                for row in latest_protocols.values():
                    protocol_values.append((
                        row["observation_id"], row["run_id"], row["observed_at"], row["source"],
                        row["chain_key"], row["protocol"], row["product_id"], row["contract_address"],
                        row["status"], row["tvl_usd"], row["apy"], row["apr"], row["last_harvest_block"],
                        Jsonb(row["payload"]), row["payload_sha256"], row["observation_key"],
                    ))
                cur.executemany("""
                    INSERT INTO protocol_observations
                    (observation_id, run_id, observed_at, source, chain_key, protocol, product_id,
                     contract_address, status, tvl_usd, apy, apr, last_harvest_block, payload,
                     payload_sha256, observation_key)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, protocol_values)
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

        protocol_count = len(latest_protocols)
        artifact_count = len(raw_metadata)

    return {
        "ok": True, "already_archived": False, "batch_id": batch_id,
        "protocol_history": protocol_archive, "raw_artifacts_archived": raw_count,
        "protocol_current_rows_retained": protocol_count,
        "raw_artifact_metadata_retained": artifact_count,
        "database_size_bytes": store.database_size_bytes(),
    }
