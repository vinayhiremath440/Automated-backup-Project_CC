"""Background APScheduler wrapper for automated periodic cloud backups."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from src.backup_engine import BackupRecoveryEngine

JOB_ID = "automated_cloud_backup"


class BackupSchedulerService:
    """Manages the single background backup job synchronized with SQLite config."""

    def __init__(self, engine: BackupRecoveryEngine) -> None:
        self.engine = engine
        self._lock = threading.Lock()
        self._scheduler = BackgroundScheduler(timezone=timezone.utc)
        self._scheduler.start()
        self.last_run_result: dict[str, Any] | None = None
        self.last_run_at: str | None = None
        self.sync_from_db()

    def _run_scheduled_job(self) -> None:
        cfg = self.engine.db.get_scheduler_config()
        result = self.engine.create_backup(
            trigger_type="scheduled",
            skip_if_unchanged=bool(cfg["skip_if_unchanged"]),
            retention_count=int(cfg["retention_count"]),
            notes="Automated scheduled snapshot",
        )
        self.last_run_result = result
        self.last_run_at = datetime.now(timezone.utc).isoformat()

    def sync_from_db(self) -> dict[str, Any]:
        """Apply persisted scheduler configuration to the APScheduler job."""
        with self._lock:
            cfg = self.engine.db.get_scheduler_config()
            if self._scheduler.get_job(JOB_ID) is not None:
                self._scheduler.remove_job(JOB_ID)

            if bool(cfg["enabled"]):
                interval_minutes = max(1, int(cfg["interval_minutes"]))
                self._scheduler.add_job(
                    self._run_scheduled_job,
                    trigger=IntervalTrigger(minutes=interval_minutes),
                    id=JOB_ID,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
            return cfg

    def update_schedule(
        self,
        *,
        enabled: bool,
        interval_minutes: int,
        retention_count: int,
        skip_if_unchanged: bool,
    ) -> dict[str, Any]:
        """Save new scheduler settings in SQLite and reschedule immediately."""
        self.engine.db.update_scheduler_config(
            enabled=enabled,
            interval_minutes=interval_minutes,
            retention_count=retention_count,
            skip_if_unchanged=skip_if_unchanged,
        )
        return self.sync_from_db()

    def get_status(self) -> dict[str, Any]:
        """Return live scheduler state including next scheduled run time."""
        cfg = self.engine.db.get_scheduler_config()
        job = self._scheduler.get_job(JOB_ID)
        next_run = (
            job.next_run_time.isoformat() if job and job.next_run_time else None
        )
        return {
            "running": self._scheduler.running,
            "enabled": bool(cfg["enabled"]),
            "interval_minutes": int(cfg["interval_minutes"]),
            "retention_count": int(cfg["retention_count"]),
            "skip_if_unchanged": bool(cfg["skip_if_unchanged"]),
            "next_run_at": next_run,
            "last_run_at": self.last_run_at,
            "last_run_result": self.last_run_result,
        }

    def shutdown(self) -> None:
        """Stop the background scheduler cleanly."""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
