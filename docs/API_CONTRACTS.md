# API Contracts

This document describes shared contract rules and route ownership. The generated OpenAPI schema in a non-production environment is the source of truth for request and response models. OpenAPI endpoints are disabled in production by default.

## Shared HTTP rules

- API routes use the `/v1/` prefix. Health/readiness probes are available at `/health`, `/ready`, `/v1/health`, and `/v1/ready`.
- Authentication is a server-side session cookie (`tawzeef_session` in local HTTP development; `__Host-session` when secure cookies are enabled). The session token is not returned in JSON or stored by the UI.
- State-changing requests made with an authenticated session require the `X-CSRF-Token` header and an allowed `Origin`. The token is returned by registration/login and is held in UI memory.
- The UI sends JSON using same-origin requests. It uses `Idempotency-Key` for operations whose API contract supports replay protection.
- Errors use an HTTP status plus a JSON `detail`; validation response shapes may vary by endpoint.
- Dates are UTC in storage/API responses unless a route documents otherwise. Clients localize them for display.
- Candidate-facing job/application routes never return private HR notes, internal scores, or question-bank rubrics.

## Route groups

| Prefix | Purpose | Access boundary |
|---|---|---|
| `/v1/auth` | Candidate registration, login/session restore, logout, and TOTP operations | Registration can only create a candidate role. Staff access is subject to configured MFA requirements. |
| `/v1/jobs` | Public pilot-job listing/details and HR lifecycle management | Public reads expose job descriptions and public FAQs only; HR management requires an assignment. |
| `/v1/applications` | Candidate applications, consent, manual CV fallback, public timeline, and withdrawal | Candidates can access only their own applications. HR access is assignment-scoped. |
| `/v1/slots` | Interview-slot discovery and booking | Candidate/HR authorization and revision/conflict checks apply. |
| `/v1/interviews` | Candidate interview setup, turns, transcript confirmation, and Q&A side-thread | Candidate ownership and interview state are checked server-side. |
| `/v1/interviews/{id}/live` | Live voice WebSocket | Uses WSS in production. A single-use ticket is sent in the first WebSocket message, never in the URL query. |
| `/v1/bank` | HR question-bank CRUD, lifecycle, and coverage | HR must be assigned to the job. Rubrics are secret and are not candidate-facing. |
| `/v1/rag` | Public-job, internal-policy, and planner question answering | Audience/doc types are selected server-side from the authenticated role; clients cannot choose them. |
| `/v1/hr` | Assigned-job workspace, masked evidence, human decisions, and purpose-logged reveal | HR only; assignment and revision checks are enforced. |
| `/v1/admin` | Account/assignment administration, operations, and retention summaries | Admin only; this role does not inherit HR decision or PII-read rights. |
| `/v1/auditor` | Read-only chain verification, pseudonymized events, and aggregate exports | Auditor only; audit serialization omits `actor_id`. |

## Application and interview safety

- Application creation requires explicit CV-processing consent and can accept `Idempotency-Key`.
- CV manual-entry is an accessible fallback; uploads return machine-readable validation errors.
- Application and interview state machines are independent. System actors cannot transition applications to `rejected`, `offer`, or `hired`.
- Candidate timeline responses suppress internal HR notes. HR decision endpoints require the current application revision and a human reason where applicable.
- Transcript text is a draft until the candidate confirms it through the turn-confirmation API. Voice tickets are not accepted as query parameters.

For exact path, schema, and status-code details, inspect the non-production OpenAPI document or the corresponding router under `app/api/v1/`.
