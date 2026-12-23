# TawzeefAI v1.0 — Handoff & Checkpoint Log

> **Last updated:** 2026-12-23 (Batch 3B complete)
> **Branch:** `main`
> **Prior checkpoint commits:** `e9788f4` (Batch 2B UI), `c2188da` (Batch 2A checkpoint), `370d528` (Batch 2A hardening), `97cc9cc` (Batch 2A UI), `4e29940` (Batch 1D), `f7f7e94` (Batch 1B), `eb15ecd` (`app/db/models/`), `1e199a8` (Batch 1A), `b5e8ad8` (Step 1), `ef2a379` (base)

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

## 2. Batch 1D — Pilot Job Data (Complete)

- Added the missing Backend Developer and Digital Marketing Specialist question banks, ASR glossaries, candidate FAQs, and synthetic dialogue fixtures.
- Extended the Data Analyst sample dialogues for metrics and business-explanation coverage. Existing Data Analyst specs, question bank, glossary, and FAQ were retained.
- Confirmed `app/notifications/service.py` selects and assigns `"failed"` for retryable outbox rows, matching the database status constraint; no service change was needed.

Exact files changed:
- `data/pilot_jobs/backend_developer/asr_glossary.json`
- `data/pilot_jobs/backend_developer/public_faq.json`
- `data/pilot_jobs/backend_developer/question_bank.json`
- `data/pilot_jobs/backend_developer/sample_dialogues.json`
- `data/pilot_jobs/data_analyst/asr_glossary.json`
- `data/pilot_jobs/data_analyst/sample_dialogues.json`
- `data/pilot_jobs/marketing_specialist/asr_glossary.json`
- `data/pilot_jobs/marketing_specialist/public_faq.json`
- `data/pilot_jobs/marketing_specialist/question_bank.json`
- `data/pilot_jobs/marketing_specialist/sample_dialogues.json`
- `docs/HANDOFF.md`

Validation:
- Pure-Python pilot data validation: **PASS** — all JSON parsed; every spec has bilingual titles, required fields, and weights summing exactly to `1.0`; every primary has four unique 25-point anchors; follow-ups reference existing anchors and same-difficulty parent questions; candidate FAQs and ASR glossaries passed exact rubric-text and role-specific answer-cue leakage checks.
- `validate_job_bank_coverage`: **PASS** for all three jobs; 10 seeded interview plans per job had no duplicate primary IDs.
- Data Analyst `DA-J03` / `DA-J03-P1` split-payment scenario and equivalent difficulty: **PASS**.
- `python -m compileall -q app`: **PASS**.
- `ruff check --select E9,F,B033 app/notifications/service.py`: **PASS**.

## 3. Existing Static/Data Assets (Untouched — Do NOT Re-copy or Scan)
- `data/cvs/`, `data/bias/`, `data/catalogue_jobs/`, `data/knowledge/` (already copied)
- `data/pilot_jobs/{backend_developer,data_analyst,marketing_specialist}/`
- `data/config/`, `data/handbook/`, `data/hire_patterns/`
- `docs/AUDIT_AND_MIGRATION_PLAN.md`, `evaluation/`

## 4. Batch 2A — UI Foundation, Auth, Candidate Portal & Interview Studio (Complete)

- Added the zero-build-step FastAPI-served `ui/` shell, responsive light/dark design system, RTL/LTR switching, accessible DOM/modal/toast helpers, and English/Arabic UI strings.
- Added same-origin API calls with in-memory CSRF and idempotency headers; auth uses the server-managed HttpOnly session cookie and requires sign-in again when a restored session lacks an in-memory CSRF token.
- Added candidate job browsing/details, explicit CV consent, PDF/DOCX upload errors and manual-entry fallback, public-status-only application timeline, and local-time slot booking with conflict refresh.
- Added interview consent and checklist (including a local-only typing check), zero-penalty text mode, microphone test, AudioWorklet PCM16 capture/resampling, first-frame WebSocket ticket auth, transcript review/confirmation, side-question pause/resume, rebooking/recovery, and accessible text-size controls.
- Candidate-facing content uses safe DOM text APIs; secret scores, HR notes, and hiring decisions are not exposed in the portal.

Implementation commits:
- `97cc9cc` (`feat(ui): add candidate portal and interview studio`)
- `370d528` (`fix(ui): harden voice capture and focus management`)

Exact files changed:
- `ui/index.html`
- `ui/css/tokens.css`
- `ui/css/app.css`
- `ui/js/api.js`
- `ui/js/i18n.js`
- `ui/js/dom.js`
- `ui/js/app.js`
- `ui/js/auth.js`
- `ui/js/candidate.js`
- `ui/js/interview_voice.js`
- `ui/assets/pcm16_worklet.js`
- `docs/HANDOFF.md`

Validation:
- UI source/security and contract validator: **PASS** — no inline scripts, event handlers, or styles; no browser storage, raw HTML sinks, external URLs/CDNs, or WebSocket-ticket query strings; all 35 API references match reviewed router contracts; 196 English/Arabic translation keys match, and all 136 literal UI translation references resolve.
- Browser smoke test: **PASS** — modules loaded, Arabic RTL toggle and login route rendered; mocked text-interview flow covered consent, typing check, turn confirmation with `Idempotency-Key`, question progression, side-question pause banner, and resume.
- AudioWorklet browser probe: **PASS** — a 48 kHz `AudioContext` emitted exact 1,600-sample (100 ms at 16 kHz) frames.
- `git diff --check`: **PASS**.
- `node --check`: **not run** — Node.js is unavailable in the environment. The browser loaded and exercised the ES modules and AudioWorklet instead.
- Browser flow used mocked same-origin API responses; no FastAPI/PostgreSQL runtime integration was run. No backend files were changed, so backend compile checks were not applicable.

## 5. Batch 2B — Employee, HR, Question Bank, Admin & Auditor UI (Complete)

- Added the bilingual Employee Policy Assistant using the employee/HR-only `/v1/rag/policy` scope and source citations.
- Added the HR workspace for assigned-role dashboards, cursor-paginated masked rankings, separate CV/interview evidence, candidate inquiry replies, report overrides, revision-locked human decisions, and purpose-logged identity reveal.
- Added the Question Bank Studio for bilingual questions, four-anchor primary rubrics, assigned-role coverage, draft/review/publish/retire lifecycle controls, major-flaw session interruption warning, and planner-scoped RAG lookup.
- Added admin account/assignment controls, MFA setup and one-time recovery-code display, operations diagnostics, RAG rebuild enqueue, evaluation results, and retention overview; admin views do not expose hiring decisions or candidate reports.
- Added read-only auditor chain verification, audit log and exports, checkpoints, deletion ledger, status history, and k-anonymous fairness aggregates.
- Replaced Batch 2B placeholder navigation with role-checked views; all API-returned content is rendered through safe text nodes, and the views preserve Arabic RTL/English LTR behavior.

Implementation commit: `e9788f4` (`feat(ui): add employee and admin workspaces`).

Exact files changed:
- `ui/css/app.css`
- `ui/js/admin.js`
- `ui/js/app.js`
- `ui/js/auditor.js`
- `ui/js/bank.js`
- `ui/js/hr.js`
- `ui/js/i18n.js`
- `ui/js/policy.js`
- `docs/HANDOFF.md`

Validation:
- Static endpoint/translation/security check: **PASS** — all 34 new API references match reviewed FastAPI routes; all literal UI strings resolve; English and Arabic each contain 431 keys; no duplicate keys, inline scripts or handlers, browser storage, external URLs/CDNs, or raw `innerHTML`.
- Browser module smoke tests: **PASS** — all five new views rendered with mocked responses; policy Q&A rendered an answer and source, bank primary-question creation sent exactly four anchors and the in-memory CSRF header, HR decision sent both revision numbers, and admin user creation sent the expected role/account payload.
- Locale check: **PASS** — Arabic policy view switched to RTL and retained `dir="auto"` for question text.
- `git diff --check`: **PASS**.
- `node --check`: **not run** — Node.js is unavailable; the browser loaded and exercised the ES modules instead.
- No backend files changed; backend compilation and live PostgreSQL integration were not applicable to this batch.

## 6. Remaining Micro-Batch Roadmap

- [x] **Step 1:** Sanity check + initial `docs/HANDOFF.md` (`b5e8ad8`)
- [x] **Batch 1A:** `app/main.py`, `interviews.py`, `ws_live.py`, `rag.py` (`1e199a8`)
- [x] **Batch 1C (completed early):** `app/db/models/` (33 tables + `.gitignore` `/models/` fix + `ws_live.py` `label_en` fix) (`eb15ecd`)
- [x] **Batch 1B:** `hr.py`, `admin.py`, `auditor.py`, wired `app/main.py`, `manage.py`, `Dockerfile`, `docker-compose.yml`, `deploy/`
- [x] **Batch 1D:** Three bilingual pilot-job data bundles and static validation (completed 2026-12-23).
- [x] **Batch 2A:** `ui/` shell + Auth + Candidate Portal + AI Interview Studio (`AudioWorklet` + WS + RTL/LTR) (`97cc9cc`, `370d528`).
- [x] **Batch 2B:** `ui/` Employee Policy Assistant + HR Workspace + Question Bank Studio + Admin & Auditor views (`e9788f4`).
- [x] **Batch 3A:** `tests/` legacy port + 3 pilot jobs E2E + ASVS 5.0 security/RBAC/trigger/worker tests (`e41dcb3`).
- [x] **Batch 3B:** `evaluation/` runnable scripts + `.github/workflows/ci.yml` + `README.md` + `THIRD_PARTY_NOTICES.md` + remaining `docs/` (`c1ebb6a`).

## 7. Batch 3A — Legacy, Pilot E2E & Security Tests (Complete)

- Added pure-domain regression tests for human-only decisions, no auto-rejection after interview failure, separation of duties, and candidate/HR IDOR rules.
- Added pilot-bundle validation and planner tests for all three jobs, including bilingual specs/FAQs, exact weight totals, four unique primary anchors, follow-up mapping, stable per-session primary uniqueness, and the Data Analyst `DA-J03` / `DA-J03-P1` relationship.
- Added PostgreSQL-gated API/integration coverage for session cookies, CSRF, Origin checks, role boundaries, pseudonymized auditor output, all three candidate application/manual-entry flows, question-bank publishing, append-only triggers, system decision guard, and fenced worker retry/dead-letter behavior.
- Fixed the verified question-bank schema/API mismatch with a forward Alembic migration, and aligned permanent worker failure handling with the queue's `dead_letter` constraint.

Implementation commit: `e41dcb3` (`test: add Batch 3A backend coverage`).

Exact implementation files changed:
- `docs/HANDOFF.md`
- `app/db/models/jobs.py`
- `app/db/migrations/versions/0002_question_bank_api_contract.py`
- `app/worker/queue.py`
- `app/worker/runner.py`
- `tests/__init__.py`
- `tests/conftest.py`
- `tests/pilot_helpers.py`
- `tests/test_legacy_port.py`
- `tests/test_pilot_jobs.py`
- `tests/test_postgres_integration.py`

Validation:
- `python -m pytest -ra`: **9 passed, 4 skipped**. PostgreSQL cases were skipped because `TAWZEEFAI_TEST_DATABASE_URL` is not configured.
- `python -m ruff check --select E9,F,B033 app/db/models/jobs.py app/db/migrations/versions/0002_question_bank_api_contract.py app/worker/queue.py app/worker/runner.py tests`: **PASS**.
- `python -m compileall -q app tests`: **PASS**.
- `git diff --check`: **PASS**.
- PostgreSQL 16 + pgvector migration/API/trigger/worker runtime: **not verified**; Docker CLI is present but its daemon is unavailable, and no test database URL is configured. Integration tests require a dedicated database whose name begins `test_` or ends `_test`/`_tests`.

## 8. Batch 3B — Evaluation, CI & Documentation (Complete)

- Added `evaluation/run.py`, a deterministic synthetic-only smoke benchmark. It checks ranking and policy fixture integrity, exercises the CV rubric on three synthetic profiles, and demonstrates the illustrative masking control. It does not read candidate CV, bias, catalogue-job, or knowledge-corpus directories and does not claim production model or retrieval quality.
- Added PostgreSQL 16 + pgvector GitHub Actions CI for focused Ruff checks, compilation, tests, and the synthetic evaluator.
- Added project setup and usage guidance, API contracts, an ASVS 5.0 implementation checklist, Ubuntu deployment guidance, and third-party notices.
- Corrected Compose database URL handling so host-run commands use `localhost` while API/worker containers use the `db` service hostname. Declared `email-validator`, required by the existing `EmailStr` schema.

Implementation commit: `c1ebb6a` (`feat: add Batch 3B evaluation and CI docs`).

Exact implementation files changed:
- `.env.example`
- `.github/workflows/ci.yml`
- `README.md`
- `THIRD_PARTY_NOTICES.md`
- `docker-compose.yml`
- `docs/API_CONTRACTS.md`
- `docs/LOCAL_DEPLOYMENT_UBUNTU.md`
- `docs/SECURITY_CHECKLIST_ASVS5.md`
- `evaluation/run.py`
- `requirements.txt`

Checkpoint file updated: `docs/HANDOFF.md`.

Validation:
- `python -m pytest -ra`: **9 passed, 4 skipped**. PostgreSQL-gated tests were skipped because `TAWZEEFAI_TEST_DATABASE_URL` is not configured.
- Focused Ruff check over changed backend surfaces, tests, and `evaluation/run.py`: **PASS**.
- `python -m compileall -q app tests evaluation`: **PASS**.
- `python manage.py eval-all`: **PASS** — validated 16 ranking records, 50 handbook QA cases, 97 policy questions, and 88 bilingual paraphrases; synthetic CV ranking was strong > partial > weak; the illustrative masking control's score spread changed from 6 to 0.
- Docker Compose configuration and CI YAML parsing: **PASS**.
- `git diff --check`: **PASS**.
- PostgreSQL 16 + pgvector runtime integration remains unverified locally: no dedicated test database URL is configured and the Docker daemon is unavailable. The CI workflow provisions the database service for those tests.

Final roadmap: **Batches 1A–1D, 2A–2B, and 3A–3B are complete.** Production deployment hardening and real PostgreSQL integration verification remain operator/CI checks, not unfinished implementation batches.
