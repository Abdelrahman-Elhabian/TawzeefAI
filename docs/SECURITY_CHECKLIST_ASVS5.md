# OWASP ASVS 5.0 Implementation Checklist

This is an implementation-oriented checklist, not an ASVS certification or independent penetration-test report. Status describes repository controls and focused automated coverage; deployment-specific controls still require operational verification.

## Identity, authentication, and sessions

- [x] Password hashing uses Argon2id (`app/security/passwords.py`).
- [x] Opaque server-side sessions are delivered using HttpOnly cookies; login rotates an existing valid session.
- [x] State-changing authenticated requests validate a CSRF token and allowed Origin.
- [x] TOTP and recovery-code paths exist for staff MFA; production configuration can require staff MFA.
- [x] Registration fixes the self-service role to `candidate`.
- [x] Focused tests cover cookie flags, session restore/logout, Origin rejection, and missing/valid CSRF behavior when PostgreSQL 16 is available.

## Authorization and separation of duties

- [x] Role permissions are centralized in `app/domain/access_control.py`.
- [x] HR access is scoped to assigned jobs; application IDOR checks return 404 for foreign/unassigned records.
- [x] Admin is not granted HR decision or raw-PII permissions.
- [x] Auditor routes are read-only and serialize pseudonyms instead of actor UUIDs.
- [x] Pure-domain and PostgreSQL-gated tests cover separation of duties, role boundaries, and candidate IDOR behavior.

## Data protection, privacy, and auditability

- [x] CV originals are stored through the encrypted vault; masked CVs omit direct identity, institution, and graduation-year fields before scoring.
- [x] Audit details redact known PII keys and email patterns; audit rows use a hash chain.
- [x] PostgreSQL triggers block update/delete/truncate of audit and deletion-ledger rows.
- [x] A database trigger prevents system actors from recording terminal application decisions.
- [x] Candidate timeline output suppresses HR notes; auditors receive pseudonymized actor information.
- [ ] Production vault/session keys, database roles, backups, retention jobs, and TLS must be configured and verified by the operator.

## Input handling, APIs, and client security

- [x] API request models generally reject unexpected fields; upload validation has explicit error codes and isolated extraction limits.
- [x] The UI uses safe text DOM APIs, same-origin API requests, no browser token storage, and no external CDN assets.
- [x] WebSocket authentication tickets are sent in the first frame and not in the query string.
- [x] Security headers include CSP, frame restrictions, MIME sniffing protection, and no-store for API responses.
- [ ] Run deployment-specific abuse, rate-limit, upload, dependency, and WebSocket tests before production exposure.

## Business logic and worker safety

- [x] Human-only application transitions and independent interview states are enforced by domain rules.
- [x] Worker leases use generation tokens; stale heartbeat/completion attempts are rejected.
- [x] Retry exhaustion uses the queue's database-constrained `dead_letter` status and can trigger manual review escalation.
- [x] PostgreSQL-gated tests cover trigger invariants and worker fencing, retry, and terminal queue states.

## Verification commands

```sh
python -m pytest -ra
python -m ruff check --select E9,F,B033 app/db/models/jobs.py app/db/migrations/versions/0002_question_bank_api_contract.py app/worker/queue.py app/worker/runner.py tests
python -m compileall -q app tests
```

PostgreSQL integration tests require `TAWZEEFAI_TEST_DATABASE_URL` for a dedicated PostgreSQL 16 + pgvector database. A skipped database test is not evidence that the corresponding control was exercised.
