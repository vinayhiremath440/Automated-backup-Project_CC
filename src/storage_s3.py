"""S3-compatible object storage adapter targeting MinIO."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError


class MinIOStorageClient:
    """Wrapper around boto3 S3 client configured for MinIO."""

    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket_name: str,
        region_name: str = "us-east-1",
        s3_client: Any | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url
        self.bucket_name = bucket_name
        self.client = s3_client or boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region_name,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 3},
            ),
        )

    def ensure_bucket(self) -> None:
        """Ensure the target backup bucket exists in MinIO."""
        try:
            self.client.head_bucket(Bucket=self.bucket_name)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in ("404", "NoSuchBucket", "NotFound"):
                try:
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
        """Check connectivity to MinIO and verify bucket availability."""
        try:
            self.ensure_bucket()
            return True, f"Connected ({self.endpoint_url} / bucket '{self.bucket_name}')"
        except (BotoCoreError, ClientError, Exception) as exc:
            return False, f"Unreachable: {exc}"

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Upload an encrypted backup bundle to MinIO with custom object metadata."""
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
        """Download an object from MinIO to local_path."""
        local_path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket_name, object_key, str(local_path))

    def delete_object(self, object_key: str) -> None:
        """Delete an object from MinIO."""
        self.client.delete_object(Bucket=self.bucket_name, Key=object_key)

    def head_object(self, object_key: str) -> dict[str, Any] | None:
        """Return object head metadata if present in MinIO, else None."""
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
        """List objects stored under prefix in MinIO."""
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
