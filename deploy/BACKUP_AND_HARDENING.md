# TawzeefAI v1.0 — Backup, Restore & Environment Hardening Runbook

## 1. Mandatory Production Environment Guards
`app/config.py` refuses to boot with `APP_ENV=production` unless ALL of the following hold:
- `DATABASE_URL` points to PostgreSQL 16 + `pgvector` (SQLite is strictly rejected).
- `SESSION_PEPPER` is a unique random secret (min 32 chars).
- `VAULT_MASTER_KEY` is a unique base64-encoded 32-byte AES-256 key (`python3 -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"`).
- `SEED_PASSWORD` is changed from the dev default (and `manage.py seed` skips demo accounts outside `APP_ENV=dev`).
- `COOKIE_SECURE=true` (enables `__Host-session` cookie).
- `REQUIRE_MFA_FOR_STAFF=true`.
- `AI_MODE` is not `mock`.
- `ENABLE_DOCS=false` (Swagger/ReDoc disabled; Caddy also returns 404).
- `ALLOWED_ORIGINS` lists exact HTTPS origin(s) only (no `*`).
- `TRUST_PROXY_HEADERS=true` **only** when behind Caddy/nginx on loopback.

Store `/etc/tawzeefai/tawzeefai.env` with mode `0600` owned by `root:tawzeef`.

## 2. Database Role Separation
After running `alembic upgrade head`, apply `app/db/roles_init.sql` as PostgreSQL superuser and create login roles inheriting from:
- `migrator_role`: Alembic schema migrations only.
- `app_role`: FastAPI web process (`audit_log` & `deletion_ledger` append-only).
- `worker_role`: background queue worker (revoked from `identity_links`, `sessions`, `totp_recovery_codes`, and `interview_report_overrides` writes).
- `auditor_role`: read-only access to `audit_log` and `audit_checkpoints`.

## 3. Encrypted Backups (`pg_dump` + `restic`, 30-day retention)
Never store unencrypted database dumps or raw vault files.

```bash
#!/usr/bin/env bash
set -euo pipefail

BACKUP_TAG="$(date -u +%Y%m%dT%H%M%SZ)"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

# 1. Logical PostgreSQL dump (custom format)
pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL" -f "$WORK_DIR/tawzeefai_${BACKUP_TAG}.dump"

# 2. Encrypted snapshot of DB dump + already-AES-256-GCM vault_data/ via restic
export RESTIC_REPOSITORY="s3:https://your-backup-endpoint/tawzeefai-backups"
restic backup "$WORK_DIR/tawzeefai_${BACKUP_TAG}.dump" /opt/tawzeefai/vault_data

# 3. Retain 30 days (matches BACKUP_RETENTION_DAYS=30)
restic forget --keep-within 30d --prune
```

### Post-Restore Erasure Replay (CRITICAL)
After restoring any backup, **always replay `deletion_ledger` hashes** before reopening traffic so erased candidates never reappear from old snapshots, then run:
```bash
python manage.py audit-verify
python manage.py migrate-check
```

## 4. Scheduled Maintenance (cron / systemd timers)
- Daily: `python manage.py audit-checkpoint`
- Daily: `python manage.py retention --apply` (after reviewing `python manage.py retention` dry-run during rollout)
- Monthly: test-restore a `restic` snapshot to an isolated staging DB and verify `audit-verify` + `deletion_ledger`.
