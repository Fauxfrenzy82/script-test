"""S3-compatible immutable evidence archive with a hard storage budget."""
from __future__ import annotations
import gzip
import hashlib
import io
import json
import os
import threading
from contextlib import contextmanager
import boto3
from botocore.config import Config

# The local lock serializes threads; a Neon advisory transaction lock serializes
# overlapping Render instances/deployments. The DB lock is held through the upload.
_BUDGET_LOCK = threading.RLock()
_USAGE_CACHE: dict[tuple[str, str], int] = {}


@contextmanager
def _distributed_budget_lock():
    with _BUDGET_LOCK:
        dsn = os.getenv("DATABASE_URL")
        if not dsn:
            # Local fallback for isolated tests or offline tooling. Production KRATOS
            # has DATABASE_URL, so its budget is coordinated across Render instances.
            yield
            return
        import psycopg
        with psycopg.connect(dsn, connect_timeout=10, application_name="kratos-storage-budget") as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (0x4B5241544F535F42,))
            yield


class StorageBudgetExceeded(RuntimeError):
    """Raised before an upload would cross the configured hard storage ceiling."""


class EvidenceArchive:
    def __init__(self):
        # Neon/Postgres is the authoritative store by default. External object storage
        # is opt-in only, so stale or invalid R2 credentials cannot block collection.
        external_archive_enabled = os.getenv("KRATOS_ENABLE_EXTERNAL_ARCHIVE", "false").lower() in ("1", "true", "yes")
        if not external_archive_enabled:
            self.backend = "neon-postgres"
            self.bucket = None
            self.prefix = ""
            self.endpoint = ""
            self.enabled = False
            self.max_bytes = max(1, int(os.getenv("OBJECT_STORAGE_MAX_BYTES", "9000000000")))
            self.warn_bytes = min(self.max_bytes, max(1, int(os.getenv("OBJECT_STORAGE_WARN_BYTES", "8000000000"))))
            self.client = None
            self._cache_key = ("", "")
            return
        configured_backend = os.getenv("OBJECT_STORAGE_BACKEND", "neon-object-storage").lower()
        self.backend = configured_backend
        if configured_backend in ("r2", "cloudflare-r2"):
            account_id = os.getenv("R2_ACCOUNT_ID", "").strip()
            endpoint = os.getenv("R2_ENDPOINT") or (
                f"https://{account_id}.r2.cloudflarestorage.com" if account_id else None
            )
            access = os.getenv("R2_ACCESS_KEY_ID")
            secret = os.getenv("R2_SECRET_ACCESS_KEY")
            self.bucket = os.getenv("R2_BUCKET")
            self.prefix = os.getenv("R2_PREFIX", "kratos").strip("/")
            region = os.getenv("R2_REGION", "auto")
            self.backend = "cloudflare-r2"
        else:
            endpoint = os.getenv("OBJECT_STORAGE_ENDPOINT")
            access = os.getenv("OBJECT_STORAGE_ACCESS_KEY_ID")
            secret = os.getenv("OBJECT_STORAGE_SECRET_ACCESS_KEY")
            self.bucket = os.getenv("OBJECT_STORAGE_BUCKET")
            self.prefix = os.getenv("OBJECT_STORAGE_PREFIX", "kratos").strip("/")
            region = os.getenv("OBJECT_STORAGE_REGION", "auto")
        self.endpoint = endpoint or ""
        self.enabled = bool(endpoint and access and secret and self.bucket)
        self.max_bytes = max(1, int(os.getenv("OBJECT_STORAGE_MAX_BYTES", "9000000000")))
        self.warn_bytes = min(self.max_bytes, max(1, int(os.getenv("OBJECT_STORAGE_WARN_BYTES", "8000000000"))))
        self.client = None
        if self.enabled:
            self.client = boto3.client(
                "s3", endpoint_url=endpoint,
                aws_access_key_id=access, aws_secret_access_key=secret,
                region_name=region,
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            )
        self._cache_key = (self.endpoint, str(self.bucket or ""))

    def key(self, relative: str) -> str:
        return "/".join(x for x in (self.prefix, relative.lstrip("/")) if x)

    def _scan_bucket_bytes_locked(self, refresh: bool = False) -> int:
        if self._cache_key in _USAGE_CACHE and not refresh:
            return _USAGE_CACHE[self._cache_key]
        if not self.enabled or self.client is None:
            return 0
        total = 0
        token = None
        while True:
            args = {"Bucket": self.bucket, "MaxKeys": 1000}
            if token:
                args["ContinuationToken"] = token
            page = self.client.list_objects_v2(**args)
            total += sum(int(item.get("Size", 0)) for item in page.get("Contents", []))
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
            if not token:
                raise IOError("Object storage listing was truncated without a continuation token")
        _USAGE_CACHE[self._cache_key] = total
        return total

    def usage_status(self, refresh: bool = False) -> dict:
        if not self.enabled:
            return {"enabled": False, "backend": self.backend, "reason": "storage_not_configured"}
        with _BUDGET_LOCK:
            used = self._scan_bucket_bytes_locked(refresh=refresh)
            return {
                "enabled": True, "backend": self.backend, "bucket": self.bucket,
                "used_bytes": used, "used_gb": round(used / 1_000_000_000, 3),
                "max_bytes": self.max_bytes, "max_gb": round(self.max_bytes / 1_000_000_000, 3),
                "warning_bytes": self.warn_bytes,
                "remaining_bytes": max(0, self.max_bytes - used),
                "writes_allowed": used < self.max_bytes,
                "warning": used >= self.warn_bytes,
            }

    def _existing_size_locked(self, key: str) -> int:
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
            return int(head.get("ContentLength", 0))
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            status = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("404", "NoSuchKey", "NotFound") or status == 404:
                return 0
            raise

    def _check_budget_locked(self, key: str, incoming_bytes: int) -> tuple[int, int]:
        # Refresh while holding the distributed lock so another Render instance's
        # completed upload is included before this write is admitted.
        used = self._scan_bucket_bytes_locked(refresh=True)
        previous_size = self._existing_size_locked(key)
        projected = used - previous_size + incoming_bytes
        if projected > self.max_bytes:
            raise StorageBudgetExceeded(
                f"Archive write blocked: projected bucket usage {projected} bytes "
                f"would exceed hard limit {self.max_bytes} bytes"
            )
        return used, previous_size

    def put_bytes(self, relative: str, payload: bytes, content_type: str,
                  metadata: dict[str, str] | None = None, content_encoding: str | None = None):
        if not self.enabled or self.client is None:
            raise RuntimeError("Object storage is not configured")
        digest = hashlib.sha256(payload).hexdigest()
        key = self.key(relative)
        with _distributed_budget_lock():
            used, previous_size = self._check_budget_locked(key, len(payload))
            try:
                self.client.put_object(
                    Bucket=self.bucket, Key=key, Body=payload,
                    ContentType=content_type, ContentEncoding=content_encoding,
                    Metadata={"sha256": digest, **(metadata or {})},
                )
                head = self.client.head_object(Bucket=self.bucket, Key=key)
                if int(head.get("ContentLength", -1)) != len(payload) or head.get("Metadata", {}).get("sha256") != digest:
                    raise IOError("Object archive verification failed")
                _USAGE_CACHE[self._cache_key] = used - previous_size + len(payload)
            except Exception:
                # A failed response can occur after the provider accepted the write.
                # Force a fresh listing before any subsequent upload.
                _USAGE_CACHE.pop(self._cache_key, None)
                raise
        return {"backend": self.backend, "bucket": self.bucket, "object_key": key,
                "sha256": digest, "stored_bytes": len(payload)}

    def put_text(self, relative: str, content: str, content_type: str = "text/plain; charset=utf-8"):
        raw = content.encode("utf-8", "replace")
        compressed = io.BytesIO()
        with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0, compresslevel=1) as gz:
            gz.write(raw)
        result = self.put_bytes(relative + ".gz", compressed.getvalue(), content_type,
                                {"content_sha256": hashlib.sha256(raw).hexdigest(),
                                 "content_bytes": str(len(raw)), "compression": "gzip"}, content_encoding="gzip")
        result["content_sha256"] = hashlib.sha256(raw).hexdigest()
        result["content_bytes"] = len(raw)
        return result

    def put_jsonl_rows(self, relative: str, rows, serializer=json.dumps):
        if not self.enabled or self.client is None:
            raise RuntimeError("Object storage is not configured")
        import tempfile
        digest = hashlib.sha256()
        row_count = 0
        with tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024, mode="w+b") as tmp:
            with gzip.GzipFile(fileobj=tmp, mode="wb", mtime=0, compresslevel=1) as gz:
                for row in rows:
                    line = (serializer(row, sort_keys=True, separators=(",", ":"), default=str) + "\n").encode()
                    digest.update(line)
                    gz.write(line)
                    row_count += 1
            stored_bytes = tmp.tell()
            tmp.seek(0)
            key = self.key(relative)
            with _distributed_budget_lock():
                used, previous_size = self._check_budget_locked(key, stored_bytes)
                try:
                    self.client.upload_fileobj(tmp, self.bucket, key, ExtraArgs={
                        "ContentType": "application/x-ndjson", "ContentEncoding": "gzip",
                        "Metadata": {"sha256": digest.hexdigest(), "row_count": str(row_count), "compression": "gzip"},
                    })
                    head = self.client.head_object(Bucket=self.bucket, Key=key)
                    meta = head.get("Metadata", {})
                    if (meta.get("sha256") != digest.hexdigest()
                            or int(meta.get("row_count", -1)) != row_count
                            or int(head.get("ContentLength", -1)) != stored_bytes):
                        raise IOError("JSONL archive verification failed")
                    _USAGE_CACHE[self._cache_key] = used - previous_size + stored_bytes
                except Exception:
                    _USAGE_CACHE.pop(self._cache_key, None)
                    raise
        return {"backend": self.backend, "bucket": self.bucket, "object_key": key,
                "sha256": digest.hexdigest(), "row_count": row_count, "stored_bytes": stored_bytes}

    def head(self, relative: str):
        if not self.enabled or self.client is None:
            raise RuntimeError("Object storage is not configured")
        return self.client.head_object(Bucket=self.bucket, Key=self.key(relative))

    def get_text(self, relative: str) -> str:
        if not self.enabled or self.client is None:
            raise RuntimeError("Object storage is not configured")
        response = self.client.get_object(Bucket=self.bucket, Key=self.key(relative))
        payload = response["Body"].read()
        return gzip.decompress(payload).decode("utf-8", "replace")

    def exists(self, relative: str):
        if not self.enabled or self.client is None:
            return False
        try:
            self.client.head_object(Bucket=self.bucket, Key=self.key(relative))
            return True
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            status = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("404", "NoSuchKey", "NotFound") or status == 404:
                return False
            raise


def archive_from_environment() -> EvidenceArchive:
    archive = EvidenceArchive()
    if not archive.enabled:
        raise RuntimeError(
            "Object storage is not configured: set the active backend's endpoint, "
            "access key, secret key and bucket"
        )
    return archive
