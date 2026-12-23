# TawzeefAI v1.0 — Handoff & Checkpoint Log

> **Last updated:** 2026-12-23 (Batch 1B complete, ready for Batch 1D: Pilot Job Question Banks)
> **Branch:** `main`
> **Prior checkpoint commits:** `eb15ecd` (`app/db/models/`), `1e199a8` (Batch 1A), `b5e8ad8` (Step 1), `ef2a379` (base)

## 1. Completed Work

### Step 1 — Sanity Check & Checkpoint (`b5e8ad8`)
- `python3 -m compileall -q app`: **PASS**
- `ruff check --select E9,F63,F7,F82` on the 6 files patched in `ef2a379`: **PASS**.

### Batch 1A — Core Entry + First 3 Missing Routers (`1e199a8`)
- `app/main.py`, `app/api/v1/interviews.py`, `app/api/v1/ws_live.py`, `app/api/v1/rag.py`.

### Batch 1C (Executed Early) — SQLAlchemy 2.0 ORM Models (`eb15ecd`)
- `app/db/models/{__init__,identity,jobs,applications,interviews,knowledge,ops}.py` (all 33 tables, `pgvector` `Vector(384)`, `TSVECTOR` GIN, append-only listeners).
- Fixed `JobSkill.label` -> `JobSkill.label_en` in `app/api/v1/ws_live.py`.
- Anchored `models/` -> `/models/` in `.gitignore`.

### Batch 1B — Remaining Routers, CLI, Docker & Deploy Config (DONE)
Created / updated 11 files:
- `app/api/v1/hr.py`: Assigned-jobs-only HR workspace (`HRJobAssignment` IDOR 404 + `access_denied` audit; `admin` excluded): KPI dashboard & funnel, cursor-paginated ranking reading stored `CVScore` rows only (never rescores on GET; CV score strictly separated from Interview score), masked application review with clickable verbatim `InterviewEvidence` spans, candidate inquiry replies, human `InterviewReportOverride` ledger, purpose-logged audited PII reveal (`IdentityLink` + `EncryptedVault`), revision-locked human decisions (`clarify`/`hold`/`accept`/`reject`, mandatory reason, `409` on stale revision, atomic `StatusHistory` + `AuditLog` + `OutboxMessage`), HR notifications.
- `app/api/v1/admin.py`: Operations-only admin router (ZERO hiring decisions or raw PII): user/role & `HRJobAssignment` management (blocks self-HR grant/assignment), TOTP 2FA setup & recovery-code regeneration (`app/security/totp.py`), worker queue & RAM/outbox diagnostics (`JobQueueItem`, `current_ram_gb()`), non-blocking `rag_index` rebuild enqueue, read-only `evaluation/results/*.json` viewer preserving date/model/`synthetic` disclaimers, retention/`DeletionLedger` overview.
- `app/api/v1/auditor.py`: Strictly read-only auditor router (GET only): pseudonymized `AuditLog` listing (no `actor_id` UUID), `verify_audit_chain`, NDJSON/JSON export, `AuditCheckpoint`, `DeletionLedger`, `StatusHistory`, and k-anonymous (`>=5`) fairness aggregates + zero-auto-reject violation counter.
- `app/main.py`: Mounted `hr`, `admin`, and `auditor` routers under their `/v1/...` prefixes (removed Batch 1B placeholder).
- `manage.py`: Unified CLI supporting `api`, `worker`, `init`, `migrate-check`, `seed` (3 pilot jobs + dev demo accounts strictly gated to `APP_ENV=dev`), `audit-checkpoint`, `audit-verify`, `retention` (dry-run/`--apply`), `test`, `eval-all`, `llm-check`, and `smoke`.
- `Dockerfile`: Python 3.12-slim production non-root (`tawzeef`) container with healthcheck.
- `docker-compose.yml`: `db` (`pgvector/pgvector:pg16`), `api`, `worker`, optional `caddy` TLS profile (NO SQLite, NO Redis, NO Supabase).
- `deploy/Caddyfile`: Automatic TLS, WSS `/v1/interviews/*/live` upgrade, 8 MB upload cap, strict security headers, blocks `/docs`/`/redoc`/`/openapi.json`.
- `deploy/tawzeefai-api.service` & `deploy/tawzeefai-worker.service`: Hardened systemd units (`MemoryHigh=11G` / `MemoryMax=12G` on worker).
- `deploy/BACKUP_AND_HARDENING.md`: Env hardening checklist, DB role separation, `pg_dump` + `restic` encrypted backups (30-day retention), and post-restore `deletion_ledger` replay procedure.

Static Verification after Batch 1B:
- `python3 -m compileall -q app manage.py`: **PASS**
- `ruff check --select E9,F,B033 app/main.py app/api/v1/hr.py app/api/v1/admin.py app/api/v1/auditor.py manage.py`: **PASS**
- `python3 manage.py --help`: **PASS**
- AST verification across `hr.py`, `admin.py`, `auditor.py`, `main.py`, `manage.py`: `checked_imports=33`, **`missing_count=0`**

## 2. Known Caveats / Minor Mismatches to Fix in Testing Batch (2B)
1. **Runtime Python dependencies not installed in container**: `/opt/pyenv/shims/python3` does not currently have `sqlalchemy`, `fastapi`, `pgvector`, `alembic`, etc. installed. Static checks (`compileall`, `ruff`, AST) are green; full runtime/DB tests require venv or Docker.
2. **`ck_outbox_status` vs `notifications/service.py`**: `app/db/models/ops.py` defines `CheckConstraint("status IN ('pending', 'sent', 'failed', 'dead_letter')")`, while `app/notifications/service.py:112` sets `row.status = "failed_retryable"` on retry. Align before running live PostgreSQL outbox retry tests.

## 3. Existing Static/Data Assets (Untouched — Do NOT Re-copy or Scan)
- `data/cvs/`, `data/bias/`, `data/catalogue_jobs/`, `data/knowledge/` (already copied)
- `data/pilot_jobs/{backend_developer,data_analyst,marketing_specialist}/`
- `data/config/`, `data/handbook/`, `data/hire_patterns/`
- `docs/AUDIT_AND_MIGRATION_PLAN.md`, `evaluation/`

## 4. Remaining Micro-Batch Roadmap

- [x] **Step 1:** Sanity check + initial `docs/HANDOFF.md` (`b5e8ad8`)
- [x] **Batch 1A:** `app/main.py`, `interviews.py`, `ws_live.py`, `rag.py` (`1e199a8`)
- [x] **Batch 1C (completed early):** `app/db/models/` (33 tables + `.gitignore` `/models/` fix + `ws_live.py` `label_en` fix) (`eb15ecd`)
- [x] **Batch 1B:** `hr.py`, `admin.py`, `auditor.py`, wired `app/main.py`, `manage.py`, `Dockerfile`, `docker-compose.yml`, `deploy/`
- [ ] **Batch 1D (NEXT):** Complete bilingual AR/EN pilot job banks in `data/pilot_jobs/` (`backend_developer`, `data_analyst`, `marketing_specialist`) — question banks, secret 4-anchor rubrics, ASR glossaries, public FAQs, sample dialogues.
- [ ] **Batch 2B:** Core backend unit/integration tests (`tests/`) + fix `ck_outbox_status` mismatch + CI workflow (`.github/workflows/`).
- [ ] **Batch 3A:** Frontend UI (`ui/`) — candidate flow & live interview room (WebSocket PCM16).
- [ ] **Batch 3B:** Frontend UI (`ui/`) — HR/Admin/Auditor dashboards, final docs & E2E verification.

## 5. Next Handoff Prompt (Batch 1D: Pilot Job Question Banks)

```text
Continue building TawzeefAI v1.0 in Abdelrahman-Elhabian/TawzeefAI.

STRICT TOKEN-SAVING RULES:
- Read docs/HANDOFF.md first. Do NOT rewrite backend routers, app/db/models/, or manage.py.
- Do NOT list or read data/cvs/, data/bias/, data/catalogue_jobs/, or data/knowledge/.
- Inspect ONLY data/pilot_jobs/, app/domain/question_bank.py, app/rag/corpus.py, and manage.py's _cmd_seed to match exact JSON schemas and keys.

CHECKPOINT PROTOCOL:
- Update docs/HANDOFF.md after completing Batch 1D with exact files, commit hash, validation output, and remaining roadmap.
- Commit and push to origin/main when done, and print the NEXT HANDOFF PROMPT for Batch 2B (tests/ + CI + ck_outbox_status fix).

BATCH 1D ONLY:
Inspect the existing files in data/pilot_jobs/{backend_developer,data_analyst,marketing_specialist}/ and complete/validate all 3 pilot jobs so `manage.py seed`, `validate_job_bank_coverage`, and `index_all_knowledge` pass with full coverage:
1. spec.json (matching keys read by jobs.py, corpus.py, and manage.py seed; bilingual title/title_ar, weighted interview_skills summing to 1.0, must_have, responsibilities, description_text, min_skill_coverage).
2. Bilingual AR/EN question banks with primary + targeted follow-up questions per skill, each primary having 4 concrete secret rubric anchors (key, description, keywords for deterministic span extraction), clean approved/draft lifecycle metadata.
3. ASR glossaries (technical AR/EN domain terms & acronyms per pilot role for Whisper prompt biasing).
4. public_faq.json (bilingual question_en/question_ar/answer_en/answer_ar for candidate_public RAG — ZERO secret rubric anchors or internal HR policy leaks!).
5. Sample bilingual interview dialogues (realistic Egyptian/MSA AR + EN code-switched candidate turns exercising all 4 anchors vs partial/weak turns for testing).
6. Run a pure-Python validation script checking JSON validity, weight sums == 1.0, 4 unique anchors per primary, follow-up anchor references, zero rubric leakage into public_faq.json, and `validate_job_bank_coverage` logic.

Update docs/HANDOFF.md, commit, and push. STOP after Batch 1D.
```
