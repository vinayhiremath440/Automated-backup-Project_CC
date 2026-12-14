# Production Disaster Recovery Runbook

- Primary Storage: MinIO S3-compatible bucket (`cloud-backups`)
- Metadata Catalog: SQLite (`backups.db`)
- Encryption: Fernet AES-128-CBC + HMAC-SHA256
- Integrity: SHA-256 per-file manifest and archive verification
