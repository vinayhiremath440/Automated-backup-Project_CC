# Automated Cloud Backup and Recovery

A two-container Cloud Computing project implementing **automated scheduled backups**, **client-side authenticated encryption**, **SHA-256 integrity verification**, **S3-compatible object storage (MinIO)**, **version metadata cataloging (SQLite)**, and **one-click disaster recovery** through a **Python Streamlit** web dashboard.

---

## Architecture (2 Containers)

```text
+--------------------------------------------------+         S3 API (HTTP :9000)         +-----------------------------------+
|  Container 1: backup-app (Python + Streamlit)    | ------------------------------------> |  Container 2: minio (MinIO S3)    |
|                                                  |   Encrypted .tar.gz.enc bundles       |                                   |
|  - Streamlit Dashboard (:8501)                   | <------------------------------------ |  - Bucket: cloud-backups          |
|  - APScheduler (Automated RPO timer)             |   Download + ETag/Head verification     |  - Web Console (:9001)            |
|  - Fernet Encryption (AES-128-CBC + HMAC-SHA256) |                                       |  - Volume: minio_data             |
|  - SHA-256 File & Archive Checksums              |                                       +-----------------------------------+
|  - SQLite Metadata Catalog (/app/data/metadata)  |
+--------------------------------------------------+
        |                             |
        v                             v
  ./data/source                ./data/restored
 (Monitored files)           (Isolated recovery)
```

---

## Key Features

- **Automated Backup Scheduler (`APScheduler`)**: Runs periodic backups at a configurable interval (RPO) with optional change detection ("skip if unchanged") and automatic retention pruning.
- **Client-Side Encryption (`Fernet`)**: Archives are compressed (`.tar.gz`) and encrypted with **AES-128-CBC + HMAC-SHA256** before leaving the application container.
- **End-to-End SHA-256 Checksums**: Tracks SHA-256 hashes for every individual source file, the compressed archive, and the encrypted S3 bundle.
- **SQLite Version Metadata (`backups.db`)**: Stores snapshot versions (`v1`, `v2`, ...), per-file manifests, scheduler policy, and recovery audit logs (`restore_logs`).
- **One-Click Recovery**: Restore any snapshot either **In-Place** (directly back to `./data/source`) or to an **Isolated Folder** (`./data/restored/<backup_id>`), with automatic HMAC + SHA-256 verification and measured **RTO** (Recovery Time Objective).
- **Live Disaster Simulation**: Built-in controls to simulate accidental file deletion or file corruption during project demonstrations.

---

## Quick Start: Deploy Live on Render (Public Cloud URL)

Instead of running only on `localhost`, you can deploy this project directly to **Render** using the included [render.yaml](render.yaml) Blueprint:

1. Push this repository to GitHub (already linked with `render.yaml` and `Dockerfile`).
2. Log in to [https://dashboard.render.com](https://dashboard.render.com) with GitHub.
3. Click **New +** → **Blueprint**, select `vinayhiremath440/Automated-backup-Project_CC`, and click **Apply**.
4. Render builds the Docker image and gives you a live public HTTPS URL (`https://<your-service>.onrender.com`).
   - Out of the box, Render uses **Render Cloud Vault** (`STORAGE_BACKEND=auto`) so backups, Fernet encryption, SHA-256 verification, and disaster recovery work immediately with zero paid add-ons.
   - **Optional AWS S3 Storage:** To store backups in a real **AWS S3** bucket from Render, add these Environment Variables in the Render Dashboard:
     - `STORAGE_BACKEND=aws_s3`
     - `AWS_ACCESS_KEY_ID=<your-key>`
     - `AWS_SECRET_ACCESS_KEY=<your-secret>`
     - `AWS_REGION=us-east-1` (or your bucket region)
     - `S3_BUCKET=<your-s3-bucket-name>`

---

## Quick Start (Local Docker Compose)

1. Navigate to the project folder:
   ```bash
   cd automated-backup-recovery
   ```

2. Build and start both containers:
   ```bash
   docker-compose up --build
   ```

3. Open the web interfaces:
   - **Backup & Recovery Dashboard (Streamlit):** http://localhost:8501
   - **MinIO S3 Web Console:** http://localhost:9001  
     - Username: `minioadmin`  
     - Password: `minioadmin123`

To stop the containers:
```bash
docker-compose down
```

---

## Project Structure

```text
automated-backup-recovery/
├── app.py                     # Streamlit dashboard UI
├── Dockerfile                 # Python 3.11 + Streamlit container image
├── docker-compose.yml         # 2-container orchestration (backup-app + minio)
├── render.yaml                # One-click Render Blueprint deployment config
├── requirements.txt           # Python dependencies
├── src/
│   ├── config.py              # Environment-driven configuration
│   ├── crypto_utils.py        # SHA-256 checksums & Fernet AES/HMAC encryption
│   ├── metadata_db.py         # Thread-safe SQLite metadata & audit repository
│   ├── storage_s3.py          # MinIO S3-compatible boto3 adapter
│   ├── backup_engine.py       # Backup, integrity verification, retention & recovery
│   ├── scheduler_service.py   # Background APScheduler service
│   └── sample_data.py         # Sample workload seeder & disaster simulation
├── tests/
│   └── test_backup_recovery.py
└── data/
    ├── source/                # Monitored files to back up
    ├── metadata/              # SQLite database (backups.db)
    └── restored/              # Isolated recovery targets
```

---

## Running Unit & Integration Tests

Inside the container or a local Python environment:

```bash
pytest -v
```

---

## Suggested Viva / Demo Walkthrough

1. Launch with `docker-compose up --build` and open `http://localhost:8501`.
2. Show the pre-seeded files in **Source Workspace & Disaster Demo** and click **Run Backup Now** to create `v1`.
3. Open **MinIO S3 & Audit Logs** (and `http://localhost:9001`) to show the encrypted `.tar.gz.enc` object stored in MinIO.
4. Click **Simulate Accidental Deletion** in Tab 2 to wipe `./data/source`.
5. Go to Tab 1, click **Verify Integrity**, then click **One-Click Restore (In-Place)** and highlight the measured **RTO** and 100% SHA-256 verification.
