# Local Deployment on Ubuntu

TawzeefAI v1.0 is designed for PostgreSQL 16 + pgvector. Do not substitute SQLite or Supabase.

## Prerequisites

- Ubuntu Server with Docker Engine and the Docker Compose plugin
- A domain name and public DNS only if enabling the optional Caddy TLS profile
- A secure secret manager or protected `.env` file; never commit application secrets

## Compose deployment

1. Clone the repository and copy the example environment file:

   ```sh
   cp .env.example .env
   chmod 600 .env
   ```

2. Replace the example database password, session pepper, vault key, and seed password. Use independent random values; the vault master key must be base64-encoded 32-byte key material. Update both database URLs when changing the password; percent-encode reserved characters in URLs.
3. Start the stack:

   ```sh
   docker compose up --build -d
   docker compose ps
   ```

   Compose connects API and worker containers to PostgreSQL using the internal `db` hostname. The host `DATABASE_URL` in `.env` remains suitable for local CLI/test commands.

4. Verify health and readiness:

   ```sh
   curl --fail http://127.0.0.1:8000/health
   curl --fail http://127.0.0.1:8000/ready
   ```

   The API container runs `python manage.py init` before Uvicorn starts. This applies Alembic migrations and then reapplies the database role restrictions; the worker waits for the API health check. Readiness requires the database to be available.

5. To seed the pilot jobs in a development-only environment, set `APP_ENV=dev`, then run:

   ```sh
   docker compose exec api python manage.py seed
   ```

   Demo users are created only in `APP_ENV=dev`; configure a non-default `SEED_PASSWORD` and rotate or remove demo accounts before any shared deployment.

## TLS and production

- Configure `deploy/Caddyfile` with the deployment's public hostname before starting the optional `caddy` profile.
- Set production-only environment values to satisfy `app/config.py` guards: strong session pepper, unique base64 32-byte vault key, secure cookies, staff MFA, non-mock AI mode, and disabled public API docs.
- Bind PostgreSQL and application ports only to intended interfaces. Keep the database volume and encrypted vault volume on protected storage.
- Review [backup and hardening](../deploy/BACKUP_AND_HARDENING.md), including database-role separation, encrypted backups, restore validation, and deletion-ledger replay.
- Configure monitoring, log retention, OS patching, certificate renewal, and database backups before accepting candidate information.

## Host-run development

For Python services running directly on Ubuntu, create a virtual environment, install `requirements-dev.txt`, start only PostgreSQL with `docker compose up -d db`, run `python manage.py init`, and then start the API and worker in separate terminals. Host processes use `localhost`; container processes use `db`.

The checked-in configuration is a development template, not a production secret set or hardened deployment manifest. Never use synthetic evaluation results as hiring evidence.
