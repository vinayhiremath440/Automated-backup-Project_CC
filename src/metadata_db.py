"""SQLite metadata store for backup versions, file manifests, restore logs, and config."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class MetadataDB:
    """Thread-safe SQLite repository for backup versioning and recovery auditing."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.init_db()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=30.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA journal_mode = WAL;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self) -> None:
        """Create schema tables if they do not yet exist."""
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS backups (
                    backup_id TEXT PRIMARY KEY,
                    version_number INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    bucket_name TEXT NOT NULL,
                    object_key TEXT NOT NULL,
                    source_dir TEXT NOT NULL,
                    file_count INTEGER NOT NULL,
                    raw_size_bytes INTEGER NOT NULL,
                    compressed_size_bytes INTEGER NOT NULL,
                    encrypted_size_bytes INTEGER NOT NULL,
                    archive_sha256 TEXT NOT NULL,
                    encrypted_sha256 TEXT NOT NULL,
                    encryption_algo TEXT NOT NULL,
                    key_fingerprint TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    notes TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS backup_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    backup_id TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    FOREIGN KEY (backup_id) REFERENCES backups(backup_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_backup_files_backup_id
                    ON backup_files(backup_id);

                CREATE TABLE IF NOT EXISTS restore_logs (
                    restore_id TEXT PRIMARY KEY,
                    backup_id TEXT NOT NULL,
                    restored_at TEXT NOT NULL,
                    target_dir TEXT NOT NULL,
                    restore_mode TEXT NOT NULL,
                    checksum_verified INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    file_count INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    message TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS scheduler_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL,
                    interval_minutes INTEGER NOT NULL,
                    retention_count INTEGER NOT NULL,
                    skip_if_unchanged INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            existing = conn.execute(
                "SELECT id FROM scheduler_config WHERE id = 1"
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO scheduler_config (
                        id, enabled, interval_minutes, retention_count,
                        skip_if_unchanged, updated_at
                    ) VALUES (1, 1, 5, 10, 1, ?)
                    """,
                    (utc_now_iso(),),
                )

    def get_next_version_number(self) -> int:
        """Return the next sequential version number."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS max_ver FROM backups"
            ).fetchone()
            return int(row["max_ver"]) + 1

    def record_backup(
        self,
        backup_record: dict[str, Any],
        file_entries: list[dict[str, Any]],
    ) -> None:
        """Persist a backup record and its per-file SHA-256 manifest atomically."""
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO backups (
                    backup_id, version_number, created_at, trigger_type, status,
                    bucket_name, object_key, source_dir, file_count,
                    raw_size_bytes, compressed_size_bytes, encrypted_size_bytes,
                    archive_sha256, encrypted_sha256, encryption_algo,
                    key_fingerprint, duration_ms, notes
                ) VALUES (
                    :backup_id, :version_number, :created_at, :trigger_type, :status,
                    :bucket_name, :object_key, :source_dir, :file_count,
                    :raw_size_bytes, :compressed_size_bytes, :encrypted_size_bytes,
                    :archive_sha256, :encrypted_sha256, :encryption_algo,
                    :key_fingerprint, :duration_ms, :notes
                )
                """,
                backup_record,
            )
            if file_entries:
                conn.executemany(
                    """
                    INSERT INTO backup_files (
                        backup_id, relative_path, size_bytes, sha256, mtime
                    ) VALUES (
                        :backup_id, :relative_path, :size_bytes, :sha256, :mtime
                    )
                    """,
                    file_entries,
                )

    def list_backups(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return backup versions ordered newest first."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM backups
                ORDER BY version_number DESC, created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_backup(self, backup_id: str) -> dict[str, Any] | None:
        """Return metadata for a specific backup_id, or None if missing."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM backups WHERE backup_id = ?",
                (backup_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_backup_files(self, backup_id: str) -> list[dict[str, Any]]:
        """Return the file manifest entries belonging to a backup."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT relative_path, size_bytes, sha256, mtime
                FROM backup_files
                WHERE backup_id = ?
                ORDER BY relative_path ASC
                """,
                (backup_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_latest_completed_backup(self) -> dict[str, Any] | None:
        """Return the most recent successfully completed backup."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM backups
                WHERE status = 'completed'
                ORDER BY version_number DESC, created_at DESC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def list_completed_backups_oldest_first(self) -> list[dict[str, Any]]:
        """Return all completed backups ordered oldest first (for retention pruning)."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM backups
                WHERE status = 'completed'
                ORDER BY version_number ASC, created_at ASC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def delete_backup_record(self, backup_id: str) -> None:
        """Delete a backup version and its cascaded file manifest rows."""
        with self._connection() as conn:
            conn.execute("DELETE FROM backups WHERE backup_id = ?", (backup_id,))

    def record_restore(self, restore_record: dict[str, Any]) -> None:
        """Insert a recovery audit log entry."""
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO restore_logs (
                    restore_id, backup_id, restored_at, target_dir,
                    restore_mode, checksum_verified, status,
                    file_count, duration_ms, message
                ) VALUES (
                    :restore_id, :backup_id, :restored_at, :target_dir,
                    :restore_mode, :checksum_verified, :status,
                    :file_count, :duration_ms, :message
                )
                """,
                restore_record,
            )

    def list_restore_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recovery audit logs ordered newest first."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM restore_logs
                ORDER BY restored_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_scheduler_config(self) -> dict[str, Any]:
        """Return persisted scheduler settings."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM scheduler_config WHERE id = 1"
            ).fetchone()
            return dict(row)

    def update_scheduler_config(
        self,
        *,
        enabled: bool,
        interval_minutes: int,
        retention_count: int,
        skip_if_unchanged: bool,
    ) -> dict[str, Any]:
        """Persist updated scheduler configuration."""
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE scheduler_config
                SET enabled = ?,
                    interval_minutes = ?,
                    retention_count = ?,
                    skip_if_unchanged = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (
                    1 if enabled else 0,
                    max(1, int(interval_minutes)),
                    max(0, int(retention_count)),
                    1 if skip_if_unchanged else 0,
                    utc_now_iso(),
                ),
            )
        return self.get_scheduler_config()

    def get_dashboard_stats(self) -> dict[str, Any]:
        """Compute summary metrics for the dashboard."""
        with self._connection() as conn:
            backup_agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_records,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_count,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                    COALESCE(SUM(CASE WHEN status = 'completed' THEN raw_size_bytes ELSE 0 END), 0) AS total_raw_bytes,
                    COALESCE(SUM(CASE WHEN status = 'completed' THEN encrypted_size_bytes ELSE 0 END), 0) AS total_encrypted_bytes,
                    COALESCE(AVG(CASE WHEN status = 'completed' THEN duration_ms END), 0) AS avg_backup_ms
                FROM backups
                """
            ).fetchone()
            restore_agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_restores,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS successful_restores,
                    COALESCE(AVG(CASE WHEN status = 'completed' THEN duration_ms END), 0) AS avg_rto_ms
                FROM restore_logs
                """
            ).fetchone()
            latest = self.get_latest_completed_backup()
            return {
                "total_records": int(backup_agg["total_records"] or 0),
                "completed_count": int(backup_agg["completed_count"] or 0),
                "failed_count": int(backup_agg["failed_count"] or 0),
                "total_raw_bytes": int(backup_agg["total_raw_bytes"] or 0),
                "total_encrypted_bytes": int(backup_agg["total_encrypted_bytes"] or 0),
                "avg_backup_ms": round(float(backup_agg["avg_backup_ms"] or 0), 1),
                "total_restores": int(restore_agg["total_restores"] or 0),
                "successful_restores": int(restore_agg["successful_restores"] or 0),
                "avg_rto_ms": round(float(restore_agg["avg_rto_ms"] or 0), 1),
                "latest_backup": latest,
            }
