# Release handoff

## Two-minute summary

Serialize booking and turn writes and deduplicate reports. Bind live tickets to sessions and fence superseded sockets. Fail on missing inference assets, cache local prompts and fence CV writes. Evaluate live policy retrieval and preserve scoped table evidence. Require local production services and a reviewed complete report. Pin Pillow 13 and keep fixture evaluation independent. Keep text fallback consent and reconnect state consistent.

Final full suite 42 passed in 8.23s with PostgreSQL, Ruff and compileall clean, Node checked all 13 files. Exercise actual TestClient WebSocket auth, draft and old socket teardown after replacement plus HTTP idempotent replay, conflict and terminal restart. Browser now asks for text consent when switching modalities, ignores replaced socket events and refreshes the connection after resume. No browser or microphone run. Synthetic eval, dependency and remaining blockers below.

Open and next in order

1. Review Pillow exposure in app/ingest/extract_worker.py _extract_pdf and _extract_docx and pin a patched build in requirements.txt and pyproject.toml when available. Repeat pip-audit.
2. Stage verified local assets and test app/ai/tts/provider.py Supertonic3TTSProvider.precache, app/ai/stt/provider.py get_stt_provider, E5 and llama.cpp on target hardware.
3. Investigate leave-07 and privacy-en-2 in app/rag/retrieve.py retrieve_scoped and app/rag/text.py stem_en. Obtain the original per-case export to identify the historical 24.

Next command after setup

    python -m pip_audit --progress-spinner off

Blocked or unverified — Pillow CVE-2026-137940 has no listed fix in this audit. Real models, target hardware, browser journeys, concurrent stress, least privilege and restore tests remain unverified. No production release.

## Decisions, verification and recovery

### c7a55c3 — Serialize booking and turn writes and deduplicate reports

12 integration tests passed on PG 16.16. Use signed-safe 31 bits, application lock for duplicate attempts, strict [start,end) and latest consent, exact next sequence and latest revision. Allow completed edits until application leaves interviewed. Queue revisions and reuse current report under lock. Save response and turn together. Removed eager runner import to break service cycle. Docker is per-user, use docker desktop start. pg8000 was absent, use repo psycopg and disable inaccessible pytest cache.

Files include both root status documents and app/scheduling/slots.py app/api/v1/interviews.py app/interview/service.py app/worker/__init__.py ui/js/interview_voice.js tests/test_postgres_integration.py

### b31e11e — Bind live tickets to sessions and fence superseded sockets

PostgreSQL integration subset -k completed_interview passed (1 passed, 11 deselected). Validate cookie and owner per frame, rotate generation per ticket to distinguish same-browser replacements, lock disconnect, check expiry, sequence and stored cloud consent. Tested helper replay, wrong session and stale generation, no real socket/browser run.

Files include both root status documents and app/api/v1/interviews.py app/api/v1/ws_live.py app/interview/service.py tests/test_postgres_integration.py

### e27a3e7 — Fail on missing inference assets, cache local prompts and fence CV writes

3 passed in tests/test_providers.py and tests/test_worker_screening.py after allowing temp access. Explicit mock or hash selection only. Fake SDK exercised cache isolation and reuse. Real precache-tts failed with FileNotFoundError for Supertonic 3 ONNX. Use published bilingual prompts offline and serve only current prompt audio. Lock upload and mark uploading in same transaction as enqueue. Recheck status and version at parse, publication and failure to prevent resurrection. No parallel load or playback test. Alembic head and seed succeeded (12 policy, 6 public docs).

Files include both root status documents and app/agents/orchestrator.py app/ai/embeddings/provider.py app/ai/stt/provider.py app/ai/tts/provider.py app/api/v1/applications.py app/api/v1/interviews.py app/api/v1/ws_live.py app/worker/runner.py manage.py pyproject.toml requirements-ml.txt tests/test_worker_screening.py tests/test_providers.py ui/js/interview_voice.js

### 4c214d0 — Evaluate live policy retrieval and preserve scoped table evidence

PostgreSQL 16.16/vector 1.0.0, 2 RAG tests passed. See docs/POLICY_DIAGNOSIS.md. Baseline 63/97 and 77/88 after heading normalization. Revised 96/97 and 87/88, 26/26 refusals. Intermediate 87/80 had false answers, 94/86 fixed unsupported queries, 92/88 over-weighted headings. Prefer original terms, scoped stems and complete blocks, reject unknown concepts and unrestricted summaries. Align question_bank with DB and require job. Small corpus scan trades speed for inflection recall. No bank indexing. Historical audit IDs absent. Only 4 positive paraphrases specify facts.

Files include both root status documents and app/rag/answer.py app/rag/corpus.py app/rag/retrieve.py app/rag/text.py data/config/ar_en_aliases.json manage.py evaluation/policy_live.py tests/test_rag_postgres.py docs/POLICY_DIAGNOSIS.md

### 2771ccd — Require local production services and a reviewed complete report

13 passed, 11 deselected with tests/test_release_config.py tests/test_postgres_integration.py -k 'production or ready or completed_interview or wrong_pg'. Enforce local mode, loopback /v1 without credentials or proxies, nonempty llama model, E5, local STT and strict vault decoding. Probe PG16 and vector, nonempty E5 files and local /models identity. File presence does not prove inference. Require latest completed attempt, current complete scored report and matching review version for accept/reject after booking. Preserve pre-interview screening, hold and clarification. Verified missing, incomplete, stale and synthetic complete report including zero score.

Files include both root status documents and app/ai/llm/provider.py app/api/v1/health.py app/api/v1/hr.py app/config.py tests/test_postgres_integration.py tests/test_release_config.py

### 1f86656 — Pin Pillow 13 and keep fixture evaluation independent

Pillow 12.3.0 to 13.0.0 in .venv, pip check clean. Python 3.13.5 with PG16.16 and vector 1.0.0 passed 42 tests, no skips. Ruff, compileall and 13 Node 24.19.0 syntax checks passed. eval-all passed (16 ranking, 50 QA, 97 policy and 88 paraphrase fixtures, rubric Spearman 1.0, masked spread 0). eval-policy 96/97 and 87/88, citations 84/85 and 73/74, all facts 84/85 and 4/4, refusals 26/26. pip-audit exit 1, Pillow CVE-2026-137940 only. Gitleaks 8.30.1 scanned 27 commits through 2771ccd clean. Initial Ruff found nine issues, fixed import ordering and script path setup. eval-all auto-discovery ran policy_live.py outside package context, so explicitly launch evaluation.run. Sandbox pip could not reach index. Use native Node binary, bin wrapper failed module resolution.

Files include both root status documents and requirements.txt pyproject.toml app/api/v1/applications.py app/db/migrations/versions/0002_question_bank_api_contract.py app/ingest/mask.py app/interview/service.py evaluation/run.py manage.py

### HEAD (git rev-parse --short HEAD) — Keep text fallback consent and reconnect state consistent

Final full suite 42 passed in 8.23s with PostgreSQL, Ruff and compileall clean, Node checked all 13 files. Exercise actual TestClient WebSocket auth, draft and old socket teardown after replacement plus HTTP idempotent replay, conflict and terminal restart. Browser now asks for text consent when switching modalities, ignores replaced socket events and refreshes the connection after resume. No browser or microphone run. Synthetic eval, dependency and remaining blockers below.

Files include both root status documents and app/api/v1/interviews.py app/interview/service.py ui/js/interview_voice.js tests/test_postgres_integration.py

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
python -m pip install --target .venv\js-tools nodejs-wheel==24.19.0
$node=".venv\js-tools\nodejs_wheel\node.exe"
& $node --version
Get-ChildItem ui -Recurse -Filter *.js | ForEach-Object { & $node --check $_.FullName; if ($LASTEXITCODE) {throw $_.Name}; $_.Name }
python manage.py eval-all
python manage.py eval-policy
python -m pip_audit
$ErrorActionPreference='Stop'
$root="https://github.com/gitleaks/gitleaks/releases/download/v8.30.1"
$name="gitleaks_8.30.1_windows_x64.zip"
Invoke-WebRequest "$root/$name" -UseBasicParsing -OutFile .venv\leaks.zip
Invoke-WebRequest "$root/gitleaks_8.30.1_checksums.txt" -UseBasicParsing -OutFile .venv\checksums.txt
$hash=(Get-FileHash .venv\leaks.zip).Hash
if (!(Select-String -Path .venv\checksums.txt -SimpleMatch "$hash  $name")) {throw "Checksum mismatch"}
Expand-Archive .venv\leaks.zip .venv\leaks
.venv\leaks\gitleaks.exe git --redact .
```

The test fixture migrates test_release automatically. The separate release_eval schema is for seeding. Wait for pg_isready if createdb races startup. Docker stop taw-release discards these disposable databases. Database and Git writes require a shell with local access. Keep .env, .venv and the architecture DOCX untracked. Commands for pending features become available as steps land.

After staging licensed assets in models/supertonic-3, run `python manage.py precache-tts`, set TTS_PROVIDER=supertonic3 for replay. The command does not fetch models.

For JSON evidence run `python manage.py eval-policy | Set-Content -Encoding utf8 .venv\policy.json`. Check passed counts, not just exit status. To compare with old retrieval, from the root run the following after database setup. This replaces the synthetic index only. Restore it afterward.
```powershell
git archive -o .venv/base.zip e27a3e7
Expand-Archive .venv/base.zip .venv/base
Copy-Item evaluation/policy_live.py .venv/base/evaluation/
Push-Location .venv/base
python manage.py seed
python -c "from evaluation.policy_live import run; run()" | Set-Content -Encoding utf8 ../baseline.json
Pop-Location
python manage.py seed
python manage.py eval-policy
```
