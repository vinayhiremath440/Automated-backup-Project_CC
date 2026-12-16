"""Streamlit dashboard for Automated Cloud Backup & Recovery (MinIO + SQLite)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from src.backup_engine import BackupRecoveryEngine
from src.config import AppConfig
from src.crypto_utils import ENCRYPTION_ALGORITHM
from src.sample_data import (
    seed_sample_workload,
    simulate_accidental_deletion,
    simulate_file_corruption,
)
from src.scheduler_service import BackupSchedulerService

st.set_page_config(
    page_title="Cloud Backup & Recovery",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _format_bytes(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


def _format_ts(iso_str: str | None) -> str:
    if not iso_str:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return iso_str


@st.cache_resource
def get_services() -> tuple[AppConfig, BackupRecoveryEngine, BackupSchedulerService]:
    """Initialize config, backup engine, and singleton background scheduler."""
    config = AppConfig.from_env()
    config.ensure_directories()
    seed_sample_workload(config.source_dir, overwrite=False)
    engine = BackupRecoveryEngine(config)
    scheduler = BackupSchedulerService(engine)
    return config, engine, scheduler


config, engine, scheduler = get_services()
storage_label = getattr(engine.storage, "backend_label", "Cloud Object Storage")
storage_ok, storage_msg = engine.storage.health_check()
sched_status = scheduler.get_status()
stats = engine.db.get_dashboard_stats()

# ---------------------------------------------------------------------------
# Sidebar: Infrastructure Status & Automated Scheduler Configuration
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title("🛡️ Cloud Backup Control")
    if config.render_external_url:
        st.caption(f"☁️ Hosted on Render ({storage_label})")
        st.info(f"Public URL:\n`{config.render_external_url}`")
    else:
        st.caption(f"🐳 Docker Architecture (Streamlit + {storage_label})")

    if storage_ok:
        st.success(f"{storage_label}: Connected\n\nBucket: `{config.minio_bucket}`")
    else:
        st.error(f"{storage_label}: {storage_msg}")

    with st.expander("Security & Metadata Details", expanded=False):
        console_line = (
            f"\n- **MinIO Console:** `{config.minio_console_url}`"
            if config.minio_console_url
            else ""
        )
        st.markdown(
            f"- **Storage Backend:** `{storage_label}`\n"
            f"- **Encryption:** `{ENCRYPTION_ALGORITHM}`\n"
            f"- **Key Fingerprint:** `{engine.key_fp}`\n"
            f"- **Metadata DB:** `{config.sqlite_db_path}`\n"
            f"- **Source Path:** `{config.source_dir}`{console_line}"
        )

    st.divider()
    st.subheader("⏱️ Automated Scheduler")

    with st.form("scheduler_form"):
        sched_enabled = st.toggle(
            "Enable Automated Backups",
            value=sched_status["enabled"],
        )
        interval_minutes = st.number_input(
            "Backup Interval / RPO (minutes)",
            min_value=1,
            max_value=1440,
            value=int(sched_status["interval_minutes"]),
            step=1,
        )
        retention_count = st.number_input(
            "Retention Policy (max versions, 0 = keep all)",
            min_value=0,
            max_value=100,
            value=int(sched_status["retention_count"]),
            step=1,
        )
        skip_unchanged = st.checkbox(
            "Skip scheduled snapshot if files unchanged",
            value=sched_status["skip_if_unchanged"],
        )
        save_sched = st.form_submit_button("Save Schedule", width="stretch")

    if save_sched:
        scheduler.update_schedule(
            enabled=sched_enabled,
            interval_minutes=int(interval_minutes),
            retention_count=int(retention_count),
            skip_if_unchanged=skip_unchanged,
        )
        st.success("Scheduler configuration updated.")
        st.rerun()

    st.caption(
        f"**Scheduler Active:** {'Yes' if sched_status['enabled'] else 'Paused'}\n\n"
        f"**Next Run:** {_format_ts(sched_status['next_run_at'])}\n\n"
        f"**Last Auto Run:** {_format_ts(sched_status['last_run_at'])}"
    )

# ---------------------------------------------------------------------------
# Header & Top KPIs
# ---------------------------------------------------------------------------
st.title("Automated Cloud Backup & Recovery")
st.markdown(
    f"Encrypted, checksum-verified backups stored in **{storage_label}** with version "
    "cataloging in **SQLite** and one-click disaster recovery."
)

latest = stats["latest_backup"]
compression_pct = 0.0
if stats["total_raw_bytes"] > 0:
    compression_pct = (
        1.0 - (stats["total_encrypted_bytes"] / stats["total_raw_bytes"])
    ) * 100.0

col1, col2, col3, col4 = st.columns(4)
col1.metric(
    "Completed Snapshots",
    stats["completed_count"],
    delta=f"{stats['failed_count']} failed" if stats["failed_count"] else "0 failed",
)
col2.metric(
    "Encrypted S3 Usage",
    _format_bytes(stats["total_encrypted_bytes"]),
    delta=f"Raw: {_format_bytes(stats['total_raw_bytes'])} ({compression_pct:.0f}% saved)",
)
col3.metric(
    "Target RPO (Interval)",
    f"{sched_status['interval_minutes']} min" if sched_status["enabled"] else "Manual",
    delta="Auto-scheduler ON" if sched_status["enabled"] else "Scheduler paused",
)
col4.metric(
    "Measured Avg RTO",
    f"{stats['avg_rto_ms']:.0f} ms" if stats["total_restores"] else "Not yet tested",
    delta=f"{stats['successful_restores']}/{stats['total_restores']} restores OK",
)

tab_snapshots, tab_workspace, tab_storage, tab_arch = st.tabs(
    [
        "📦 Snapshots & One-Click Recovery",
        "🗂️ Source Workspace & Disaster Demo",
        f"☁️ {storage_label} & Audit Logs",
        "🏗️ Architecture & RPO/RTO",
    ]
)

# ---------------------------------------------------------------------------
# Tab 1: Snapshots & One-Click Recovery
# ---------------------------------------------------------------------------
with tab_snapshots:
    st.subheader("Create Backup Snapshot")
    act_col1, act_col2, act_col3 = st.columns([3, 1, 1])
    with act_col1:
        backup_note = st.text_input(
            "Snapshot Note (optional)",
            placeholder="e.g., Pre-deployment checkpoint",
            label_visibility="collapsed",
        )
    with act_col2:
        run_full_btn = st.button(
            "🚀 Run Backup Now",
            type="primary",
            width="stretch",
        )
    with act_col3:
        run_smart_btn = st.button(
            "⚡ Smart Backup",
            help="Skips creating a new version if file SHA-256 hashes are unchanged.",
            width="stretch",
        )

    if run_full_btn or run_smart_btn:
        if not storage_ok:
            st.error(f"Cannot run backup: {storage_label} is unreachable.")
        else:
            with st.spinner(
                f"Archiving, computing SHA-256, encrypting, and uploading to {storage_label}..."
            ):
                res = engine.create_backup(
                    trigger_type="manual",
                    skip_if_unchanged=bool(run_smart_btn),
                    retention_count=int(sched_status["retention_count"]),
                    notes=backup_note.strip() or "Manual dashboard snapshot",
                )
            if res["status"] == "completed":
                st.success(res["message"])
                if res.get("pruned_ids"):
                    st.info(
                        f"Retention policy pruned {len(res['pruned_ids'])} older version(s): "
                        + ", ".join(res["pruned_ids"])
                    )
                st.rerun()
            elif res["status"] == "skipped":
                st.info(res["message"])
            else:
                st.error(res["message"])

    st.divider()
    st.subheader("Version History (SQLite Metadata Catalog)")

    backups = engine.db.list_backups(limit=100)
    if not backups:
        st.info("No backup snapshots yet. Click **Run Backup Now** to create version 1.")
    else:
        table_rows = [
            {
                "Version": f"v{b['version_number']}",
                "Backup ID": b["backup_id"],
                "Created At": _format_ts(b["created_at"]),
                "Trigger": b["trigger_type"],
                "Status": b["status"],
                "Files": b["file_count"],
                "Raw Size": _format_bytes(b["raw_size_bytes"]),
                "Encrypted Size": _format_bytes(b["encrypted_size_bytes"]),
                "Archive SHA-256": (b["archive_sha256"][:12] + "...") if b["archive_sha256"] else "—",
                "Duration": f"{b['duration_ms']} ms",
                "Notes": b["notes"],
            }
            for b in backups
        ]
        st.dataframe(pd.DataFrame(table_rows), width="stretch", hide_index=True)

        completed_backups = [b for b in backups if b["status"] == "completed"]
        if completed_backups:
            st.divider()
            st.subheader("🔍 Inspect, Verify & One-Click Recover")

            options = {
                f"v{b['version_number']} — {b['backup_id']} ({_format_ts(b['created_at'])}, {b['file_count']} files)": b["backup_id"]
                for b in completed_backups
            }
            selected_label = st.selectbox("Select Snapshot Version", list(options.keys()))
            selected_id = options[selected_label]
            selected_record = engine.db.get_backup(selected_id)
            selected_files = engine.db.get_backup_files(selected_id)

            if selected_record:
                meta_c1, meta_c2 = st.columns(2)
                with meta_c1:
                    st.markdown(
                        f"- **S3 Object Key:** `{selected_record['object_key']}`\n"
                        f"- **Encryption:** `{selected_record['encryption_algo']}`\n"
                        f"- **Key Fingerprint:** `{selected_record['key_fingerprint']}`"
                    )
                with meta_c2:
                    st.markdown(
                        f"- **Archive SHA-256:** `{selected_record['archive_sha256']}`\n"
                        f"- **Encrypted SHA-256:** `{selected_record['encrypted_sha256']}`"
                    )

                with st.expander(f"📄 File Checksum Manifest ({len(selected_files)} files)"):
                    st.dataframe(
                        pd.DataFrame(selected_files),
                        width="stretch",
                        hide_index=True,
                    )

                btn_c1, btn_c2, btn_c3, btn_c4 = st.columns(4)
                verify_clicked = btn_c1.button(
                    "✅ Verify Integrity",
                    width="stretch",
                )
                restore_inplace_clicked = btn_c2.button(
                    "♻️ One-Click Restore (In-Place)",
                    type="primary",
                    width="stretch",
                )
                restore_isolated_clicked = btn_c3.button(
                    "📂 Restore to Isolated Folder",
                    width="stretch",
                )
                delete_clicked = btn_c4.button(
                    "🗑️ Delete Snapshot",
                    width="stretch",
                )

                if verify_clicked:
                    with st.spinner(
                        f"Downloading from {storage_label} and verifying HMAC + SHA-256..."
                    ):
                        report = engine.verify_backup_integrity(selected_id)
                    if report["verified"]:
                        st.success(f"Integrity Verified: {report['details']}")
                    else:
                        st.error(f"Verification Failed: {report['details']}")
                    st.json(report)

                if restore_inplace_clicked:
                    with st.spinner("Restoring snapshot directly to source workspace..."):
                        try:
                            rst = engine.restore_backup(selected_id, restore_mode="in_place")
                            st.success(rst["message"])
                            st.rerun()
                        except Exception as exc:
                            st.error(f"In-place recovery failed: {exc}")

                if restore_isolated_clicked:
                    with st.spinner("Restoring snapshot to isolated recovery folder..."):
                        try:
                            rst = engine.restore_backup(selected_id, restore_mode="isolated")
                            st.success(
                                f"{rst['message']} Location: `{rst['target_dir']}`"
                            )
                        except Exception as exc:
                            st.error(f"Isolated recovery failed: {exc}")

                if delete_clicked:
                    engine.delete_backup(selected_id)
                    st.warning(f"Deleted snapshot {selected_id} from {storage_label} and SQLite.")
                    st.rerun()

# ---------------------------------------------------------------------------
# Tab 2: Source Workspace & Disaster Simulation
# ---------------------------------------------------------------------------
with tab_workspace:
    st.subheader(f"Monitored Source Workspace (`{config.source_dir}`)")
    st.caption(
        "Add, upload, corrupt, or delete files here to test automated change detection "
        "and one-click recovery from MinIO."
    )

    up_col, note_col = st.columns(2)
    with up_col:
        if "uploader_nonce" not in st.session_state:
            st.session_state.uploader_nonce = 0
        uploaded_files = st.file_uploader(
            "Upload File(s) to Source Workspace",
            accept_multiple_files=True,
            key=f"workspace_uploader_{st.session_state.uploader_nonce}",
        )
        if uploaded_files:
            for uf in uploaded_files:
                dest = config.source_dir / Path(uf.name).name
                dest.write_bytes(uf.getvalue())
            st.session_state.uploader_nonce += 1
            st.success(f"Uploaded {len(uploaded_files)} file(s) to source workspace.")
            st.rerun()

    with note_col:
        with st.form("create_file_form"):
            new_filename = st.text_input("Create / Update File", value="notes/live_update.txt")
            new_content = st.text_area(
                "Content",
                value=f"Critical cloud record updated at {datetime.now(timezone.utc).isoformat()}",
                height=80,
            )
            create_file_btn = st.form_submit_button("Write File to Workspace")
        if create_file_btn and new_filename.strip():
            safe_rel = Path(new_filename.strip().lstrip("/\\"))
            target_path = (config.source_dir / safe_rel).resolve()
            if config.source_dir.resolve() in target_path.parents:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(new_content, encoding="utf-8")
                st.success(f"Saved `{safe_rel.as_posix()}`.")
                st.rerun()
            else:
                st.error("Invalid file path.")

    st.divider()
    st.subheader("💥 Disaster Simulation Controls (For Project Demo)")
    d_col1, d_col2, d_col3 = st.columns(3)
    if d_col1.button("🌱 Reset / Seed Sample Workload", width="stretch"):
        seeded = seed_sample_workload(config.source_dir, overwrite=True)
        st.success(f"Seeded {len(seeded)} sample files.")
        st.rerun()

    if d_col2.button("🧪 Simulate File Corruption", width="stretch"):
        corrupted = simulate_file_corruption(config.source_dir)
        if corrupted:
            st.warning(
                f"Corrupted `{corrupted}`! Its SHA-256 hash has changed. "
                "Use Tab 1 -> One-Click Restore (In-Place) to recover."
            )
            st.rerun()
        else:
            st.info("Workspace is empty; nothing to corrupt.")

    if d_col3.button("🔥 Simulate Accidental Deletion", width="stretch"):
        removed_count = simulate_accidental_deletion(config.source_dir)
        st.error(
            f"Deleted {removed_count} file(s) from `{config.source_dir}`! "
            "Go to Tab 1 and click One-Click Restore (In-Place) to recover all data."
        )
        st.rerun()

    st.divider()
    current_files = engine.scan_source_files()
    st.subheader(f"Current Workspace Files ({len(current_files)})")
    if not current_files:
        st.warning("Source workspace is currently empty!")
    else:
        ws_rows = [
            {
                "Relative Path": f["relative_path"],
                "Size": _format_bytes(f["size_bytes"]),
                "SHA-256": f["sha256"],
            }
            for f in current_files
        ]
        st.dataframe(pd.DataFrame(ws_rows), width="stretch", hide_index=True)

# ---------------------------------------------------------------------------
# Tab 3: MinIO S3 Objects & Recovery Audit Logs
# ---------------------------------------------------------------------------
with tab_storage:
    st.subheader(f"{storage_label} Bucket Contents (`{config.minio_bucket}`)")
    if not storage_ok:
        st.error(f"{storage_label} unreachable: {storage_msg}")
    else:
        objects = engine.storage.list_objects()
        if not objects:
            st.info(f"No objects stored in {storage_label} yet.")
        else:
            obj_rows = [
                {
                    "Object Key": o["key"],
                    "Size": _format_bytes(o["size_bytes"]),
                    "ETag": o["etag"],
                    "Last Modified": o["last_modified"],
                }
                for o in objects
            ]
            st.dataframe(pd.DataFrame(obj_rows), width="stretch", hide_index=True)

    st.divider()
    st.subheader("Recovery Audit Logs (SQLite `restore_logs`)")
    restore_logs = engine.db.list_restore_logs(limit=50)
    if not restore_logs:
        st.info("No restore operations recorded yet.")
    else:
        rst_rows = [
            {
                "Restore ID": r["restore_id"],
                "Backup ID": r["backup_id"],
                "Timestamp": _format_ts(r["restored_at"]),
                "Mode": r["restore_mode"],
                "Files": r["file_count"],
                "Checksum Verified": "Yes" if r["checksum_verified"] else "No",
                "RTO (Duration)": f"{r['duration_ms']} ms",
                "Status": r["status"],
                "Details": r["message"],
            }
            for r in restore_logs
        ]
        st.dataframe(pd.DataFrame(rst_rows), width="stretch", hide_index=True)

# ---------------------------------------------------------------------------
# Tab 4: Architecture & Cloud Computing Concepts
# ---------------------------------------------------------------------------
with tab_arch:
    st.subheader("System Architecture")
    st.markdown(
        """
        This project implements an **Automated Cloud Backup and Disaster Recovery** system using two isolated Docker containers:

        1. **`backup-app` (Python + Streamlit + APScheduler + SQLite)**
           - Scans the monitored source volume (`/app/data/source`) and computes per-file **SHA-256** checksums.
           - Packages files into a compressed `.tar.gz` archive and computes the archive **SHA-256**.
           - Encrypts the archive client-side using **Fernet (AES-128-CBC + HMAC-SHA256)** before data ever leaves the container.
           - Persists versioned backup records, file manifests, scheduler policy, and recovery audit logs in **SQLite** (`/app/data/metadata/backups.db`).
           - Runs a background **APScheduler** job to enforce automated **RPO** intervals and **retention pruning**.

        2. **`minio` (S3-Compatible Object Storage)**
           - Stores encrypted backup bundles (`backups/vXXXX_bkp_....tar.gz.enc`) in the `cloud-backups` bucket with S3 object metadata.
           - Persists object data across restarts via the `minio_data` Docker volume.

        ### Recovery & Verification Pipeline
        `MinIO S3 Download` → `Encrypted SHA-256 Check` → `Fernet HMAC-SHA256 Decryption` → `Archive SHA-256 Check` → `Safe Tar Extraction` → `Per-File SHA-256 Manifest Verification`
        """
    )
