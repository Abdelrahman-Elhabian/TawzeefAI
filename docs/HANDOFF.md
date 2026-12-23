# TawzeefAI v1.0 — Handoff & Checkpoint Log

> **Last updated:** 2026-12-23 (Batch 1A complete, ready for Batch 1B)
> **Branch:** `main`
> **Prior checkpoint commit:** `b5e8ad8` (`docs: add HANDOFF.md checkpoint after Step 1 verification`)
> **Base commit verified:** `ef2a37962441f8c5e8be9596207d8361453ad471` (`Second commit`)

## 1. Completed Work

### Step 1 — Sanity Check & Checkpoint (`b5e8ad8`)
- `python3 -m compileall -q app`: **PASS**
- `ruff check --select E9,F63,F7,F82` on the 6 files patched in `ef2a379`: **PASS** (`applications.py`, `auth.py`, `bank.py`, `interview/service.py`, `rag/retrieve.py`, `worker/runner.py`).
- No syntax or undefined-name bugs found in the 6 modified files.

### Batch 1A — Core Entry + First 3 Missing Routers (DONE)
Created 4 new files:
- `app/main.py`: FastAPI `create_app()` factory + module `app`, strict CSP & security headers (`nosniff`, `DENY`, `no-referrer`, `Permissions-Policy`, COOP/CORP, conditional HSTS, `no-store` on `/v1/`), CORS lock (`ALLOWED_ORIGINS`), dev-only `/docs`/`/redoc`/`/openapi.json`, sanitized JSON error handlers (`HTTPException`, `RequestValidationError`, catch-all 500 with `X-Request-ID`), `/health` & `/ready` (root + `/v1`), all existing routers mounted under their `/v1/...` prefixes, safe `ui/` static mount with JSON fallback placeholder when absent.
- `app/api/v1/interviews.py`: IDOR-safe interview lifecycle router (`/v1/interviews`): `GET /{id}`, `POST /{id}/consent`, `POST /{id}/mic-test` (ephemeral RMS check, zero audio persisted, buffer wiped), `POST /{id}/start`, `POST /{id}/ws-ticket` (single-use ticket via `tickets.py`), `POST /{id}/turns/confirm` (supports `Idempotency-Key` via `app/security/idempotency.py`), `POST /{id}/side-question`, `POST /{id}/pause`, `POST /{id}/resume`, `POST /{id}/rebook`, `POST /{id}/withdraw`, `GET /{id}/report` (HR/auditor only). Reuses `app/interview/service.py`, `tickets.py`, `status_machine.py`, `scheduling/slots.py`.
- `app/api/v1/ws_live.py`: `WSS /v1/interviews/{interview_id}/live` strictly matching `app/schemas/ws_voice_frames.schema.json`: rejects query params (`1008`), checks `Origin` allowlist (`check_origin_allowed`), 16 KB frame cap (`1009`), 15 audio chunks/sec, first-message single-use ticket auth (`consume_ws_ticket`, DB session closed immediately), PCM16 mono 16 kHz buffering in memory only, `EnergyVAD` + `split_overlapping_windows` + `get_stt_provider` + `deduplicate_overlap_text`, unconditional `wipe_pcm_buffer()` on `end_speech`/`barge_in`/`cancel_audio`/error/disconnect, unconfirmed `transcript_draft` output, `heartbeat` renewal, `candidate_qa`, marks `disconnected` on drop without rejecting application.
- `app/api/v1/rag.py`: Strict server-side audience-scoped RAG router (`/v1/rag`): `ConfigDict(extra="forbid")` rejects client-supplied `audience`/`doc_types` spoofing (422). Routes: `POST /ask` (role-locked: `candidate` -> `candidate_public`, `employee`/`hr` -> `hr_internal`), `POST /public` (`job_description` + `public_faq`), `POST /policy` (`employee`/`hr` only, `hr_internal`), `POST /question-bank` (`hr` assigned jobs only, `question_bank`). Reuses `app/rag/answer.py` (3 deterministic pre-LLM refusal gates).

Verification after Batch 1A:
- `python3 -m compileall -q app`: **PASS**
- `ruff check --select E9,F,B033 app/main.py app/api/v1/interviews.py app/api/v1/ws_live.py app/api/v1/rag.py`: **PASS**

## 2. Known Failing Checks / Blockers (Pre-Existing)
1. **Python environment**: `/opt/pyenv/shims/python3` does not currently have runtime dependencies (`sqlalchemy`, `fastapi`, etc.) installed (`ModuleNotFoundError: No module named 'sqlalchemy'`).
2. **CRITICAL — `app/db/models/` is MISSING**:
   - `app/db/session.py` defines `Base(DeclarativeBase)` and `SessionLocal`.
   - `app/db/migrations/versions/0001_initial_v1.py` runs `import app.db.models` and `Base.metadata.create_all(bind=bind)`.
   - 20+ modules import ORM classes from:
     - `app.db.models.identity` (`User`, `SessionRecord`, `HRJobAssignment`, `ConsentRecord`, `IdentityLink`, `TotpRecoveryCode`)
     - `app.db.models.applications` (`Application`, `CandidateProfile`, `CVScore`, `AgentRun`, `StatusHistory`)
     - `app.db.models.jobs` (`Job`, `JobSkill`, `QuestionBankItem`)
     - `app.db.models.interviews` (`Interview`, `InterviewSlot`, `InterviewTurn`, `CandidateInquiry`, `WSTicket`, `InterviewEvidence`, `InterviewReport`)
     - `app.db.models.knowledge` (`KnowledgeDocument`, `KnowledgeChunk`)
     - `app.db.models.ops` (`AuditLog`, `AuditCheckpoint`, `DeletionLedger`, `IdempotencyKey`, `RateLimitBucket`, `Notification`, `OutboxMessage`, `JobQueueItem`)
   - Scheduled in **Batch 1C**; must be completed before running Alembic migrations, runtime smoke checks, or DB-backed tests.
3. **Batch 1B router registration**: `app/main.py` has a marked placeholder comment `# Batch 1B routers (hr, admin, auditor) will be registered here.`

## 3. Existing Static/Data Assets (Untouched — Do NOT Re-copy or Scan)
- `data/cvs/`, `data/bias/`, `data/catalogue_jobs/`, `data/knowledge/` (already copied)
- `data/config/`, `data/handbook/`, `data/hire_patterns/`, `data/pilot_jobs/`
- `docs/AUDIT_AND_MIGRATION_PLAN.md`
- `evaluation/`

## 4. Remaining Micro-Batch Roadmap

- [x] **Step 1:** Sanity check + initial `docs/HANDOFF.md` (`b5e8ad8`)
- [x] **Batch 1A:** Core entry + first 3 routers (`app/main.py`, `interviews.py`, `ws_live.py`, `rag.py`)
- [ ] **Batch 1B (NEXT):** Remaining routers + CLI + container/deploy scaffolding
  - `app/api/v1/hr.py`
  - `app/api/v1/admin.py`
  - `app/api/v1/auditor.py`
  - Register `hr`, `admin`, `auditor` in `app/main.py`
  - `manage.py`
  - `Dockerfile`, `docker-compose.yml`, `deploy/`
- [ ] **Batch 1C:** Missing SQLAlchemy ORM models (`app/db/models/`)
  - `app/db/models/__init__.py`
  - `app/db/models/identity.py`
  - `app/db/models/applications.py`
  - `app/db/models/jobs.py`
  - `app/db/models/interviews.py`
  - `app/db/models/knowledge.py`
  - `app/db/models/ops.py`
- [ ] **Batch 2A:** Pilot job question banks & seed data verification (`data/pilot_jobs/`)
- [ ] **Batch 2B:** Core backend unit/integration tests (`tests/`) + CI workflow (`.github/workflows/`)
- [ ] **Batch 3A:** Frontend UI (`ui/`) — candidate flow & interview room (WebSocket PCM16)
- [ ] **Batch 3B:** Frontend UI (`ui/`) — HR/Admin/Auditor dashboards, final docs & E2E verification

## 5. Next Handoff Prompt (Batch 1B)

```text
Continue building TawzeefAI v1.0 in Abdelrahman-Elhabian/TawzeefAI.

STRICT TOKEN-SAVING RULES:
- Read docs/HANDOFF.md first. Do NOT start over and do NOT rewrite working files.
- Do NOT list or read data/cvs/, data/bias/, data/catalogue_jobs/, or data/knowledge/.
- Inspect ONLY the files needed for Batch 1B.

CHECKPOINT PROTOCOL:
- Update docs/HANDOFF.md after completing Batch 1B with exact files, commit hash, checks, and remaining roadmap.
- Commit and push when done, and print the NEXT HANDOFF PROMPT for Batch 1C (app/db/models/).

BATCH 1B ONLY:
1. app/api/v1/hr.py — HR workspace (assigned jobs only, masked screening views, status transitions with mandatory rejection reason via app/domain/status_machine.py, candidate inquiry replies, interview report review). No auto-reject; admin excluded from HR decisions.
2. app/api/v1/admin.py — admin operations (user/role & HR job assignment management, retention/deletion ledger overview, system config/health diagnostics, NO hiring decisions or raw PII leak).
3. app/api/v1/auditor.py — read-only auditor endpoints (append-only audit_log verification/export, deletion_ledger, status_history, anonymized fairness/bias aggregates, strictly read-only).
4. Wire hr, admin, and auditor routers in app/main.py (replacing the Batch 1B comment).
5. manage.py — CLI entry point (init/migrate check, seed users/jobs/knowledge, worker runner hook, audit checkpoint/verify, retention dry-run/apply).
6. Dockerfile, docker-compose.yml (PostgreSQL 16 + pgvector + app + worker, NO SQLite), and deploy/ (reverse proxy/TLS/WSS & env hardening notes/config).

Verify with `python3 -m compileall -q app manage.py` and `ruff check --select E9,F,B033 app/main.py app/api/v1/hr.py app/api/v1/admin.py app/api/v1/auditor.py manage.py`.
Update docs/HANDOFF.md, commit, and push. STOP after Batch 1B.
```
