"""Cloud object storage adapters for MinIO S3, AWS S3, and Render Cloud Vault."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from src.crypto_utils import sha256_file

if TYPE_CHECKING:
    from src.config import AppConfig


class MinIOStorageClient:
    """Wrapper around boto3 S3 client supporting MinIO and native AWS S3."""

    def __init__(
        self,
        endpoint_url: str | None,
        access_key: str,
        secret_key: str,
        bucket_name: str,
        region_name: str = "us-east-1",
        s3_client: Any | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url
        self.bucket_name = bucket_name
        self.region_name = region_name

        if s3_client is not None:
            self.client = s3_client
        else:
            kwargs: dict[str, Any] = {
                "aws_access_key_id": access_key,
                "aws_secret_access_key": secret_key,
                "region_name": region_name,
                "config": BotoConfig(
                    signature_version="s3v4",
                    s3={"addressing_style": "path" if endpoint_url else "auto"},
                    connect_timeout=5,
                    read_timeout=30,
                    retries={"max_attempts": 3},
                ),
            }
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            self.client = boto3.client("s3", **kwargs)

    @property
    def backend_label(self) -> str:
        """Human-readable label for the configured S3 endpoint."""
        return "MinIO S3" if self.endpoint_url else "AWS S3"

    def ensure_bucket(self) -> None:
        """Ensure the target backup bucket exists in MinIO or AWS S3."""
        try:
            self.client.head_bucket(Bucket=self.bucket_name)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in ("404", "NoSuchBucket", "NotFound"):
                try:
                    if not self.endpoint_url and self.region_name != "us-east-1":
                        self.client.create_bucket(
                            Bucket=self.bucket_name,
                            CreateBucketConfiguration={
                                "LocationConstraint": self.region_name
                            },
                        )
                    else:
                        self.client.create_bucket(Bucket=self.bucket_name)
                except ClientError as create_exc:
                    create_code = str(
                        create_exc.response.get("Error", {}).get("Code", "")
                    )
                    if create_code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                        raise
            else:
                raise

    def health_check(self) -> tuple[bool, str]:
        """Check connectivity to S3 storage and verify bucket availability."""
        try:
            self.ensure_bucket()
            target = self.endpoint_url or f"s3.{self.region_name}.amazonaws.com"
            return True, f"Connected ({target} / bucket '{self.bucket_name}')"
        except (BotoCoreError, ClientError, Exception) as exc:
            return False, f"Unreachable: {exc}"

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Upload an encrypted backup bundle with custom object metadata."""
        self.ensure_bucket()
        extra_args = {"Metadata": metadata} if metadata else {}
        self.client.upload_file(
            str(local_path),
            self.bucket_name,
            object_key,
            ExtraArgs=extra_args or None,
        )
        return self.head_object(object_key) or {}

    def download_file(self, object_key: str, local_path: Path) -> None:
        """Download an object to local_path."""
        local_path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket_name, object_key, str(local_path))

    def delete_object(self, object_key: str) -> None:
        """Delete an object from S3 storage."""
        self.client.delete_object(Bucket=self.bucket_name, Key=object_key)

    def head_object(self, object_key: str) -> dict[str, Any] | None:
        """Return object head metadata if present in S3, else None."""
        try:
            resp = self.client.head_object(Bucket=self.bucket_name, Key=object_key)
            return {
                "size_bytes": int(resp.get("ContentLength", 0)),
                "etag": str(resp.get("ETag", "")).strip('"'),
                "last_modified": str(resp.get("LastModified", "")),
                "metadata": resp.get("Metadata", {}),
            }
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def list_objects(self, prefix: str = "backups/") -> list[dict[str, Any]]:
        """List objects stored under prefix in S3."""
        self.ensure_bucket()
        resp = self.client.list_objects_v2(Bucket=self.bucket_name, Prefix=prefix)
        contents = resp.get("Contents", [])
        return [
            {
                "key": obj["Key"],
                "size_bytes": int(obj["Size"]),
                "etag": str(obj.get("ETag", "")).strip('"'),
                "last_modified": str(obj.get("LastModified", "")),
            }
            for obj in contents
        ]


class CloudVaultStorageClient:
    """S3-compatible object vault for single-container cloud deploys (e.g., Render)."""

    backend_label = "Render Cloud Vault"

    def __init__(self, vault_dir: Path, bucket_name: str) -> None:
        self.vault_dir = vault_dir
        self.bucket_name = bucket_name
        self.bucket_root = self.vault_dir / self.bucket_name
        self.ensure_bucket()

    def ensure_bucket(self) -> None:
        """Ensure the local cloud vault bucket directory exists."""
        self.bucket_root.mkdir(parents=True, exist_ok=True)

    def health_check(self) -> tuple[bool, str]:
        """Verify the cloud vault storage path is writable."""
        try:
            self.ensure_bucket()
            return True, f"Connected (Render Cloud Vault / bucket '{self.bucket_name}')"
        except Exception as exc:
            return False, f"Unavailable: {exc}"

    def _object_path(self, object_key: str) -> Path:
        clean_key = object_key.lstrip("/\\")
        target = (self.bucket_root / clean_key).resolve()
        root_resolved = self.bucket_root.resolve()
        if root_resolved not in target.parents:
            raise ValueError(f"Invalid object key: {object_key}")
        return target

    @staticmethod
    def _meta_path(obj_path: Path) -> Path:
        return Path(f"{obj_path}.meta.json")

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Store an encrypted backup bundle and object metadata in the cloud vault."""
        self.ensure_bucket()
        target = self._object_path(object_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_path, target)

        info = {
            "size_bytes": int(target.stat().st_size),
            "etag": sha256_file(target)[:32],
            "last_modified": datetime.now(timezone.utc).isoformat(),
            "metadata": metadata or {},
        }
        self._meta_path(target).write_text(json.dumps(info, indent=2), encoding="utf-8")
        return info

    def download_file(self, object_key: str, local_path: Path) -> None:
        """Copy a stored encrypted object from the cloud vault to local_path."""
        target = self._object_path(object_key)
        if not target.is_file():
            raise FileNotFoundError(f"Object '{object_key}' not found in cloud vault.")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, local_path)

    def delete_object(self, object_key: str) -> None:
        """Delete an object and its metadata sidecar from the cloud vault."""
        target = self._object_path(object_key)
        if target.exists():
            target.unlink()
        meta = self._meta_path(target)
        if meta.exists():
            meta.unlink()

    def head_object(self, object_key: str) -> dict[str, Any] | None:
        """Return stored object metadata if present, else None."""
        target = self._object_path(object_key)
        if not target.is_file():
            return None
        meta = self._meta_path(target)
        if meta.is_file():
            return json.loads(meta.read_text(encoding="utf-8"))
        return {
            "size_bytes": int(target.stat().st_size),
            "etag": sha256_file(target)[:32],
            "last_modified": datetime.fromtimestamp(
                target.stat().st_mtime, timezone.utc
            ).isoformat(),
            "metadata": {},
        }

    def list_objects(self, prefix: str = "backups/") -> list[dict[str, Any]]:
        """List encrypted objects stored under prefix in the cloud vault."""
        self.ensure_bucket()
        items: list[dict[str, Any]] = []
        for path in sorted(self.bucket_root.rglob("*")):
            if not path.is_file() or path.name.endswith(".meta.json"):
                continue
            rel = path.relative_to(self.bucket_root).as_posix()
            if not rel.startswith(prefix):
                continue
            head = self.head_object(rel) or {}
            items.append(
                {
                    "key": rel,
                    "size_bytes": int(head.get("size_bytes", path.stat().st_size)),
                    "etag": str(head.get("etag", "")),
                    "last_modified": str(head.get("last_modified", "")),
                }
            )
        return items


def create_storage_client(
    config: "AppConfig",
) -> MinIOStorageClient | CloudVaultStorageClient:
    """Instantiate the configured cloud object storage client."""
    if config.storage_backend == "cloud_vault":
        return CloudVaultStorageClient(
            vault_dir=config.cloud_vault_dir,
            bucket_name=config.minio_bucket,
        )
    return MinIOStorageClient(
        endpoint_url=config.minio_endpoint,
        access_key=config.minio_access_key,
        secret_key=config.minio_secret_key,
        bucket_name=config.minio_bucket,
        region_name=config.minio_region,
    )
