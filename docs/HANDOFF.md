# TawzeefAI v1.0 — Handoff & Checkpoint Log

> **Last updated:** 2026-12-23 (`app/db/models/` complete, ready for Batch 1B: `hr.py`, `admin.py`, `auditor.py`, `manage.py`)
> **Branch:** `main`
> **Prior checkpoint commits:** `1e199a8` (Batch 1A), `b5e8ad8` (Step 1), `ef2a379` (base)

## 1. Completed Work

### Step 1 — Sanity Check & Checkpoint (`b5e8ad8`)
- `python3 -m compileall -q app`: **PASS**
- `ruff check --select E9,F63,F7,F82` on the 6 files patched in `ef2a379`: **PASS**.

### Batch 1A — Core Entry + First 3 Missing Routers (`1e199a8`)
- `app/main.py`: FastAPI `create_app()` factory + module `app`, strict CSP & security headers, CORS lock, dev-only `/docs`/`/redoc`/`/openapi.json`, sanitized JSON error handlers with `X-Request-ID`, `/health` & `/ready` (root + `/v1`), v1 router wiring, safe `ui/` static mount.
- `app/api/v1/interviews.py`: IDOR-safe `/v1/interviews` lifecycle router reusing `app/interview/service.py`, `tickets.py`, `status_machine.py`, `idempotency.py`.
- `app/api/v1/ws_live.py`: `WSS /v1/interviews/{interview_id}/live` enforcing `ws_voice_frames.schema.json` (first-message single-use ticket, `Origin` check, 16 KB cap, 15 chunks/sec, in-memory PCM16 + `EnergyVAD` + unconditional `wipe_pcm_buffer()`).
- `app/api/v1/rag.py`: Strictly server-side audience-scoped `/v1/rag` router (`extra="forbid"`, 3 pre-LLM refusal gates via `app/rag/answer.py`).

### Batch 1C (Executed Early) — SQLAlchemy 2.0 ORM Models (`app/db/models/`) (DONE)
Created 7 modules defining all **33 tables** aligned with `app/db/session.py`, `0001_initial_v1.py`, and `roles_init.sql` (zero FastAPI imports):
- `app/db/models/__init__.py`: exports `Base`, `EMBED_DIM`, and all 33 ORM classes (registers full `Base.metadata` for Alembic).
- `app/db/models/identity.py`: `User`, `SessionRecord`, `TotpRecoveryCode`, `HRJobAssignment`, `ConsentRecord`, `IdentityLink`.
- `app/db/models/jobs.py`: `Job`, `JobSkill`, `QuestionBankItem`.
- `app/db/models/applications.py`: `Application`, `CandidateProfile`, `CVScore`, `AgentRun`, `StatusHistory`.
- `app/db/models/interviews.py`: `InterviewSlot`, `Interview`, `WSTicket`, `InterviewTurn`, `CandidateInquiry`, `InterviewEvidence`, `InterviewReport`, `InterviewReportOverride`, `TTSCacheEntry`.
- `app/db/models/knowledge.py`: `KnowledgeDocument`, `KnowledgeChunk` (`pgvector` `Vector(384)` + trigger-maintained PostgreSQL `TSVECTOR` with GIN index).
- `app/db/models/ops.py`: `AuditLog`, `AuditCheckpoint`, `DeletionLedger` (with SQLAlchemy `before_update`/`before_delete` listeners raising `AuditImmutableError`), `IdempotencyKey`, `RateLimitBucket`, `Notification`, `OutboxMessage`, `JobQueueItem` (`FOR UPDATE SKIP LOCKED` lease/heartbeat/`generation_token`).
- **Bug fix:** Fixed `JobSkill.label` -> `JobSkill.label_en` in `app/api/v1/ws_live.py`.
- **Root-cause `.gitignore` fix:** Anchored `models/` -> `/models/` in `.gitignore` (unanchored `models/` had silently ignored `app/db/models/` in prior commits!).

Static Verification after `app/db/models/`:
- `python3 -m compileall -q app`: **PASS**
- `ruff check --select E9,F,B033 app/db/models app/api/v1/ws_live.py`: **PASS**
- AST import check across `app/`: `checked_imports=119`, **`missing_count=0`**, `fastapi_leaks=[]`
- AST class-attribute & constructor-kwarg check across `app/`: **`attr_and_kw_missing_count=0`**
- `0001_initial_v1.py` & `roles_init.sql` table alignment check: `defined_tables_count=33`, `missing_migration_tables=[]`, `missing_roles_sql_tables=[]`
- `0001_initial_v1.py` required **zero edits**.

## 2. Known Caveats / Blockers
1. **Runtime Python dependencies not installed in container**: `/opt/pyenv/shims/python3` does not currently have `sqlalchemy`, `fastapi`, `pgvector`, `alembic`, etc. installed (`ModuleNotFoundError: No module named 'sqlalchemy'`). Use static checks (`compileall`, `ruff`, AST) until deps are installed (e.g. inside Docker or venv against PostgreSQL 16 + pgvector).
2. **Batch 1B router registration**: `app/main.py` has a placeholder comment `# Batch 1B routers (hr, admin, auditor) will be registered here.`

## 3. Existing Static/Data Assets (Untouched — Do NOT Re-copy or Scan)
- `data/cvs/`, `data/bias/`, `data/catalogue_jobs/`, `data/knowledge/` (already copied)
- `data/config/`, `data/handbook/`, `data/hire_patterns/`, `data/pilot_jobs/`
- `docs/AUDIT_AND_MIGRATION_PLAN.md`
- `evaluation/`

## 4. Remaining Micro-Batch Roadmap

- [x] **Step 1:** Sanity check + initial `docs/HANDOFF.md` (`b5e8ad8`)
- [x] **Batch 1A:** Core entry + first 3 routers (`app/main.py`, `interviews.py`, `ws_live.py`, `rag.py`) (`1e199a8`)
- [x] **Batch 1C (completed early):** `app/db/models/` (all 33 tables, pgvector(384), append-only listeners, `ws_live.py` `label_en` fix)
- [ ] **Batch 1B (NEXT):** Remaining routers + CLI
  - `app/api/v1/hr.py`
  - `app/api/v1/admin.py`
  - `app/api/v1/auditor.py`
  - Wire `hr`, `admin`, `auditor` into `app/main.py`
  - `manage.py`
- [ ] **Batch 1D:** Container & deploy scaffolding
  - `Dockerfile`
  - `docker-compose.yml` (PostgreSQL 16 + pgvector + app + worker, NO SQLite)
  - `deploy/` (reverse proxy/TLS/WSS & env hardening notes/config)
- [ ] **Batch 2A:** Pilot job question banks & seed data verification (`data/pilot_jobs/`)
- [ ] **Batch 2B:** Core backend unit/integration tests (`tests/`) + CI workflow (`.github/workflows/`)
- [ ] **Batch 3A:** Frontend UI (`ui/`) — candidate flow & interview room (WebSocket PCM16)
- [ ] **Batch 3B:** Frontend UI (`ui/`) — HR/Admin/Auditor dashboards, final docs & E2E verification

## 5. Next Handoff Prompt (Batch 1B: `hr.py`, `admin.py`, `auditor.py`, `manage.py`)

```text
Continue building TawzeefAI v1.0 in Abdelrahman-Elhabian/TawzeefAI.

STRICT TOKEN-SAVING RULES:
- Read docs/HANDOFF.md first. Do NOT start over and do NOT rewrite working files.
- Do NOT list or read data/cvs/, data/bias/, data/catalogue_jobs/, or data/knowledge/.
- Inspect ONLY the files needed for Batch 1B (app/db/models/* now exists with all 33 verified tables!).

CHECKPOINT PROTOCOL:
- Update docs/HANDOFF.md after completing Batch 1B with exact files, commit hash, checks, and remaining roadmap.
- Commit and push when done, and print the NEXT HANDOFF PROMPT for Batch 1D (Dockerfile, docker-compose.yml, deploy/).

BATCH 1B ONLY:
1. app/api/v1/hr.py — HR workspace (assigned jobs ONLY via HRJobAssignment, masked CandidateProfile views, CVScore/InterviewReport review, human InterviewReportOverride entries, status transitions with mandatory rejection reason via app/domain/status_machine.py, candidate inquiry replies). Never auto-reject; admin is excluded from HR hiring decisions.
2. app/api/v1/admin.py — admin operations (user/role & HRJobAssignment management, DeletionLedger & retention overview, system config/health/queue diagnostics, NO hiring decisions or raw PII exposure).
3. app/api/v1/auditor.py — strictly read-only auditor endpoints (AuditLog/AuditCheckpoint listing & hash-chain verification via app/security/audit.py, DeletionLedger, StatusHistory, anonymized fairness/bias aggregates).
4. Wire hr, admin, and auditor routers in app/main.py (replacing the Batch 1B comment).
5. manage.py — CLI entry point (migrate/roles check, seed users/jobs/knowledge, worker runner hook, audit checkpoint/verify, retention dry-run/apply).

Verify with `python3 -m compileall -q app manage.py` and `ruff check --select E9,F,B033 app/main.py app/api/v1/hr.py app/api/v1/admin.py app/api/v1/auditor.py manage.py`.
Also run an inline AST check verifying all ORM model imports and class attributes in the new files exist in app/db/models/.
Update docs/HANDOFF.md, commit, and push. STOP after Batch 1B.
```
