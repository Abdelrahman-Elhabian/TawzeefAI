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
import uuid
from datetime import UTC, datetime, time, timedelta, timezone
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


def _seed_pilot_question_bank(db, job_id: str, bank: dict, approver_id: uuid.UUID) -> tuple[int, bool, list[str]]:
    from sqlalchemy import select

    from app.db.models.jobs import Job, JobSkill, QuestionBankItem
    from app.domain.question_bank import BankCandidateQuestion, validate_job_bank_coverage

    if bank.get("job_id") != job_id:
        raise ValueError(f"question bank job_id does not match seeded job '{job_id}'")
    rows = bank.get("questions")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"question bank for '{job_id}' is empty or invalid")

    existing = db.scalars(select(QuestionBankItem).where(QuestionBankItem.job_id == job_id)).all()
    existing_by_key = {(item.code, item.version): item for item in existing}
    question_ids: dict[str, uuid.UUID] = {}
    question_versions: dict[str, int] = {}
    for item in existing:
        if item.version > question_versions.get(item.code, 0):
            question_ids[item.code] = item.id
            question_versions[item.code] = item.version

    for row in rows:
        code = row["code"]
        version = int(row.get("version", 1))
        existing_item = existing_by_key.get((code, version))
        question_ids[code] = existing_item.id if existing_item is not None else uuid.uuid4()

    now = datetime.now(UTC)
    new_items = []
    for row in rows:
        version = int(row.get("version", 1))
        if (row["code"], version) in existing_by_key:
            continue
        parent_code = row.get("parent_code")
        if parent_code and parent_code not in question_ids:
            raise ValueError(f"question '{row['code']}' references unknown parent '{parent_code}'")
        published = row.get("lifecycle", "draft") == "published"
        new_items.append(
            QuestionBankItem(
                id=question_ids[row["code"]],
                job_id=job_id,
                code=row["code"],
                version=version,
                skill_key=row["skill_key"],
                domain=row.get("domain", "general"),
                level=row.get("level", "mid"),
                difficulty=row["difficulty"],
                kind=row["kind"],
                lifecycle=row.get("lifecycle", "draft"),
                text_en=row["text_en"],
                text_ar=row["text_ar"],
                rubric_anchors_json=row.get("rubric_anchors", []),
                parent_question_id=question_ids.get(parent_code) if parent_code else None,
                missing_anchor_key=row.get("missing_anchor_key"),
                approved_by=approver_id if published else None,
                effective_from=now if published else None,
            )
        )

    db.add_all(new_items)
    db.flush()

    required_skills = list(
        db.scalars(
            select(JobSkill.skill_key)
            .where(JobSkill.job_id == job_id)
            .order_by(JobSkill.sort_order)
        ).all()
    )
    items = db.scalars(select(QuestionBankItem).where(QuestionBankItem.job_id == job_id)).all()
    coverage_ok, errors = validate_job_bank_coverage(
        required_skills,
        [
            BankCandidateQuestion(
                id=str(item.id),
                code=item.code,
                skill_key=item.skill_key,
                kind=item.kind,
                lifecycle=item.lifecycle,
                version=item.version,
                difficulty=item.difficulty,
                missing_anchor_key=item.missing_anchor_key,
                anchor_keys=tuple(anchor["key"] for anchor in (item.rubric_anchors_json or [])),
                parent_question_id=str(item.parent_question_id) if item.parent_question_id else None,
            )
            for item in items
        ],
        min_primary_per_skill=db.get(Job, job_id).min_skill_coverage,
    )
    return len(new_items), coverage_ok, errors


def _seed_dev_interview_slots(db, job_ids: list[str], hr_user, *, now: datetime | None = None) -> dict[str, int]:
    from sqlalchemy import select

    from app.db.models.interviews import InterviewSlot
    from app.db.models.jobs import Job
    from app.security.audit import log_event

    if hr_user.role != "hr" or not hr_user.is_active:
        raise RuntimeError("Dev interview slot seeding requires an active HR user.")
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("The slot seed reference time must be timezone-aware.")
    current_time = current_time.astimezone(UTC)
    interviewer_label = "TawzeefAI + HR Panel"
    target_open_slots = 3
    created_by_job: dict[str, int] = {}

    for job_id in sorted(set(job_ids)):
        job = db.get(Job, job_id)
        if job is None:
            raise RuntimeError(f"Cannot seed interview slots for missing job '{job_id}'.")
        if job.tier != "pilot" or job.status != "active":
            continue

        future_slots = db.scalars(
            select(InterviewSlot).where(
                InterviewSlot.job_id == job_id,
                InterviewSlot.start_at > current_time,
            )
        ).all()
        available_count = sum(slot.booked_application_id is None for slot in future_slots)
        missing_count = max(0, target_open_slots - available_count)
        existing_keys = {
            (slot.start_at, slot.end_at, slot.interviewer_label)
            for slot in future_slots
        }
        added = 0
        if missing_count == 0:
            created_by_job[job_id] = 0
            continue

        for day_offset in range(1, 31):
            slot_day = current_time.date() + timedelta(days=day_offset)
            if slot_day.weekday() >= 5:
                continue
            start_at = datetime.combine(slot_day, time(hour=14), tzinfo=UTC)
            end_at = start_at + timedelta(minutes=45)
            key = (start_at, end_at, interviewer_label)
            if key in existing_keys:
                continue

            slot = InterviewSlot(
                job_id=job_id,
                start_at=start_at,
                end_at=end_at,
                interviewer_label=interviewer_label,
            )
            db.add(slot)
            db.flush()
            log_event(
                db,
                action="slot_created",
                entity="interview_slot",
                entity_id=str(slot.id),
                actor=hr_user,
                details={"job_id": job_id, "source": "dev_seed"},
                commit=False,
            )
            existing_keys.add(key)
            added += 1
            missing_count -= 1
            if missing_count <= 0:
                break

        if missing_count > 0:
            raise RuntimeError(f"Could not seed enough future interview slots for job '{job_id}'.")
        created_by_job[job_id] = added

    return created_by_job


def _seed_dev_near_interview_slots(
    db,
    job_ids: list[str],
    hr_user,
    *,
    now: datetime | None = None,
) -> dict[str, list[dict[str, str | bool]]]:
    from sqlalchemy import select

    from app.db.models.interviews import InterviewSlot
    from app.db.models.jobs import Job
    from app.security.audit import log_event

    if hr_user.role != "hr" or not hr_user.is_active:
        raise RuntimeError("Dev interview slot seeding requires an active HR user.")
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("The slot seed reference time must be timezone-aware.")
    current_time = current_time.astimezone(UTC)
    minute_anchor = current_time.replace(second=0, microsecond=0)
    if minute_anchor < current_time:
        minute_anchor += timedelta(minutes=1)

    interviewer_label = "TawzeefAI Dev Near-Term Test Slot"
    egypt_offset = timezone(timedelta(hours=2), name="UTC+02:00")
    target_open_slots = 4
    slot_offsets = (15, 30, 60, 120, *range(180, 24 * 60 + 1, 60))
    slots_by_job: dict[str, list[dict[str, str | bool]]] = {}

    for job_id in sorted(set(job_ids)):
        job = db.get(Job, job_id)
        if job is None:
            raise RuntimeError(f"Cannot seed interview slots for missing job '{job_id}'.")
        if job.tier != "pilot" or job.status != "active":
            continue

        existing_slots = db.scalars(
            select(InterviewSlot).where(
                InterviewSlot.job_id == job_id,
                InterviewSlot.interviewer_label == interviewer_label,
            )
        ).all()
        existing_keys = {
            (slot.start_at, slot.end_at, slot.interviewer_label)
            for slot in existing_slots
        }
        open_future_slots = sorted(
            (
                slot
                for slot in existing_slots
                if slot.start_at > current_time and slot.booked_application_id is None
            ),
            key=lambda slot: slot.start_at,
        )
        created_slot_ids: set[uuid.UUID] = set()

        for offset in slot_offsets:
            if len(open_future_slots) >= target_open_slots:
                break
            start_at = minute_anchor + timedelta(minutes=offset)
            end_at = start_at + timedelta(minutes=45)
            key = (start_at, end_at, interviewer_label)
            if key in existing_keys:
                continue

            slot = InterviewSlot(
                job_id=job_id,
                start_at=start_at,
                end_at=end_at,
                interviewer_label=interviewer_label,
            )
            db.add(slot)
            db.flush()
            log_event(
                db,
                action="slot_created",
                entity="interview_slot",
                entity_id=str(slot.id),
                actor=hr_user,
                details={"job_id": job_id, "source": "dev_near_seed"},
                commit=False,
            )
            existing_keys.add(key)
            open_future_slots.append(slot)
            created_slot_ids.add(slot.id)

        if len(open_future_slots) < target_open_slots:
            raise RuntimeError(f"Could not seed enough near-term interview slots for job '{job_id}'.")

        slots_by_job[job_id] = [
            {
                "id": str(slot.id),
                "start_at_utc": slot.start_at.astimezone(UTC).isoformat(),
                "end_at_utc": slot.end_at.astimezone(UTC).isoformat(),
                "start_at_egypt_utc_plus_2": slot.start_at.astimezone(egypt_offset).isoformat(),
                "end_at_egypt_utc_plus_2": slot.end_at.astimezone(egypt_offset).isoformat(),
                "created": slot.id in created_slot_ids,
            }
            for slot in sorted(open_future_slots, key=lambda item: item.start_at)[:target_open_slots]
        ]

    return slots_by_job


def _cmd_seed_near_slots(_args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.config import get_settings

    cfg = get_settings()
    if cfg.app_env != "dev":
        raise RuntimeError("The seed-near-slots command is available only when APP_ENV=dev.")

    from app.db.models.identity import HRJobAssignment, User
    from app.db.models.jobs import Job
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        hr_user = db.scalar(
            select(User).where(
                User.email == "hr@tawzeef.local",
                User.role == "hr",
                User.is_active.is_(True),
            )
        )
        if hr_user is None:
            raise RuntimeError("An active dev HR seed account is required to seed near-term slots.")
        active_pilot_jobs = db.scalars(
            select(Job).where(Job.tier == "pilot", Job.status == "active").order_by(Job.job_id)
        ).all()
        if not active_pilot_jobs:
            raise RuntimeError("No active pilot jobs are available for near-term slot seeding.")

        assigned_job_ids = set(
            db.scalars(
                select(HRJobAssignment.job_id).where(HRJobAssignment.hr_user_id == hr_user.id)
            ).all()
        )
        unassigned_job_ids = [job.job_id for job in active_pilot_jobs if job.job_id not in assigned_job_ids]
        if unassigned_job_ids:
            raise RuntimeError(
                "The dev HR seed account must be assigned to each active pilot job before seeding slots: "
                + ", ".join(unassigned_job_ids)
            )

        slots_by_job = _seed_dev_near_interview_slots(
            db,
            [job.job_id for job in active_pilot_jobs],
            hr_user,
        )
        db.commit()

    print(json.dumps({"environment": "dev", "near_term_slots_by_job": slots_by_job}, indent=2))
    return 0


def _cmd_seed(_args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.config import get_settings
    from app.db.models.identity import HRJobAssignment, User
    from app.db.models.jobs import Job, JobSkill
    from app.db.session import SessionLocal
    from app.rag.corpus import index_all_knowledge
    from app.security.audit import log_event
    from app.security.passwords import hash_password

    cfg = get_settings()
    pilot_dir = PROJECT_ROOT / "data" / "pilot_jobs"
    seeded_jobs: list[str] = []
    pilot_banks: dict[str, dict] = {}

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
                bank_path = job_dir / "question_bank.json"
                if bank_path.is_file():
                    bank = json.loads(bank_path.read_text(encoding="utf-8"))
                    if bank.get("job_id") != jid:
                        raise ValueError(f"question bank job_id does not match pilot job '{jid}'")
                    pilot_banks[jid] = bank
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

        db.flush()

        # Strictly gate demo user seeding to APP_ENV=dev!
        demo_users_created: list[str] = []
        demo_users_existing = 0
        hr_user = None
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
                else:
                    demo_users_existing += 1
                if role == "hr":
                    if user.role != "hr" or not user.is_active:
                        raise RuntimeError("The configured dev HR seed account must be active with the hr role.")
                    hr_user = user
            if hr_user is not None:
                for jid in seeded_jobs:
                    if db.get(HRJobAssignment, (hr_user.id, jid)) is None:
                        db.add(HRJobAssignment(hr_user_id=hr_user.id, job_id=jid))
        else:
            print(f"APP_ENV={cfg.app_env}: skipping demo accounts (allowed strictly in APP_ENV=dev).")

        job_activation = []
        seeded_slots: dict[str, int] = {}
        activation_failed = False
        if cfg.app_env == "dev":
            if hr_user is None:
                raise RuntimeError("Dev pilot-job seeding requires an active HR seed account.")
            for jid in seeded_jobs:
                job = db.get(Job, jid)
                bank = pilot_banks.get(jid)
                if job is None:
                    raise RuntimeError(f"Seeded pilot job '{jid}' could not be loaded.")
                if bank is None:
                    coverage_ok, coverage_errors = False, ["question_bank.json is missing"]
                    bank_items_added = 0
                else:
                    bank_items_added, coverage_ok, coverage_errors = _seed_pilot_question_bank(
                        db,
                        jid,
                        bank,
                        hr_user.id,
                    )

                if bank_items_added:
                    log_event(
                        db,
                        action="pilot_question_bank_seeded",
                        entity="question_bank",
                        entity_id=jid,
                        actor_role="system",
                        details={"items_added": bank_items_added},
                        commit=False,
                    )
                    db.flush()

                old_status = job.status
                if coverage_ok and job.status == "draft":
                    job.status = "active"
                elif not coverage_ok and job.status == "active":
                    job.status = "draft"
                if job.status != old_status:
                    log_event(
                        db,
                        action="job_status_updated",
                        entity="job",
                        entity_id=jid,
                        actor_role="system",
                        details={"status": job.status, "source": "validated_pilot_seed"},
                        commit=False,
                    )
                    db.flush()

                activation_failed = activation_failed or not coverage_ok
                job_activation.append(
                    {
                        "job_id": jid,
                        "status": job.status,
                        "visible": job.status == "active" and job.tier == "pilot",
                        "coverage_valid": coverage_ok,
                        "coverage_errors": coverage_errors,
                        "bank_items_added": bank_items_added,
                    }
                )
            active_pilot_jobs = [
                jid
                for jid in seeded_jobs
                if (job := db.get(Job, jid)) is not None
                and job.tier == "pilot"
                and job.status == "active"
            ]
            seeded_slots = _seed_dev_interview_slots(db, active_pilot_jobs, hr_user)
        else:
            for jid in seeded_jobs:
                job = db.get(Job, jid)
                job_activation.append(
                    {
                        "job_id": jid,
                        "status": job.status,
                        "visible": job.status == "active" and job.tier == "pilot",
                        "coverage_valid": None,
                        "reason": "publishing pilot question banks is restricted to APP_ENV=dev seeding",
                    }
                )

        db.commit()
        rag_counts = index_all_knowledge(db)

    print(
        json.dumps(
            {
                "seeded_jobs": seeded_jobs,
                "job_activation": job_activation,
                "seeded_interview_slots": seeded_slots,
                "demo_users_created": demo_users_created,
                "demo_users_existing": demo_users_existing,
                "rag": rag_counts,
            },
            indent=2,
        )
    )
    return 1 if activation_failed else 0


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


def _cmd_precache_tts(_args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.ai.tts.provider import Supertonic3TTSProvider
    from app.db.models.jobs import QuestionBankItem
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        rows = db.execute(select(QuestionBankItem.job_id, QuestionBankItem.text_en, QuestionBankItem.text_ar)
                          .where(QuestionBankItem.lifecycle == "published")).all()
    prompts = ((job, lang, text) for job, en, ar in rows for lang, text in (("en", en), ("ar", ar)))
    print("New cached prompts:", Supertonic3TTSProvider().precache(prompts))
    return 0


def _cmd_eval_policy(_args: argparse.Namespace) -> int:
    from evaluation.policy_live import run

    return run()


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
    sub.add_parser(
        "seed-near-slots",
        help="Add four near-term UTC interview slots per active pilot job (APP_ENV=dev only)",
    ).set_defaults(func=_cmd_seed_near_slots)
    sub.add_parser("audit-checkpoint", help="Anchor latest audit_log row hash").set_defaults(func=_cmd_audit_checkpoint)
    sub.add_parser("audit-verify", help="Verify full audit_log hash chain").set_defaults(func=_cmd_audit_verify)

    p_ret = sub.add_parser("retention", help="Run retention purge check or apply")
    p_ret.add_argument("--apply", action="store_true", help="Actually delete expired blobs and write deletion_ledger")
    p_ret.set_defaults(func=_cmd_retention)

    p_test = sub.add_parser("test", help="Run pytest suite")
    p_test.add_argument("pytest_args", nargs=argparse.REMAINDER)
    p_test.set_defaults(func=_cmd_test)

    sub.add_parser("precache-tts").set_defaults(func=_cmd_precache_tts)
    sub.add_parser("eval-policy").set_defaults(func=_cmd_eval_policy)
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
