"""Configuration settings for the Automated Backup and Recovery system."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    """Application configuration loaded from environment variables."""

    storage_backend: str
    minio_endpoint: str | None
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str
    minio_region: str
    minio_console_url: str | None
    cloud_vault_dir: Path
    render_external_url: str | None
    source_dir: Path
    restore_dir: Path
    metadata_dir: Path
    sqlite_db_path: Path
    key_file_path: Path
    encryption_key_env: str | None
    default_interval_minutes: int
    default_retention_count: int

    @classmethod
    def from_env(cls) -> "AppConfig":
        """Build configuration from environment variables for Docker, Render, or AWS S3."""
        base_data = Path(os.getenv("DATA_DIR", "/app/data"))
        metadata_dir = Path(os.getenv("METADATA_DIR", str(base_data / "metadata")))
        render_url = os.getenv("RENDER_EXTERNAL_URL") or None
        is_render = os.getenv("RENDER", "").lower() == "true" or bool(render_url)

        aws_key = os.getenv("AWS_ACCESS_KEY_ID") or None
        aws_secret = os.getenv("AWS_SECRET_ACCESS_KEY") or None
        s3_endpoint = os.getenv("S3_ENDPOINT_URL") or os.getenv("MINIO_ENDPOINT") or None

        raw_backend = os.getenv("STORAGE_BACKEND", "auto").strip().lower()
        if raw_backend == "auto":
            if aws_key and aws_secret and not s3_endpoint:
                resolved_backend = "aws_s3"
            elif s3_endpoint and not (is_render and s3_endpoint == "http://minio:9000"):
                resolved_backend = "minio"
            elif is_render:
                resolved_backend = "cloud_vault"
            else:
                resolved_backend = "minio"
        else:
            resolved_backend = raw_backend

        if resolved_backend == "aws_s3":
            endpoint_url = None
            console_url = None
        elif resolved_backend == "minio":
            endpoint_url = s3_endpoint or "http://minio:9000"
            console_url = os.getenv("MINIO_CONSOLE_URL", "http://localhost:9001")
        else:
            endpoint_url = None
            console_url = None

        return cls(
            storage_backend=resolved_backend,
            minio_endpoint=endpoint_url,
            minio_access_key=aws_key or os.getenv("MINIO_ACCESS_KEY", "minioadmin"),
            minio_secret_key=aws_secret or os.getenv("MINIO_SECRET_KEY", "minioadmin123"),
            minio_bucket=os.getenv("S3_BUCKET") or os.getenv("MINIO_BUCKET", "cloud-backups"),
            minio_region=os.getenv("AWS_REGION") or os.getenv("MINIO_REGION", "us-east-1"),
            minio_console_url=console_url,
            cloud_vault_dir=Path(
                os.getenv("CLOUD_VAULT_DIR", str(base_data / "cloud_vault"))
            ),
            render_external_url=render_url,
            source_dir=Path(os.getenv("SOURCE_DIR", str(base_data / "source"))),
            restore_dir=Path(os.getenv("RESTORE_DIR", str(base_data / "restored"))),
            metadata_dir=metadata_dir,
            sqlite_db_path=Path(
                os.getenv("SQLITE_DB_PATH", str(metadata_dir / "backups.db"))
            ),
            key_file_path=Path(
                os.getenv("KEY_FILE_PATH", str(metadata_dir / ".encryption.key"))
            ),
            encryption_key_env=os.getenv("BACKUP_ENCRYPTION_KEY") or None,
            default_interval_minutes=int(os.getenv("DEFAULT_INTERVAL_MINUTES", "5")),
            default_retention_count=int(os.getenv("DEFAULT_RETENTION_COUNT", "10")),
        )

    def ensure_directories(self) -> None:
        """Create required local directories if they do not exist."""
        dirs = [self.source_dir, self.restore_dir, self.metadata_dir]
        if self.storage_backend == "cloud_vault":
            dirs.append(self.cloud_vault_dir)
        for directory in dirs:
            directory.mkdir(parents=True, exist_ok=True)
