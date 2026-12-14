"""Core automated backup, integrity verification, retention, and recovery engine."""

from __future__ import annotations

import shutil
import tarfile
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import AppConfig
from src.crypto_utils import (
    ENCRYPTION_ALGORITHM,
    BackupDecryptionError,
    decrypt_file,
    encrypt_file,
    key_fingerprint,
    load_or_create_key,
    sha256_file,
)
from src.metadata_db import MetadataDB, utc_now_iso
from src.storage_s3 import MinIOStorageClient


class IntegrityVerificationError(Exception):
    """Raised when SHA-256 or manifest verification fails during restore."""


def _safe_extract_tar(tar_path: Path, destination: Path) -> None:
    """Safely extract tar.gz into destination while preventing path traversal."""
    destination.mkdir(parents=True, exist_ok=True)
    dest_resolved = destination.resolve()
    with tarfile.open(tar_path, "r:gz") as tar:
        for member in tar.getmembers():
            member_path = (destination / member.name).resolve()
            if not (
                member_path == dest_resolved
                or dest_resolved in member_path.parents
            ):
                raise IntegrityVerificationError(
                    f"Unsafe path detected in archive: {member.name}"
                )
        tar.extractall(path=destination)


class BackupRecoveryEngine:
    """Coordinates scanning, archiving, encryption, MinIO upload, and recovery."""

    def __init__(
        self,
        config: AppConfig,
        db: MetadataDB | None = None,
        storage: MinIOStorageClient | None = None,
    ) -> None:
        self.config = config
        self.config.ensure_directories()
        self.db = db or MetadataDB(self.config.sqlite_db_path)
        self.storage = storage or MinIOStorageClient(
            endpoint_url=self.config.minio_endpoint,
            access_key=self.config.minio_access_key,
            secret_key=self.config.minio_secret_key,
            bucket_name=self.config.minio_bucket,
            region_name=self.config.minio_region,
        )
        self.encryption_key = load_or_create_key(
            self.config.key_file_path, self.config.encryption_key_env
        )
        self.key_fp = key_fingerprint(self.encryption_key)
        self._op_lock = threading.Lock()

    def scan_source_files(self, source_dir: Path | None = None) -> list[dict[str, Any]]:
        """Scan source directory and compute SHA-256 checksums for every file."""
        target = source_dir or self.config.source_dir
        target.mkdir(parents=True, exist_ok=True)
        files: list[dict[str, Any]] = []
        for path in sorted(target.rglob("*")):
            if not path.is_file():
                continue
            if path.name == ".DS_Store":
                continue
            stat = path.stat()
            files.append(
                {
                    "relative_path": path.relative_to(target).as_posix(),
                    "size_bytes": int(stat.st_size),
                    "sha256": sha256_file(path),
                    "mtime": float(stat.st_mtime),
                }
            )
        return files

    @staticmethod
    def _manifests_match(
        current_files: list[dict[str, Any]],
        previous_files: list[dict[str, Any]],
    ) -> bool:
        """Return True if two file manifests have identical paths, sizes, and hashes."""
        current_sig = {
            (f["relative_path"], f["size_bytes"], f["sha256"]) for f in current_files
        }
        prev_sig = {
            (f["relative_path"], f["size_bytes"], f["sha256"]) for f in previous_files
        }
        return current_sig == prev_sig

    def create_backup(
        self,
        *,
        trigger_type: str = "manual",
        skip_if_unchanged: bool = False,
        retention_count: int | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Package, compress, encrypt, checksum, and upload a backup to MinIO."""
        with self._op_lock:
            started = time.perf_counter()
            current_files = self.scan_source_files()
            if not current_files:
                return {
                    "status": "skipped",
                    "message": "Source directory is empty; nothing to back up.",
                }

            if skip_if_unchanged:
                latest = self.db.get_latest_completed_backup()
                if latest is not None:
                    prev_files = self.db.get_backup_files(latest["backup_id"])
                    if self._manifests_match(current_files, prev_files):
                        return {
                            "status": "skipped",
                            "message": (
                                f"No file changes detected since v{latest['version_number']} "
                                f"({latest['backup_id']})."
                            ),
                        }

            version_number = self.db.get_next_version_number()
            timestamp_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_id = f"bkp_{timestamp_slug}_{uuid.uuid4().hex[:6]}"
            object_key = f"backups/v{version_number:04d}_{backup_id}.tar.gz.enc"
            raw_size = sum(item["size_bytes"] for item in current_files)

            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir)
                    archive_path = tmp_path / f"{backup_id}.tar.gz"
                    encrypted_path = tmp_path / f"{backup_id}.tar.gz.enc"

                    with tarfile.open(archive_path, "w:gz") as tar:
                        for item in current_files:
                            full_file = self.config.source_dir / item["relative_path"]
                            tar.add(full_file, arcname=item["relative_path"])

                    compressed_size = archive_path.stat().st_size
                    archive_sha256 = sha256_file(archive_path)

                    encrypt_file(archive_path, encrypted_path, self.encryption_key)
                    encrypted_size = encrypted_path.stat().st_size
                    encrypted_sha256 = sha256_file(encrypted_path)

                    self.storage.upload_file(
                        encrypted_path,
                        object_key,
                        metadata={
                            "backup-id": backup_id,
                            "version": str(version_number),
                            "archive-sha256": archive_sha256,
                            "encrypted-sha256": encrypted_sha256,
                            "file-count": str(len(current_files)),
                            "trigger-type": trigger_type,
                        },
                    )

                duration_ms = int((time.perf_counter() - started) * 1000)
                backup_record = {
                    "backup_id": backup_id,
                    "version_number": version_number,
                    "created_at": utc_now_iso(),
                    "trigger_type": trigger_type,
                    "status": "completed",
                    "bucket_name": self.config.minio_bucket,
                    "object_key": object_key,
                    "source_dir": str(self.config.source_dir),
                    "file_count": len(current_files),
                    "raw_size_bytes": raw_size,
                    "compressed_size_bytes": compressed_size,
                    "encrypted_size_bytes": encrypted_size,
                    "archive_sha256": archive_sha256,
                    "encrypted_sha256": encrypted_sha256,
                    "encryption_algo": ENCRYPTION_ALGORITHM,
                    "key_fingerprint": self.key_fp,
                    "duration_ms": duration_ms,
                    "notes": notes,
                }
                file_entries = [
                    {
                        "backup_id": backup_id,
                        "relative_path": item["relative_path"],
                        "size_bytes": item["size_bytes"],
                        "sha256": item["sha256"],
                        "mtime": item["mtime"],
                    }
                    for item in current_files
                ]
                self.db.record_backup(backup_record, file_entries)

                pruned_ids: list[str] = []
                if retention_count is not None and retention_count > 0:
                    pruned_ids = self.prune_old_backups(retention_count)

                return {
                    "status": "completed",
                    "backup": backup_record,
                    "pruned_ids": pruned_ids,
                    "message": (
                        f"Created v{version_number} ({backup_id}) — "
                        f"{len(current_files)} file(s), encrypted & uploaded to MinIO."
                    ),
                }
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                failed_record = {
                    "backup_id": backup_id,
                    "version_number": version_number,
                    "created_at": utc_now_iso(),
                    "trigger_type": trigger_type,
                    "status": "failed",
                    "bucket_name": self.config.minio_bucket,
                    "object_key": object_key,
                    "source_dir": str(self.config.source_dir),
                    "file_count": len(current_files),
                    "raw_size_bytes": raw_size,
                    "compressed_size_bytes": 0,
                    "encrypted_size_bytes": 0,
                    "archive_sha256": "",
                    "encrypted_sha256": "",
                    "encryption_algo": ENCRYPTION_ALGORITHM,
                    "key_fingerprint": self.key_fp,
                    "duration_ms": duration_ms,
                    "notes": f"Error: {exc}",
                }
                self.db.record_backup(failed_record, [])
                return {
                    "status": "failed",
                    "backup": failed_record,
                    "message": f"Backup failed: {exc}",
                }

    def prune_old_backups(self, keep_count: int) -> list[str]:
        """Delete oldest completed backups beyond keep_count from MinIO and SQLite."""
        if keep_count <= 0:
            return []
        completed = self.db.list_completed_backups_oldest_first()
        excess = len(completed) - keep_count
        if excess <= 0:
            return []

        pruned: list[str] = []
        for old_backup in completed[:excess]:
            try:
                self.storage.delete_object(old_backup["object_key"])
            except Exception:
                pass
            self.db.delete_backup_record(old_backup["backup_id"])
            pruned.append(old_backup["backup_id"])
        return pruned

    def delete_backup(self, backup_id: str) -> bool:
        """Delete a single backup version from MinIO and SQLite."""
        with self._op_lock:
            record = self.db.get_backup(backup_id)
            if not record:
                return False
            if record["status"] == "completed":
                try:
                    self.storage.delete_object(record["object_key"])
                except Exception:
                    pass
            self.db.delete_backup_record(backup_id)
            return True

    def verify_backup_integrity(self, backup_id: str) -> dict[str, Any]:
        """Verify S3 existence, encrypted SHA-256, Fernet HMAC, archive SHA-256, and files."""
        record = self.db.get_backup(backup_id)
        if not record:
            raise ValueError(f"Backup '{backup_id}' not found in metadata database.")
        if record["status"] != "completed":
            raise ValueError(f"Backup '{backup_id}' is not in completed state.")

        head = self.storage.head_object(record["object_key"])
        if head is None:
            return {
                "backup_id": backup_id,
                "s3_exists": False,
                "encrypted_sha256_match": False,
                "decryption_ok": False,
                "archive_sha256_match": False,
                "manifest_match": False,
                "verified": False,
                "details": "Object missing from MinIO storage.",
            }

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            enc_path = tmp_path / "download.tar.gz.enc"
            dec_path = tmp_path / "decrypted.tar.gz"
            extract_dir = tmp_path / "extracted"

            self.storage.download_file(record["object_key"], enc_path)
            actual_enc_sha = sha256_file(enc_path)
            enc_match = actual_enc_sha == record["encrypted_sha256"]

            decryption_ok = False
            archive_match = False
            manifest_match = False
            details = "All integrity checks passed."

            try:
                decrypt_file(enc_path, dec_path, self.encryption_key)
                decryption_ok = True
                actual_arch_sha = sha256_file(dec_path)
                archive_match = actual_arch_sha == record["archive_sha256"]
                if archive_match:
                    _safe_extract_tar(dec_path, extract_dir)
                    manifest = self.db.get_backup_files(backup_id)
                    manifest_match = self._verify_extracted_files(extract_dir, manifest)
                    if not manifest_match:
                        details = "Extracted file checksums do not match SQLite manifest."
                else:
                    details = "Decrypted archive SHA-256 mismatch."
            except BackupDecryptionError as exc:
                details = str(exc)

            verified = all([True, enc_match, decryption_ok, archive_match, manifest_match])
            if not enc_match and details == "All integrity checks passed.":
                details = "Encrypted bundle SHA-256 mismatch."

            return {
                "backup_id": backup_id,
                "s3_exists": True,
                "encrypted_sha256_match": enc_match,
                "decryption_ok": decryption_ok,
                "archive_sha256_match": archive_match,
                "manifest_match": manifest_match,
                "verified": verified,
                "details": details,
            }

    @staticmethod
    def _verify_extracted_files(
        extracted_root: Path,
        manifest: list[dict[str, Any]],
    ) -> bool:
        """Verify every file in manifest exists under extracted_root with matching SHA-256."""
        for entry in manifest:
            candidate = extracted_root / entry["relative_path"]
            if not candidate.is_file():
                return False
            if sha256_file(candidate) != entry["sha256"]:
                return False
        return True

    def restore_backup(
        self,
        backup_id: str,
        *,
        restore_mode: str = "isolated",
        custom_target_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Download, verify, decrypt, extract, and verify checksums for one-click recovery."""
        with self._op_lock:
            started = time.perf_counter()
            record = self.db.get_backup(backup_id)
            if not record:
                raise ValueError(f"Backup '{backup_id}' not found.")
            if record["status"] != "completed":
                raise ValueError(f"Cannot restore backup '{backup_id}' with status '{record['status']}'.")

            if custom_target_dir is not None:
                target_dir = custom_target_dir
            elif restore_mode == "in_place":
                target_dir = self.config.source_dir
            else:
                target_dir = self.config.restore_dir / backup_id

            restore_id = f"rst_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
            manifest = self.db.get_backup_files(backup_id)

            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir)
                    enc_path = tmp_path / "bundle.tar.gz.enc"
                    dec_path = tmp_path / "bundle.tar.gz"
                    staging_dir = tmp_path / "staging"

                    self.storage.download_file(record["object_key"], enc_path)
                    if sha256_file(enc_path) != record["encrypted_sha256"]:
                        raise IntegrityVerificationError(
                            "Encrypted object SHA-256 mismatch against SQLite metadata."
                        )

                    decrypt_file(enc_path, dec_path, self.encryption_key)
                    if sha256_file(dec_path) != record["archive_sha256"]:
                        raise IntegrityVerificationError(
                            "Decrypted archive SHA-256 mismatch against SQLite metadata."
                        )

                    _safe_extract_tar(dec_path, staging_dir)
                    if not self._verify_extracted_files(staging_dir, manifest):
                        raise IntegrityVerificationError(
                            "Restored file SHA-256 verification failed."
                        )

                    if restore_mode == "in_place" and target_dir.exists():
                        for child in list(target_dir.iterdir()):
                            if child.is_dir():
                                shutil.rmtree(child)
                            else:
                                child.unlink()
                    elif target_dir.exists():
                        shutil.rmtree(target_dir)

                    target_dir.mkdir(parents=True, exist_ok=True)
                    for item in staging_dir.iterdir():
                        dest = target_dir / item.name
                        if item.is_dir():
                            shutil.copytree(item, dest)
                        else:
                            shutil.copy2(item, dest)

                duration_ms = int((time.perf_counter() - started) * 1000)
                restore_record = {
                    "restore_id": restore_id,
                    "backup_id": backup_id,
                    "restored_at": utc_now_iso(),
                    "target_dir": str(target_dir),
                    "restore_mode": restore_mode,
                    "checksum_verified": 1,
                    "status": "completed",
                    "file_count": len(manifest),
                    "duration_ms": duration_ms,
                    "message": (
                        f"Restored v{record['version_number']} ({len(manifest)} files) "
                        f"with 100% SHA-256 & HMAC verification in {duration_ms} ms."
                    ),
                }
                self.db.record_restore(restore_record)
                return restore_record
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                failed_restore = {
                    "restore_id": restore_id,
                    "backup_id": backup_id,
                    "restored_at": utc_now_iso(),
                    "target_dir": str(target_dir),
                    "restore_mode": restore_mode,
                    "checksum_verified": 0,
                    "status": "failed",
                    "file_count": 0,
                    "duration_ms": duration_ms,
                    "message": f"Restore failed: {exc}",
                }
                self.db.record_restore(failed_restore)
                raise
