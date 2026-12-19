# KRATOS evidence archive and Neon compaction

## Purpose

Neon is the queryable index and operational state store. Cloudflare R2 holds complete historical evidence and large artifacts. The worker must not silently fall back to growing Neon when R2 is unavailable.

## Storage limits

- External evidence archive: `KRATOS_ENABLE_EXTERNAL_ARCHIVE=true`.
- Hard R2 object-size budget: `OBJECT_STORAGE_MAX_BYTES=9000000000` (9 GB).
- Warning threshold: `OBJECT_STORAGE_WARN_BYTES=8000000000` (8 GB).
- Neon database-only write threshold: `KRATOS_NEON_WRITE_LIMIT_BYTES=900000000` (900 MB).
- If R2 is unavailable or the Neon database is above its write threshold, large evidence writes fail closed rather than filling Neon.

The 9 GB value is a bucket occupancy ceiling, not a monthly billing cap. R2 request charges and account billing remain separate.

## One-time legacy archive

`KRATOS_ARCHIVE_LEGACY=1` triggers the one-time migration during startup, before schema migrations and research workers start. Do not enable it without operator approval.

The migration:

1. Requires an enabled R2 backend with valid credentials and remaining hard-budget capacity.
2. Takes a transaction-scoped advisory lock and blocks concurrent writes to `raw_artifacts` and `protocol_observations`.
3. Uploads every complete raw artifact to a deterministic R2 object key and verifies existing object checksum metadata on retries.
4. Streams complete protocol-observation history to a compressed JSONL object.
5. Writes a migration marker and protocol-history manifest with its object key, checksum and row count; raw-artifact object keys and checksums remain on their corresponding Neon metadata rows.
6. In one database transaction, truncates and rebuilds the two large tables with compact searchable metadata, previews and R2 pointers; it retains the latest protocol state in Neon.
7. Releases the locks only after the metadata compaction commits.

A failed upload or failed compaction leaves the source tables intact. Deterministic object keys and the migration marker make retries idempotent. The full historical payloads remain in R2; the Neon rows retain the metadata and pointers needed to retrieve them.

After a successful migration, set `KRATOS_ARCHIVE_LEGACY=0`. New artifacts and protocol history continue to use R2 automatically.

## Verification

Inspect the `[storage-archive]` startup log for backend, bucket usage, hard limit, remaining bytes and warning state. Inspect the `[archive]` completion log for row counts and the resulting Neon database size. Do not enable contract deployment or live execution until the archive is verified and the Morpho schema migrations complete.
