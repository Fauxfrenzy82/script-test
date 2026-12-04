"""S3-compatible immutable evidence archive for Neon Object Storage and Cloudflare R2."""
from __future__ import annotations
import gzip
import hashlib
import io
import json
import os
from datetime import datetime, timezone
from typing import Any
import boto3
from botocore.config import Config


class EvidenceArchive:
    def __init__(self):
        endpoint = os.getenv("OBJECT_STORAGE_ENDPOINT")
        access = os.getenv("OBJECT_STORAGE_ACCESS_KEY_ID")
        secret = os.getenv("OBJECT_STORAGE_SECRET_ACCESS_KEY")
        self.bucket = os.getenv("OBJECT_STORAGE_BUCKET")
        self.prefix = os.getenv("OBJECT_STORAGE_PREFIX", "kratos").strip("/")
        self.backend = os.getenv("OBJECT_STORAGE_BACKEND", "s3-compatible")
        self.enabled = bool(endpoint and access and secret and self.bucket)
        self.client = None
        if self.enabled:
            self.client = boto3.client(
                "s3", endpoint_url=endpoint,
                aws_access_key_id=access, aws_secret_access_key=secret,
                region_name=os.getenv("OBJECT_STORAGE_REGION", "auto"),
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            )

    def key(self, relative: str) -> str:
        return "/".join(x for x in (self.prefix, relative.lstrip("/")) if x)

    def put_bytes(self, relative: str, payload: bytes, content_type: str, metadata: dict[str, str] | None = None, content_encoding: str | None = None):
        if not self.enabled or self.client is None:
            raise RuntimeError("Object storage is not configured")
        digest = hashlib.sha256(payload).hexdigest()
        self.client.put_object(
            Bucket=self.bucket, Key=self.key(relative), Body=payload,
            ContentType=content_type, ContentEncoding=content_encoding, Metadata={"sha256": digest, **(metadata or {})},
        )
        head = self.client.head_object(Bucket=self.bucket, Key=self.key(relative))
        if int(head.get("ContentLength", -1)) != len(payload) or head.get("Metadata", {}).get("sha256") != digest:
            raise IOError("Object archive verification failed")
        return {"backend": self.backend, "bucket": self.bucket, "object_key": self.key(relative),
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
            tmp.seek(0)
            key = self.key(relative)
            self.client.upload_fileobj(tmp, self.bucket, key, ExtraArgs={
                "ContentType": "application/x-ndjson", "ContentEncoding": "gzip",
                "Metadata": {"sha256": digest.hexdigest(), "row_count": str(row_count), "compression": "gzip"},
            })
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        meta = head.get("Metadata", {})
        if meta.get("sha256") != digest.hexdigest() or int(meta.get("row_count", -1)) != row_count:
            raise IOError("JSONL archive verification failed")
        return {"backend": self.backend, "bucket": self.bucket, "object_key": key,
                "sha256": digest.hexdigest(), "row_count": row_count,
                "stored_bytes": int(head.get("ContentLength", 0))}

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
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise


def archive_from_environment() -> EvidenceArchive:
    archive = EvidenceArchive()
    if not archive.enabled:
        raise RuntimeError("Object storage is not configured: set OBJECT_STORAGE_ENDPOINT, ACCESS_KEY_ID, SECRET_ACCESS_KEY and BUCKET")
    return archive
