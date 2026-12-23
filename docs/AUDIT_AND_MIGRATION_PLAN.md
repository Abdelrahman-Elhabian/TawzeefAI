# TawzeefAI v1.0 — Full Audit & Migration Plan

> **Baseline Audited:** Legacy `tawzeefai` v0.4.0 (`abdodedo20005-hash/DEPI_projects/tawzeefai`), Project Booklet (`الكتيب.pdf`, Dec 2026), and Target Architecture (`TawzeefAI_Architecture.docx`).
> **Target Repository:** `Abdelrahman-Elhabian/TawzeefAI` (v1.0 — modular monolith + background worker + PostgreSQL 16/pgvector + AI interviewing).
> **Privacy Note:** No real personal IDs, personal emails, student/team identifiers, or secrets are migrated into this repository. All fixtures and accounts use synthetic `.example.com` data.

---

## 1. Executive Summary

TawzeefAI v0.4.0 proved the core ethical hiring principles: deterministic rubric scoring (v5), 3-pass PII masking with zero measured leaks on 75 synthetic CVs, a bias control experiment contrasting the rubric against a deliberately naive screener, a halt-on-flag safety gate, grounded policy RAG with 100% refusal on out-of-scope questions, and a strict state machine that forbids automatic rejection.

However, v0.4.0 was scoped for laptop demos (SQLite default, optional Supabase Auth/Storage, in-memory throttling, `localStorage` JWTs, synchronous LLM calls inside a single DB transaction, hashed bag-of-words embeddings) and lacked the entire bilingual AI Interview Engine, durable worker queue, encrypted file vault, separation of duties, and WCAG 2.2 RTL/LTR live voice/text UI specified in `TawzeefAI_Architecture.docx`.

v1.0 upgrades TawzeefAI into a cohesive, zero-vendor-lock-in, production-grade platform running strictly on **PostgreSQL 16 + pgvector** (removing both Supabase and SQLite from runtime/integration paths).

---

## 2. What We Are Keeping from Legacy v0.4.0

| Asset / Guarantee | Source in Legacy | How Preserved / Upgraded in v1.0 |
|---|---|---|
| **Never-auto-reject guarantee** | `app/status.py`, `app/agents/orchestrator.py` | Enforced in pure `app/domain/status_machine.py` (no edge from automatic role to `rejected`/`offer`/`hired`), service layer, AND DB constraints. |
| **Rubric v5 & missing must-have cap (55)** | `data/config/scoring_config.json`, `app/scoring/score.py` | Migrated verbatim (`45/25/10/15/5`, `project_credit=0.75`, `title_word_matching=true`, `missing_mandatory_penalty=15`, `missing_must_have_cap=55`, shortlist bar `60`). Fixed hardcoded `config_version=2` bug to emit `5`. |
| **3-pass PII masking & EG gazetteers** | `app/ingest/mask.py` | Upgraded with externalized JSON gazetteers (`data/config/eg_gazetteers.json` — 35 governorates + Arabic/English universities & variants) and pre-LLM masking so **raw PII never leaves the host**. |
| **7 upload validation codes** | `app/ingest/validate.py` | Preserved exact codes (`empty_file`, `corrupt_pdf`, `wrong_file_type`, `unsupported_extension`, `password_protected`, `no_text_layer`, `too_large`), upgraded with streaming read + zip-bomb & DOCX external-link checks inside an isolated subprocess. |
| **Deterministic EN/AR injection & hidden text scan** | `app/ingest/injection.py`, `app/ingest/extract.py` | Preserved and expanded with additional EN/AR injection patterns, invisible Unicode/bidi controls, and hidden PDF/DOCX text extraction inside a sandboxed subprocess (no network, no secrets, 15s timeout, 512 MB cap). |
| **Halt-on-flag safety rule** | `app/agents/orchestrator.py` | Preserved: `hidden_text`, `possible_injection`, `duplicate_cv` (now scoped per job!) immediately halt after Screening; Ranking/Bias/Policy never execute and no score row is written. |
| **6-agent contracts (5 specialists + orchestrator)** | `app/agents/*` | Kept exact roles & strict Pydantic v2 output schemas (`ParserOutput`, `ScreeningOutput`, `RankingOutput`, `BiasAuditOutput`, `PolicyCheckOutput`) unified in one typed Python engine (LangGraph duplication removed). |
| **Deterministic CV parser fallback** | `app/ingest/fake_parser.py` | Preserved as deterministic rule-first parser (`used_llm: false`) so the platform runs accurately without external API keys and before any LLM enrichment call. |
| **12 HR policy docs (Nile Bloom Technologies)** | `data/knowledge/policy/01..12*.md` | Migrated verbatim into `data/knowledge/policy/` with versioning, effective dates, and strict `hr_internal` audience scoping. |
| **97 / 88 Policy eval sets & 16 ranking cases** | `evaluation/data/` | Migrated verbatim into `evaluation/data/` along with 50 handbook QA items and 75 synthetic CVs + 60 single-attribute bias variants (`data/cvs/`, `data/bias/`). |
| **Bias control experiment** | `evaluation/reference_scorer.py`, `evaluation/run_bias.py` | Preserved so naive screener delta (up to 5.0 pts unmasked -> 0.0 masked) validates that masking — not luck — removes protected attribute signal. |
| **AR↔EN alias lexicon & 3 refusal gates** | `app/rag/text.py`, `app/rag/answer.py` | Externalized to `data/config/ar_en_aliases.json`; kept rarest-term, >34% unknown-term, and ≥50% coverage refusal gates with audience-scoped hybrid RRF + rerank. |
| **3 Pilot core jobs + 15 Catalogue jobs** | `data/jobs/*.json` | Promoted `data_analyst`, `backend_developer`, and `data_scientist` (13 CVs + 3 ranking cases each; `data_analyst` is the architecture doc specimen) to `data/pilot_jobs/` with full AR/EN question banks, 4-anchor rubrics, ASR glossaries, and public FAQs. Remaining 15 jobs placed in `data/catalogue_jobs/` (inactive/archived by default). |
| **Secrets scanner & data validator** | `scripts/secrets_scan.py`, `scripts/validate_data.py` | Preserved and expanded for v1.0 schemas, question banks, and `.env` / vault key patterns. |

---

## 3. Bugs, Flaws & Gaps Found in Legacy v0.4.0

| # | Severity | Legacy Location | Finding | v1.0 Fix |
|---|---|---|---|---|
| 1 | **Critical** | `app/ingest/service.py` -> `parse_cv()` | **Raw unmasked CV text sent to external LLM** during parsing before `mask_pii()` runs. | Mandatory **pre-masking + rule-first parse** before any external LLM call; LLM enrichment receives masked text only. |
| 2 | **Critical** | `app/agents/graph.py`, `app/routers/applications.py` | **5 LLM calls inside a single open DB transaction** synchronously during the HTTP upload request. | HTTP upload stores encrypted CV + enqueues job (`202 Accepted`). Separate `app/worker/` claims via `FOR UPDATE SKIP LOCKED`, closes DB tx BEFORE calling any AI model, writes atomically with lease/generation token. |
| 3 | **Critical** | `app/security.py`, `ui/app.js` | **JWT stored in `localStorage`** (XSS-exposed, unrevocable), HS256 instead of server sessions, `bcrypt` instead of `Argon2id`. | 256-bit random opaque session ID (hashed with pepper in DB) delivered via `__Host-session` cookie (`Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`), CSRF double-submit + `Origin` check, Argon2id (`19 MiB`, `t=2`, `p=1`). |
| 4 | **Critical** | `app/security.py`, `app/routers/admin.py` | **No separation of duties or job assignments**: `admin` inherits all HR rights; HR sees every job; no `auditor` role; no TOTP 2FA. | 5 roles (`candidate`, `employee`, `hr`, `admin`, `auditor`) + `system` internal actor. `admin` cannot decide applications or read raw PII/reports. `hr_job_assignments` enforces per-job access. `auditor` reads pseudonymized logs only. Mandatory TOTP 2FA + single-use recovery codes for `hr`/`admin`. |
| 5 | **High** | `app/ratelimit.py` | **In-memory `LoginRateLimiter`** resets on restart and splits across workers. | Atomic PostgreSQL `rate_limit_buckets` table shared across processes/restarts with sliding window + exponential backoff + `429 Retry-After`. |
| 6 | **High** | `app/ingest/service.py`, `app/models.py` | **Unencrypted CV files on disk & unencrypted `parsed_json` PII in DB**. | Local **AES-256-GCM encrypted vault** (`app/vault/`) outside web root with key ID/version metadata, purpose-logged reads, and orphan cleanup. Sensitive PII blobs encrypted at rest. |
| 7 | **High** | `app/ingest/extract.py`, `app/ingest/validate.py` | **In-process parsing** of untrusted PDF/DOCX; missing DOCX zip-bomb guard (25 MB / 500 entries) and external relationship link detection. | Isolated subprocess extractor (stripped env/secrets, network disabled via socket guard/limits, 15s timeout, 512 MB memory cap), zip-bomb & external XML link checks. |
| 8 | **High** | `app/scoring/score.py` line 209 | **Hardcoded `config_version=2`** despite `scoring_config.json` being version `5`. | Reads `int(CONFIG["version"])` (`5`) directly. |
| 9 | **High** | `app/routers/hr.py` | **Rescoring on every request** (`ranking_by_job`, `compare_applications`); **unpaginated HR lists** (`/hr/applications`, `/hr/audit`, `/hr/jobs/{id}/ranking`); `/hr/metrics` loads entire tables into RAM. | Read immutable stored `scores` rows with composite index `(job_id, status, total, application_id)`. Keyset cursor pagination for applications, rankings, and audit logs. SQL-aggregated metrics. |
| 10 | **High** | `app/ingest/service.py` line 62 | **Global `cv_sha256` duplicate check** across all jobs instead of scoped to the job. | Scoped per `(job_id, cv_sha256)` excluding self (optionally recording cross-job count without leaking across unrelated jobs). |
| 11 | **High** | `app/rag/*`, `app/embeddings.py` | **Hashed bag-of-words embeddings only** in baseline measurements; no real multilingual embedding engine; no audience isolation; uses `SessionLocal()` directly inside domain functions; unbounded `_REWRITES` dict; late-binding `n` bug in `retrieve.py`. | `intfloat/multilingual-e5-small` (ONNX CPU, `384`-d `pgvector`) default + `hashed_bow` benchmark baseline. DB-filtered audiences (`candidate_public`, `hr_internal`, `interview_bank`), versioning/effective dates, `db: Session` injected cleanly, bounded cache, fixed `idf_of` ordering. |
| 12 | **Medium** | `app/agents/graph.py` | **LangGraph + sequential loop duplication** adding heavy dependency with no extra capability. | Single clean typed Python orchestrator (`app/agents/orchestrator.py`) with identical halt/unanimity/never-reject rules. |
| 13 | **Medium** | `app/scheduling/email.py`, `app/scheduling/slots.py` | **Unverified Gmail SMTP**, unescaped HTML interpolation in email body, synchronous send post-commit without retry/DLQ, no internal HR inbox. | Transactional `outbox` table + internal HR inbox notifications written in the same transaction as report/decision. Optional SMTP disabled by default, zero PII in notifications, retry/dead-letter tracking. |
| 14 | **Medium** | `app/db.py`, `supabase/`, `app/supabase_auth.py`, `app/cv_storage.py`, `app/routers/cvs.py` | **Supabase & SQLite lock-in** + ad-hoc `ALTER TABLE` startup hack in `app/db.py`. | Removed completely. Single stack: **PostgreSQL 16 + pgvector + SQLAlchemy 2 + Alembic + least-privilege `roles_init.sql`**. |
| 15 | **Medium** | `app/routers/applications.py` line 96 | Inconsistent audit event (`entity=f"application:{id}"` instead of `entity="application", entity_id=str(id)`). | Standardized audit writer with HMAC hash chain / external checkpoint digest, pseudonymized actor IDs for `auditor`. |
| 16 | **Medium** | Entire codebase | **Missing AI Interview Engine**: no question bank lifecycle, no independent `interview.status`, no adaptive follow-ups, no Q&A side-thread, no WebSocket voice pipeline (`AudioWorklet`, `PCM16 16kHz`, `whisper.cpp`, `Supertonic 3`), no 4-anchor × 25pt scorer with verbatim span checks, no retention/dispute/withdrawal engine. | Full implementation across `app/domain/`, `app/interview/`, `app/ai/`, `app/worker/`, `app/api/v1/`, and `ui/`. |
| 17 | **Medium** | `app/routers/*` | **No `Idempotency-Key` + request hash, no optimistic concurrency (`version` / `409`), no shared WS JSON Schema 2020-12**. | Enforced on all state-mutating `/api/v1` endpoints + `app/schemas/ws_voice_frames.schema.json`. |
| 18 | **Low** | `ui/*` | Single 1,322-line `ui/app.js`, English-only, no RTL logical CSS, no live interview studio, no bank/auditor/admin consoles, limited WCAG 2.2 support. | Modular ES2022 UI (`ui/js/*`), logical CSS (`ui/css/*`), AR/EN `i18n` with `dir="auto"`, `AudioWorklet` processor, accessible keyboard-first controls, font scaling, high-contrast light/dark themes. |

---

## 4. Target Architecture & Migration Map

### 4.1 Stack Replacement Summary
- **Removed:** Supabase Auth, Supabase Storage, `supabase/` migrations, `app/supabase_auth.py`, `app/cv_storage.py`, `app/routers/cvs.py`, SQLite runtime/dev/test paths, `langgraph`, `PyJWT` localStorage flow, `bcrypt`.
- **Added:**
  - **PostgreSQL 16 + pgvector (`384`-d)** via `psycopg` v3 + SQLAlchemy 2 + Alembic.
  - **DB-backed Job Queue** (`job_queue` table, `FOR UPDATE SKIP LOCKED`, 15s heartbeat / 60s lease expiry, generation tokens, priority ordering: `transcribe > turn_reply > build_report > screen_cv > rag_index`).
  - **Append-only `audit_log`** guarded by PostgreSQL triggers (`BEFORE UPDATE / DELETE / TRUNCATE`) + periodic SHA-256 chain hash.
  - **Transactional `outbox` + `notifications`** (internal HR inbox).
  - **Atomic DB `rate_limit_buckets`** (sliding window across processes).
  - **Encrypted Local Vault** (`AES-256-GCM` with `key_id`/`key_version` metadata).
  - **Least-privilege DB Roles** (`deploy/roles_init.sql` / `app/db/roles_init.sql`: `migrator_role`, `app_role`, `worker_role`, `auditor_role`).
  - **Pluggable AI Layer** (`AI_MODE=cloud_free|local|hybrid|mock`): LLM (Groq -> Gemini -> OpenRouter -> local `llama.cpp`/Qwen3-4B), Embeddings (`multilingual-e5-small` ONNX CPU + `hashed_bow` baseline), STT (`whisper.cpp` multilingual + optional consented Groq Whisper), TTS (`Supertonic 3` ONNX + text/replay fallback).
  - **AI Interview Engine & Live Voice WS** (`AudioWorklet` 16 kHz mono PCM16, 100 ms / 3200 B frames, 900 ms silence suggestion, 15s/0.5s overlapping windows, single-use WS ticket, memory-only audio wiped post-transcription, 4-anchor × 25pt scoring with verbatim span check, candidate Q&A side-thread strictly limited to `candidate_public` docs).
  - **Reverse Proxy & Ops** (`deploy/Caddyfile`, `deploy/systemd/*.service`, `deploy/backup_restic.sh`, `docker-compose.yml` with `db`, `api`, `worker`, and optional `caddy` profile).

### 4.2 Legacy-to-v1.0 Module Mapping
| Legacy File | v1.0 Destination |
|---|---|
| `app/status.py` | `app/domain/status_machine.py` (split into `application.status` and `interview.status` + `withdrawal`/`clarification`) |
| `app/scoring/score.py` | `app/domain/scoring_cv.py` (zero FastAPI imports, reads `config_version=5`, adds control naive scorer) |
| `app/ingest/{validate,extract,injection,mask,fake_parser,fake_detector,parse,service}.py` | `app/ingest/*` (subprocess sandbox, pre-LLM masking, externalized EG gazetteers, job-scoped duplicate check, vault storage) |
| `app/agents/*` | `app/agents/*` (single typed Python orchestrator, zero LangGraph, worker-safe, decoupled from DB tx during LLM calls) |
| `app/rag/*` | `app/rag/*` (audience-scoped hybrid RRF + rerank + 3 gates, injected `db: Session`, externalized AR↔EN lexicon) |
| `app/scheduling/slots.py` | `app/scheduling/slots.py` (UTC atomic conditional booking + conflict alternatives) |
| `app/scheduling/email.py` | `app/notifications/*` (internal HR inbox + transactional outbox + optional zero-PII SMTP) |
| `app/security.py`, `app/ratelimit.py`, `app/audit.py` | `app/security/*` (`argon2id`, `__Host-session`, `totp`, `csrf`, `db_ratelimit`, `audit_writer`) + `app/domain/access_control.py` |
| `app/routers/*` | `app/api/v1/*` (`auth`, `jobs`, `bank`, `applications`, `interviews`, `ws_live`, `rag`, `scheduling`, `hr`, `admin`, `auditor`, `health`) |
| `ui/*` | `ui/index.html`, `ui/css/*`, `ui/js/*`, `ui/assets/*` |
| `data/jobs/*` | `data/pilot_jobs/{data_analyst,backend_developer,data_scientist}/` + `data/catalogue_jobs/` (15 inactive) |
| `data/cvs/`, `data/bias/`, `data/knowledge/policy/`, `evaluation/` | Preserved & extended with interview/WS/pilot/E5 evaluations |

---

## 5. Phased Implementation Checklist

1. **Foundation & DB:** `pyproject.toml`, `requirements*.txt`, `app/config.py`, SQLAlchemy 2 models, Alembic initial migration (tables, indexes, `pgvector(384)`, append-only `audit_log` triggers, `roles_init.sql`).
2. **Pure Domain Layer:** Independent `application` and `interview` status machines, RBAC + job-assignment matrix, Rubric v5 + control naive scorer, 4-anchor × 25pt interview scorer + verbatim span verification, question bank lifecycle + coverage validator + deterministic planner, retention/dispute/withdrawal rules.
3. **Security, Vault & Ingest:** Argon2id, `__Host-session` hashed sessions, TOTP 2FA + recovery codes, CSRF/Origin guards, DB rate limiter, audit writer with hash chain, AES-256-GCM encrypted vault, streaming 7-code validator, isolated subprocess extractor (zip-bomb + hidden text + external links), EN/AR injection detector, 3-pass masking + EG gazetteers.
4. **AI Providers, RAG & Agents:** Pluggable LLM/Embedding/STT/TTS interfaces (`cloud_free`, `local`, `hybrid`, `mock`), `multilingual-e5-small` ONNX + `hashed_bow` baseline, audience-scoped RAG with RRF + rerank + 3 refusal gates, unified 6-agent orchestrator.
5. **Interview Engine, Voice WS & Worker:** Session controller, adaptive turn logic, Q&A side-thread, single-use WS ticket manager, VAD/windowing + memory-only PCM16 handling, shared JSON Schema 2020-12, `FOR UPDATE SKIP LOCKED` worker with 15s heartbeat / 60s lease / generation tokens / priority queue / RAM guard.
6. **API v1 & Modular RTL/LTR UI:** All 12 FastAPI v1 routers, OpenAPI + security headers + CSP, accessible WCAG 2.2 HTML/CSS/ES2022 UI with `AudioWorklet` processor and AR/EN switcher.
7. **Data Migration, Evaluations & Testing:** Migrate all synthetic datasets, author rich bilingual question banks / 4-anchor rubrics / ASR glossaries / public FAQs for the 3 pilot jobs, run full `pytest` suite against real `pgvector/pgvector:pg16`, run evaluations (mask leak, bias, ranking, policy 97/88, hashed vs E5, interview eval, cost/latency).
8. **Deployment, CI & Docs:** `Dockerfile`, `docker-compose.yml`, `deploy/Caddyfile`, `deploy/systemd/*`, `deploy/backup_restic.sh`, `.github/workflows/ci.yml`, `docs/SECURITY_CHECKLIST_ASVS5.md`, `docs/API_CONTRACTS.md`, `docs/LOCAL_DEPLOYMENT_UBUNTU.md`, `THIRD_PARTY_NOTICES.md`, `README.md`.
