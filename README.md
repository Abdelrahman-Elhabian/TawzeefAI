# TawzeefAI v1.0

TawzeefAI is a bilingual recruitment and structured-interview platform built around privacy controls, explainable evidence, and human-owned hiring decisions. The application is a FastAPI modular monolith with a PostgreSQL 16 + pgvector database, a durable worker queue, and a zero-build-step Arabic/English UI.

## Core guarantees

- PostgreSQL 16 + pgvector is the only supported database; SQLite and Supabase are not supported.
- Candidate sessions use server-side opaque cookies, CSRF checks, and role-based API access.
- HR access is assignment-scoped; administrators do not inherit HR hiring-decision or candidate-PII permissions.
- CV uploads are encrypted in the local vault, and masked CVs are used for scoring.
- AI output is advisory. Only an authorized human HR user can issue hiring decisions; technical failures and interview absence never auto-reject a candidate.
- The candidate UI uses a zero-build-step HTML/CSS/ES-module shell and system font stacks; it does not depend on external CDN assets.

## Requirements

- Python 3.12
- Docker Engine with Docker Compose, or a separately managed PostgreSQL 16 server with pgvector available
- A PostgreSQL role permitted to create the schema and the `vector` extension for the initial migration

## Local development with Docker Compose

1. Copy `.env.example` to `.env`. Replace all placeholder credentials and keys with local values; never commit `.env`.
2. The example database password is shared by the Compose database and application URL. If you change it, update `POSTGRES_PASSWORD`, `DATABASE_URL`, and `COMPOSE_DATABASE_URL`. Keep credentials URL-safe or percent-encode them in the URLs; the Compose URL uses the `db` service hostname.
3. Start the API, worker, and PostgreSQL:

   ```sh
   docker compose up --build -d
   ```

4. Check service health:

   ```sh
   docker compose ps
   curl http://127.0.0.1:8000/health
   curl http://127.0.0.1:8000/ready
   ```

The API container runs `python manage.py init` before starting: it applies Alembic migrations, reapplies the database role restrictions, and verifies pgvector. The worker waits for the API health check before starting. The database, vault, and TTS cache use named volumes.

To seed the three pilot jobs, set `APP_ENV=dev` and run:

```sh
docker compose exec api python manage.py seed
```

In development, this seeds the bundled question banks with the dev HR seed account as approver and activates only jobs that pass the published-primary coverage check. Outside development, newly seeded jobs remain drafts for HR review and activation.

Demo accounts are only created when `APP_ENV=dev`. Change `SEED_PASSWORD` before using them. Do not use demo credentials in production.

## Running Python services on the host

Create a virtual environment and install development dependencies:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
docker compose up -d db
python manage.py init
python manage.py api
```

In another terminal, with the same environment activated:

```sh
python manage.py worker
```

On PowerShell, activate with `.venv\Scripts\Activate.ps1`. Host-run services use the `localhost` URL from `.env`; Compose containers use the internal `db` hostname.

## Checks and evaluations

Run the unit tests and any configured PostgreSQL integration tests:

```sh
python -m pytest -ra
```

The integration suite only runs with `TAWZEEFAI_TEST_DATABASE_URL` pointing to a dedicated PostgreSQL 16 + pgvector database whose name begins with `test_` or ends with `_test`/`_tests`. Export the value in the process environment before running pytest; pytest does not automatically load `.env`. The test fixture applies migrations and refuses SQLite or the configured application database.

```sh
export TAWZEEFAI_TEST_DATABASE_URL="postgresql+psycopg://tawzeef:your-test-password@localhost:5432/tawzeefai_test"
python -m pytest -ra
```

In PowerShell, set it with `$env:TAWZEEFAI_TEST_DATABASE_URL = "postgresql+psycopg://tawzeef:your-test-password@localhost:5432/tawzeefai_test"`.

Run the available local evaluation harness:

```sh
python manage.py eval-all
```

Evaluation data and generated examples are synthetic. The current harness validates benchmark fixture structure, exercises the deterministic CV rubric on three synthetic profiles, and demonstrates the illustrative naive-bias control before and after masking. It does **not** evaluate production model quality, retrieve real policy documents, or provide a fairness certification. It does not read candidate CV, bias, catalogue-job, or knowledge-corpus directories.

## API and deployment documentation

- [API contracts](docs/API_CONTRACTS.md)
- [ASVS 5.0 security implementation checklist](docs/SECURITY_CHECKLIST_ASVS5.md)
- [Ubuntu deployment](docs/LOCAL_DEPLOYMENT_UBUNTU.md)
- [Backup and hardening](deploy/BACKUP_AND_HARDENING.md)
- [Batch handoff and validation history](docs/HANDOFF.md)

Interactive OpenAPI documentation is available at `/docs` in non-production configurations when enabled. Production disables the public docs endpoints by default.
