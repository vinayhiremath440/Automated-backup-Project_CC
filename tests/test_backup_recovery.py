"""Unit and integration tests for the Automated Backup and Recovery system."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from src.backup_engine import BackupRecoveryEngine, IntegrityVerificationError
from src.config import AppConfig
from src.crypto_utils import (
    BackupDecryptionError,
    decrypt_file,
    derive_key_from_passphrase,
    encrypt_file,
    load_or_create_key,
    sha256_file,
)
from src.sample_data import (
    seed_sample_workload,
    simulate_accidental_deletion,
    simulate_file_corruption,
)
from src.scheduler_service import BackupSchedulerService
from src.storage_s3 import CloudVaultStorageClient, MinIOStorageClient


class InMemoryS3Client:
    """Lightweight in-memory S3 client mock compatible with MinIOStorageClient."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, dict[str, Any]]] = {}

    @staticmethod
    def _not_found(code: str, msg: str) -> ClientError:
        return ClientError({"Error": {"Code": code, "Message": msg}}, "S3Op")

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        if Bucket not in self.buckets:
            raise self._not_found("404", "Not Found")
        return {}

    def create_bucket(self, Bucket: str) -> dict[str, Any]:
        self.buckets.setdefault(Bucket, {})
        return {}

    def upload_file(
        self,
        Filename: str,
        Bucket: str,
        Key: str,
        ExtraArgs: dict[str, Any] | None = None,
    ) -> None:
        if Bucket not in self.buckets:
            raise self._not_found("NoSuchBucket", "Bucket missing")
        data = Path(Filename).read_bytes()
        metadata = (ExtraArgs or {}).get("Metadata", {})
        self.buckets[Bucket][Key] = {
            "data": data,
            "metadata": dict(metadata),
            "etag": sha256_file(Path(Filename))[:16],
        }

    def download_file(self, Bucket: str, Key: str, Filename: str) -> None:
        obj = self.buckets.get(Bucket, {}).get(Key)
        if obj is None:
            raise self._not_found("NoSuchKey", "Key missing")
        Path(Filename).write_bytes(obj["data"])

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        obj = self.buckets.get(Bucket, {}).get(Key)
        if obj is None:
            raise self._not_found("404", "Not Found")
        return {
            "ContentLength": len(obj["data"]),
            "ETag": f'"{obj["etag"]}"',
            "LastModified": "2026-12-13T00:00:00Z",
            "Metadata": obj["metadata"],
        }

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.buckets.get(Bucket, {}).pop(Key, None)
        return {}

    def list_objects_v2(self, Bucket: str, Prefix: str = "") -> dict[str, Any]:
        if Bucket not in self.buckets:
            raise self._not_found("NoSuchBucket", "Bucket missing")
        contents = [
            {
                "Key": k,
                "Size": len(v["data"]),
                "ETag": f'"{v["etag"]}"',
                "LastModified": "2026-12-13T00:00:00Z",
            }
            for k, v in sorted(self.buckets[Bucket].items())
            if k.startswith(Prefix)
        ]
        return {"Contents": contents}


@pytest.fixture()
def engine_env(tmp_path: Path) -> tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client]:
    config = AppConfig(
        storage_backend="minio",
        minio_endpoint="http://mock-minio:9000",
        minio_access_key="minioadmin",
        minio_secret_key="minioadmin123",
        minio_bucket="cloud-backups-test",
        minio_region="us-east-1",
        minio_console_url="http://localhost:9001",
        cloud_vault_dir=tmp_path / "cloud_vault",
        render_external_url=None,
        source_dir=tmp_path / "source",
        restore_dir=tmp_path / "restored",
        metadata_dir=tmp_path / "metadata",
        sqlite_db_path=tmp_path / "metadata" / "backups.db",
        key_file_path=tmp_path / "metadata" / ".encryption.key",
        encryption_key_env="unit-test-passphrase",
        default_interval_minutes=5,
        default_retention_count=10,
    )
    mock_s3 = InMemoryS3Client()
    storage = MinIOStorageClient(
        endpoint_url=config.minio_endpoint,
        access_key=config.minio_access_key,
        secret_key=config.minio_secret_key,
        bucket_name=config.minio_bucket,
        s3_client=mock_s3,
    )
    engine = BackupRecoveryEngine(config, storage=storage)
    seed_sample_workload(config.source_dir)
    return config, engine, mock_s3


def test_encryption_roundtrip_and_tamper_detection(tmp_path: Path) -> None:
    key = derive_key_from_passphrase("secret-cloud-key")
    plain = tmp_path / "plain.txt"
    enc = tmp_path / "plain.enc"
    dec = tmp_path / "plain.dec"
    plain.write_text("confidential cloud payload", encoding="utf-8")

    encrypt_file(plain, enc, key)
    assert enc.read_bytes() != plain.read_bytes()

    decrypt_file(enc, dec, key)
    assert dec.read_text(encoding="utf-8") == "confidential cloud payload"

    # Tamper with ciphertext byte
    tampered = bytearray(enc.read_bytes())
    tampered[-10] ^= 0xFF
    enc.write_bytes(bytes(tampered))
    with pytest.raises(BackupDecryptionError):
        decrypt_file(enc, dec, key)


def test_key_persistence(tmp_path: Path) -> None:
    key_path = tmp_path / ".encryption.key"
    k1 = load_or_create_key(key_path, None)
    k2 = load_or_create_key(key_path, None)
    assert k1 == k2


def test_backup_verify_disaster_and_inplace_recovery(
    engine_env: tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client],
) -> None:
    config, engine, _ = engine_env
    original_files = {
        f["relative_path"]: f["sha256"] for f in engine.scan_source_files()
    }
    assert len(original_files) == 3

    # Create v1 backup
    res = engine.create_backup(trigger_type="manual", notes="v1 baseline")
    assert res["status"] == "completed"
    bkp_id = res["backup"]["backup_id"]
    assert res["backup"]["version_number"] == 1

    # Verify integrity against MinIO & SQLite
    report = engine.verify_backup_integrity(bkp_id)
    assert report["verified"] is True
    assert report["s3_exists"] is True
    assert report["encrypted_sha256_match"] is True
    assert report["decryption_ok"] is True
    assert report["archive_sha256_match"] is True
    assert report["manifest_match"] is True

    # Smart backup skips when unchanged
    skipped = engine.create_backup(trigger_type="scheduled", skip_if_unchanged=True)
    assert skipped["status"] == "skipped"

    # Simulate catastrophic deletion
    removed = simulate_accidental_deletion(config.source_dir)
    assert removed == 3
    assert engine.scan_source_files() == []

    # One-click in-place recovery
    restore_res = engine.restore_backup(bkp_id, restore_mode="in_place")
    assert restore_res["status"] == "completed"
    assert restore_res["checksum_verified"] == 1
    assert restore_res["file_count"] == 3

    restored_files = {
        f["relative_path"]: f["sha256"] for f in engine.scan_source_files()
    }
    assert restored_files == original_files


def test_isolated_restore_and_corruption_recovery(
    engine_env: tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client],
) -> None:
    config, engine, _ = engine_env
    res = engine.create_backup(trigger_type="manual")
    bkp_id = res["backup"]["backup_id"]
    expected = {f["relative_path"]: f["sha256"] for f in engine.scan_source_files()}

    corrupted = simulate_file_corruption(config.source_dir)
    assert corrupted is not None
    current = {f["relative_path"]: f["sha256"] for f in engine.scan_source_files()}
    assert current != expected

    iso = engine.restore_backup(bkp_id, restore_mode="isolated")
    iso_path = Path(iso["target_dir"])
    assert iso_path.exists()
    iso_files = {
        f["relative_path"]: f["sha256"] for f in engine.scan_source_files(iso_path)
    }
    assert iso_files == expected


def test_tampered_s3_object_rejected_on_restore(
    engine_env: tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client],
) -> None:
    config, engine, mock_s3 = engine_env
    res = engine.create_backup(trigger_type="manual")
    bkp = res["backup"]

    # Corrupt object directly inside MinIO
    mock_s3.buckets[config.minio_bucket][bkp["object_key"]]["data"] = b"corrupted-bytes"

    with pytest.raises(IntegrityVerificationError):
        engine.restore_backup(bkp["backup_id"], restore_mode="isolated")

    logs = engine.db.list_restore_logs()
    assert logs[0]["status"] == "failed"


def test_retention_policy_pruning(
    engine_env: tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client],
) -> None:
    config, engine, mock_s3 = engine_env
    for i in range(4):
        (config.source_dir / f"extra_{i}.txt").write_text(f"payload-{i}", encoding="utf-8")
        res = engine.create_backup(trigger_type="manual", retention_count=2)
        assert res["status"] == "completed"

    remaining = engine.db.list_backups()
    assert len(remaining) == 2
    assert [b["version_number"] for b in remaining] == [4, 3]
    assert len(mock_s3.buckets[config.minio_bucket]) == 2


def test_scheduler_service_lifecycle(
    engine_env: tuple[AppConfig, BackupRecoveryEngine, InMemoryS3Client],
) -> None:
    _, engine, _ = engine_env
    scheduler = BackupSchedulerService(engine)
    try:
        status = scheduler.get_status()
        assert status["running"] is True
        assert status["enabled"] is True
        assert status["next_run_at"] is not None

        scheduler.update_schedule(
            enabled=False,
            interval_minutes=15,
            retention_count=5,
            skip_if_unchanged=False,
        )
        updated = scheduler.get_status()
        assert updated["enabled"] is False
        assert updated["interval_minutes"] == 15
        assert updated["retention_count"] == 5
        assert updated["next_run_at"] is None
    finally:
        scheduler.shutdown()


def test_render_cloud_vault_end_to_end(tmp_path: Path) -> None:
    config = AppConfig(
        storage_backend="cloud_vault",
        minio_endpoint=None,
        minio_access_key="unused",
        minio_secret_key="unused",
        minio_bucket="render-backups",
        minio_region="us-east-1",
        minio_console_url=None,
        cloud_vault_dir=tmp_path / "cloud_vault",
        render_external_url="https://automated-backup-recovery.onrender.com",
        source_dir=tmp_path / "source",
        restore_dir=tmp_path / "restored",
        metadata_dir=tmp_path / "metadata",
        sqlite_db_path=tmp_path / "metadata" / "backups.db",
        key_file_path=tmp_path / "metadata" / ".encryption.key",
        encryption_key_env="render-test-key",
        default_interval_minutes=5,
        default_retention_count=10,
    )
    engine = BackupRecoveryEngine(config)
    assert isinstance(engine.storage, CloudVaultStorageClient)
    seed_sample_workload(config.source_dir)

    res = engine.create_backup(trigger_type="manual", notes="render backup")
    assert res["status"] == "completed"
    bkp_id = res["backup"]["backup_id"]
    assert len(engine.storage.list_objects()) == 1

    ok, _ = engine.storage.health_check()
    assert ok is True
    assert engine.verify_backup_integrity(bkp_id)["verified"] is True

    simulate_accidental_deletion(config.source_dir)
    assert engine.scan_source_files() == []
    rst = engine.restore_backup(bkp_id, restore_mode="in_place")
    assert rst["status"] == "completed"
    assert len(engine.scan_source_files()) == 3


def test_config_auto_backend_selection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("MINIO_ENDPOINT", raising=False)
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)

    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://demo.onrender.com")
    render_cfg = AppConfig.from_env()
    assert render_cfg.storage_backend == "cloud_vault"

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIATEST")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-test")
    aws_cfg = AppConfig.from_env()
    assert aws_cfg.storage_backend == "aws_s3"
    assert aws_cfg.minio_endpoint is None
