"""Sample workload seeding and disaster simulation helpers for live demos."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def seed_sample_workload(source_dir: Path, overwrite: bool = False) -> list[str]:
    """Create realistic sample cloud files in source_dir if empty or overwrite=True."""
    source_dir.mkdir(parents=True, exist_ok=True)
    existing = [p for p in source_dir.rglob("*") if p.is_file()]
    if existing and not overwrite:
        return []

    created: list[str] = []

    config_file = source_dir / "configs" / "service_config.json"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        json.dumps(
            {
                "service": "cloud-orders-api",
                "environment": "production",
                "replication_factor": 3,
                "rpo_target_minutes": 5,
                "rto_target_seconds": 30,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    created.append("configs/service_config.json")

    customers_csv = source_dir / "datasets" / "customers.csv"
    customers_csv.parent.mkdir(parents=True, exist_ok=True)
    customers_csv.write_text(
        "\n".join(
            [
                "customer_id,name,tier,region,balance_usd",
                "C1001,Aarav Mehta,Enterprise,ap-south-1,14850.00",
                "C1002,Maya Lin,Pro,us-east-1,3290.50",
                "C1003,Liam Carter,Enterprise,eu-west-1,22400.75",
                "C1004,Sophia Patel,Starter,ap-south-1,410.00",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    created.append("datasets/customers.csv")

    notes_md = source_dir / "docs" / "runbook.md"
    notes_md.parent.mkdir(parents=True, exist_ok=True)
    notes_md.write_text(
        "# Production Disaster Recovery Runbook\n\n"
        "- Primary Storage: MinIO S3-compatible bucket (`cloud-backups`)\n"
        "- Metadata Catalog: SQLite (`backups.db`)\n"
        "- Encryption: Fernet AES-128-CBC + HMAC-SHA256\n"
        "- Integrity: SHA-256 per-file manifest and archive verification\n",
        encoding="utf-8",
    )
    created.append("docs/runbook.md")

    return created


def simulate_accidental_deletion(source_dir: Path) -> int:
    """Delete all files inside source_dir to simulate catastrophic local data loss."""
    if not source_dir.exists():
        return 0
    count = sum(1 for p in source_dir.rglob("*") if p.is_file())
    for item in list(source_dir.iterdir()):
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()
    return count


def simulate_file_corruption(source_dir: Path) -> str | None:
    """Modify or corrupt the first available file in source_dir to simulate tampering."""
    files = sorted(p for p in source_dir.rglob("*") if p.is_file())
    if not files:
        return None
    target = files[0]
    target.write_text(
        f"CORRUPTED_DATA_{datetime.now(timezone.utc).isoformat()}\n",
        encoding="utf-8",
    )
    return target.relative_to(source_dir).as_posix()
