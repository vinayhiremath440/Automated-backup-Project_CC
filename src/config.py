"""Configuration settings for the Automated Backup and Recovery system."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    """Application configuration loaded from environment variables."""

    minio_endpoint: str
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str
    minio_region: str
    minio_console_url: str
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
        """Build configuration from environment variables with Docker-ready defaults."""
        base_data = Path(os.getenv("DATA_DIR", "/app/data"))
        metadata_dir = Path(os.getenv("METADATA_DIR", str(base_data / "metadata")))
        return cls(
            minio_endpoint=os.getenv("MINIO_ENDPOINT", "http://minio:9000"),
            minio_access_key=os.getenv("MINIO_ACCESS_KEY", "minioadmin"),
            minio_secret_key=os.getenv("MINIO_SECRET_KEY", "minioadmin123"),
            minio_bucket=os.getenv("MINIO_BUCKET", "cloud-backups"),
            minio_region=os.getenv("MINIO_REGION", "us-east-1"),
            minio_console_url=os.getenv("MINIO_CONSOLE_URL", "http://localhost:9001"),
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
        for directory in (self.source_dir, self.restore_dir, self.metadata_dir):
            directory.mkdir(parents=True, exist_ok=True)
