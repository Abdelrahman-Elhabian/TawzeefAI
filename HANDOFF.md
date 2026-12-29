# Release handoff

## Two-minute summary

Serialize booking and turn writes and deduplicate reports. Bind live tickets to sessions and fence superseded sockets.

PostgreSQL integration subset -k completed_interview passed (1 passed, 11 deselected). Validate cookie and owner per frame, rotate generation per ticket to distinguish same-browser replacements, lock disconnect, check expiry, sequence and stored cloud consent. Tested helper replay, wrong session and stale generation, no real socket/browser run.

Open and next in order

1. app/ai/stt/provider.py get_stt_provider and embeddings, SDK and worker guards.
2. evaluation/policy_live.py live evaluation and ranking.
3. app/config.py production validation, HR and dependencies.

Next command after setup

    Get-Content app/ai/tts/provider.py

Blocked or unverified — Real model assets, browser acceptance, least privilege, load and security review remain unverified.

## Decisions, verification and recovery

### c7a55c3 — Serialize booking and turn writes and deduplicate reports

12 integration tests passed on PG 16.16. Use signed-safe 31 bits, application lock for duplicate attempts, strict [start,end) and latest consent, exact next sequence and latest revision. Allow completed edits until application leaves interviewed. Queue revisions and reuse current report under lock. Save response and turn together. Removed eager runner import to break service cycle. Docker is per-user, use docker desktop start. pg8000 was absent, use repo psycopg and disable inaccessible pytest cache.

Files include both root status documents and app/scheduling/slots.py app/api/v1/interviews.py app/interview/service.py app/worker/__init__.py ui/js/interview_voice.js tests/test_postgres_integration.py

### HEAD (git rev-parse --short HEAD) — Bind live tickets to sessions and fence superseded sockets

PostgreSQL integration subset -k completed_interview passed (1 passed, 11 deselected). Validate cookie and owner per frame, rotate generation per ticket to distinguish same-browser replacements, lock disconnect, check expiry, sequence and stored cloud consent. Tested helper replay, wrong session and stale generation, no real socket/browser run.

Files include both root status documents and app/api/v1/interviews.py app/api/v1/ws_live.py app/interview/service.py tests/test_postgres_integration.py

## Reproduce in PowerShell

Use a fresh checkout on fix/release-blockers and Docker Desktop. Only synthetic data. For an existing taw-release container skip creation and reuse its local ignored credential. Never point seed or tests at a deployment.

```powershell
Set-Location D:\TawzeefAI
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt -r requirements-ml.txt
docker desktop start
$env:POSTGRES_PASSWORD=[guid]::NewGuid().ToString("N")
Set-Content .venv\release-pg $env:POSTGRES_PASSWORD
docker run --rm -d --name taw-release -e POSTGRES_PASSWORD -e POSTGRES_DB=release_eval -p 127.0.0.1:55432:5432 pgvector/pgvector:pg16
Start-Sleep 5
docker exec taw-release createdb -U postgres test_release
docker exec taw-release psql -U postgres -d release_eval -c 'show server_version'
$env:Path="$PWD\.venv\Scripts;$env:Path"
$env:PYTHONIOENCODING="utf8"
$base="postgresql+psycopg://postgres:$(Get-Content .venv\release-pg)@127.0.0.1:55432/"
$env:DATABASE_URL=$base+"release_eval"
$env:TAWZEEFAI_TEST_DATABASE_URL=$base+"test_release"
$env:AI_MODE="mock"
$env:EMBEDDING_PROVIDER="hashed_bow"
$env:PGTZ="UTC"
$env:APP_ENV="dev"
$env:VAULT_MASTER_KEY=python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
python -m alembic upgrade head
python manage.py seed
python -m pytest -o addopts= -q --tb=short -p no:cacheprovider tests/test_postgres_integration.py
python -m pytest -o addopts= -q --tb=short -p no:cacheprovider 
python -m ruff check --no-cache .
python -m compileall -q app tests evaluation manage.py
Get-ChildItem ui -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
python manage.py eval-all
python manage.py eval-policy
python -m pip_audit
gitleaks git --redact .
```

The test fixture migrates test_release automatically. The separate release_eval schema is for seeding. Wait for pg_isready if createdb races startup. Docker stop taw-release discards these disposable databases. Database and Git writes require a shell with local access. Keep .env, .venv and the architecture DOCX untracked. Commands for pending features become available as steps land.

