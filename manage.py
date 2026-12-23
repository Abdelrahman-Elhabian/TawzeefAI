#!/usr/bin/env python3
"""TawzeefAI v1.0 unified management CLI.

Commands:
  api               Run FastAPI server via uvicorn
  worker            Run durable PostgreSQL job queue + outbox worker
  init              Apply Alembic migrations (`upgrade head`) and verify pgvector
  migrate-check     Check Alembic migration status and DB readiness
  seed              Seed the 3 pilot jobs (+ demo users strictly when APP_ENV=dev)
  audit-checkpoint  Write an immutable audit_checkpoints anchor row
  audit-verify      Verify SHA-256 hash chain across audit_log
  retention         Evaluate or apply retention purge (`--apply` to execute)
  test              Run pytest suite
  eval-all          Run evaluation benchmarks under evaluation/
  llm-check         Probe configured LLM provider chain
  smoke             Run local API /health & /ready smoke check
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent


def _cmd_api(args: argparse.Namespace) -> int:
    import uvicorn

    from app.config import get_settings

    cfg = get_settings()
    uvicorn.run(
        "app.main:app",
        host=args.host or cfg.app_host,
        port=args.port or cfg.app_port,
        reload=bool(args.reload and cfg.app_env == "dev"),
        proxy_headers=cfg.trust_proxy_headers,
    )
    return 0


def _cmd_worker(_args: argparse.Namespace) -> int:
    from app.worker.runner import run_worker_forever

    run_worker_forever()
    return 0


def _cmd_init(_args: argparse.Namespace) -> int:
    rc = subprocess.call(["alembic", "upgrade", "head"], cwd=str(PROJECT_ROOT))
    if rc != 0:
        return rc
    _apply_database_roles()
    return _cmd_migrate_check(_args)


def _apply_database_roles() -> None:
    import psycopg

    from app.db.session import get_engine

    sql = (PROJECT_ROOT / "app" / "db" / "roles_init.sql").read_text(encoding="utf-8")
    engine = get_engine()
    connection = engine.raw_connection()
    try:
        with psycopg.ClientCursor(connection.driver_connection) as cursor:
            cursor.execute(sql)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _cmd_migrate_check(_args: argparse.Namespace) -> int:
    from sqlalchemy import text

    from app.db.session import SessionLocal

    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        has_vector = db.execute(text("SELECT count(*) FROM pg_extension WHERE extname='vector'")).scalar() == 1
        version = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
    print(json.dumps({"db_ok": True, "pgvector": has_vector, "alembic_version": version}, indent=2))
    return 0 if has_vector and version else 1


def _cmd_seed(_args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.config import get_settings
    from app.db.models.identity import HRJobAssignment, User
    from app.db.models.jobs import Job, JobSkill
    from app.db.session import SessionLocal
    from app.rag.corpus import index_all_knowledge
    from app.security.passwords import hash_password

    cfg = get_settings()
    pilot_dir = PROJECT_ROOT / "data" / "pilot_jobs"
    seeded_jobs: list[str] = []

    with SessionLocal() as db:
        if pilot_dir.is_dir():
            for job_dir in sorted(p for p in pilot_dir.iterdir() if p.is_dir()):
                spec_path = job_dir / "spec.json"
                if not spec_path.is_file():
                    continue
                spec = json.loads(spec_path.read_text(encoding="utf-8"))
                faq_path = job_dir / "public_faq.json"
                public_faq = json.loads(faq_path.read_text(encoding="utf-8")) if faq_path.is_file() else []
                jid = spec["job_id"]
                job = db.get(Job, jid)
                if job is None:
                    job = Job(
                        job_id=jid,
                        title=spec["title"],
                        title_ar=spec.get("title_ar", ""),
                        tier="pilot",
                        status="draft",
                        version=int(spec.get("version", 1)),
                        min_skill_coverage=int(spec.get("min_skill_coverage", 1)),
                        spec=spec,
                        public_faq=public_faq,
                    )
                    db.add(job)
                    db.flush()
                else:
                    job.title = spec["title"]
                    job.title_ar = spec.get("title_ar", "")
                    job.spec = spec
                    job.public_faq = public_faq

                for idx, sk in enumerate(spec.get("interview_skills", [])):
                    skey = sk["skill_key"]
                    existing_sk = db.scalar(
                        select(JobSkill).where(JobSkill.job_id == jid, JobSkill.skill_key == skey)
                    )
                    if existing_sk is None:
                        db.add(
                            JobSkill(
                                job_id=jid,
                                skill_key=skey,
                                label_en=sk.get("label_en", skey),
                                label_ar=sk.get("label_ar", ""),
                                weight=float(sk.get("weight", 0.25)),
                                sort_order=idx,
                            )
                        )
                seeded_jobs.append(jid)

        # Strictly gate demo user seeding to APP_ENV=dev!
        demo_users_created: list[str] = []
        if cfg.app_env == "dev":
            demo_accounts = [
                ("admin@tawzeef.local", "Dev Admin", "admin"),
                ("hr@tawzeef.local", "Dev HR Lead", "hr"),
                ("auditor@tawzeef.local", "Dev Auditor", "auditor"),
                ("employee@tawzeef.local", "Dev Employee", "employee"),
                ("candidate@tawzeef.local", "Dev Candidate", "candidate"),
            ]
            hr_user = None
            for email, name, role in demo_accounts:
                user = db.scalar(select(User).where(User.email == email))
                if user is None:
                    user = User(
                        email=email,
                        full_name=name,
                        hashed_password=hash_password(cfg.seed_password),
                        role=role,
                    )
                    db.add(user)
                    db.flush()
                    demo_users_created.append(email)
                if role == "hr":
                    hr_user = user
            if hr_user is not None:
                for jid in seeded_jobs:
                    if db.get(HRJobAssignment, (hr_user.id, jid)) is None:
                        db.add(HRJobAssignment(hr_user_id=hr_user.id, job_id=jid))
        else:
            print(f"APP_ENV={cfg.app_env}: skipping demo accounts (allowed strictly in APP_ENV=dev).")

        db.commit()
        rag_counts = index_all_knowledge(db)

    print(json.dumps({"seeded_jobs": seeded_jobs, "demo_users_created": demo_users_created, "rag": rag_counts}, indent=2))
    return 0


def _cmd_audit_checkpoint(_args: argparse.Namespace) -> int:
    from app.db.session import SessionLocal
    from app.security.audit import write_checkpoint

    with SessionLocal() as db:
        cp = write_checkpoint(db)
    if cp is None:
        print("No audit_log rows to checkpoint.")
        return 0
    print(json.dumps({"checkpoint_id": cp.id, "last_audit_id": cp.last_audit_id, "chain_hash": cp.chain_hash}, indent=2))
    return 0


def _cmd_audit_verify(_args: argparse.Namespace) -> int:
    from app.db.session import SessionLocal
    from app.security.audit import verify_audit_chain

    with SessionLocal() as db:
        ok, count_or_id, msg = verify_audit_chain(db)
    print(json.dumps({"valid": ok, "count_or_bad_id": count_or_id, "message": msg}, indent=2))
    return 0 if ok else 1


def _cmd_retention(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.config import get_settings
    from app.db.models.applications import Application, CandidateProfile
    from app.db.models.ops import DeletionLedger
    from app.db.session import SessionLocal
    from app.domain.retention import entity_ref_hash, evaluate_application_purge
    from app.vault.store import get_vault

    cfg = get_settings()
    vault = get_vault()
    now = datetime.now(UTC)
    eligible: list[tuple[Application, str]] = []

    with SessionLocal() as db:
        apps = db.scalars(select(Application).where(Application.deleted_at.is_(None))).all()
        for app in apps:
            closed_at = app.updated_at if app.status in ("rejected", "hired", "withdrawn") else None
            dispute_hold = bool((app.hr_decision or {}).get("dispute_hold", False))
            decision = evaluate_application_purge(
                closed_at=closed_at,
                dispute_hold=dispute_hold,
                withdrawn_at=app.withdrawn_at,
                now=now,
            )
            if decision.eligible_for_purge:
                eligible.append((app, decision.reason))

        if args.apply:
            for app, reason in eligible:
                if app.cv_vault_ref:
                    vault.delete(app.cv_vault_ref)
                    app.cv_vault_ref = None
                profile = db.get(CandidateProfile, app.id)
                if profile is not None and profile.pii_vault_ref:
                    vault.delete(profile.pii_vault_ref)
                    profile.pii_vault_ref = None
                app.deleted_at = now
                db.add(
                    DeletionLedger(
                        entity_type="application",
                        entity_ref_hash=entity_ref_hash("application", str(app.id), cfg.session_pepper),
                        reason=reason,
                    )
                )
            db.commit()

    print(
        json.dumps(
            {
                "mode": "apply" if args.apply else "dry_run",
                "eligible_count": len(eligible),
                "reasons": [r for _, r in eligible[:20]],
            },
            indent=2,
        )
    )
    return 0


def _cmd_test(args: argparse.Namespace) -> int:
    cmd = [sys.executable, "-m", "pytest", *(args.pytest_args or [])]
    return subprocess.call(cmd, cwd=str(PROJECT_ROOT))


def _cmd_eval_all(_args: argparse.Namespace) -> int:
    eval_dir = PROJECT_ROOT / "evaluation"
    scripts = sorted(p for p in eval_dir.glob("*.py") if p.name not in ("metrics.py", "reference_scorer.py"))
    if not scripts:
        print("No runnable benchmark scripts found in evaluation/ (only library modules present).")
        return 0
    for script in scripts:
        print(f"Running {script.relative_to(PROJECT_ROOT)} ...")
        rc = subprocess.call([sys.executable, str(script)], cwd=str(PROJECT_ROOT))
        if rc != 0:
            return rc
    return 0


def _cmd_llm_check(_args: argparse.Namespace) -> int:
    from app.ai.llm.provider import get_llm
    from app.config import get_settings

    cfg = get_settings()
    text, meta = get_llm().complete_text(
        "Reply with the single word OK.",
        "Ping",
        max_tokens=16,
        cacheable=False,
        prompt_version="llm_check_v1",
    )
    print(
        json.dumps(
            {
                "ai_mode": cfg.ai_mode,
                "provider_chain": cfg.llm_provider_chain,
                "used_llm": meta.used_llm,
                "model_id": meta.model_id,
                "reply": text.strip()[:64],
            },
            indent=2,
        )
    )
    return 0


def _cmd_smoke(args: argparse.Namespace) -> int:
    import httpx

    base = args.base_url.rstrip("/")
    with httpx.Client(timeout=10) as client:
        r_health = client.get(f"{base}/health")
        r_ready = client.get(f"{base}/ready")
    print(
        json.dumps(
            {
                "health_status": r_health.status_code,
                "health_body": r_health.json() if r_health.headers.get("content-type", "").startswith("application/json") else r_health.text,
                "ready_status": r_ready.status_code,
                "ready_body": r_ready.json() if r_ready.headers.get("content-type", "").startswith("application/json") else r_ready.text,
            },
            indent=2,
        )
    )
    return 0 if r_health.status_code == 200 and r_ready.status_code == 200 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="manage.py", description="TawzeefAI v1.0 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_api = sub.add_parser("api", help="Run FastAPI server")
    p_api.add_argument("--host", default=None)
    p_api.add_argument("--port", type=int, default=None)
    p_api.add_argument("--reload", action="store_true")
    p_api.set_defaults(func=_cmd_api)

    sub.add_parser("worker", help="Run background queue worker").set_defaults(func=_cmd_worker)
    sub.add_parser("init", help="Apply Alembic migrations and verify pgvector").set_defaults(func=_cmd_init)
    sub.add_parser("migrate-check", help="Check migration version and pgvector").set_defaults(func=_cmd_migrate_check)
    sub.add_parser("seed", help="Seed 3 pilot jobs (+ demo users in APP_ENV=dev only)").set_defaults(func=_cmd_seed)
    sub.add_parser("audit-checkpoint", help="Anchor latest audit_log row hash").set_defaults(func=_cmd_audit_checkpoint)
    sub.add_parser("audit-verify", help="Verify full audit_log hash chain").set_defaults(func=_cmd_audit_verify)

    p_ret = sub.add_parser("retention", help="Run retention purge check or apply")
    p_ret.add_argument("--apply", action="store_true", help="Actually delete expired blobs and write deletion_ledger")
    p_ret.set_defaults(func=_cmd_retention)

    p_test = sub.add_parser("test", help="Run pytest suite")
    p_test.add_argument("pytest_args", nargs=argparse.REMAINDER)
    p_test.set_defaults(func=_cmd_test)

    sub.add_parser("eval-all", help="Run evaluation suite").set_defaults(func=_cmd_eval_all)
    sub.add_parser("llm-check", help="Check configured LLM provider chain").set_defaults(func=_cmd_llm_check)

    p_smoke = sub.add_parser("smoke", help="Smoke-check /health and /ready")
    p_smoke.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_smoke.set_defaults(func=_cmd_smoke)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
