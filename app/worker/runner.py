"""Background worker runner with RAM budget shedding, 15s heartbeat, and zero open DB transactions during AI compute."""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid

import psutil

from app.agents.orchestrator import execute_agents_no_db, load_screening_context, publish_screening_outcome
from app.config import get_settings
from app.db.models.applications import Application, CandidateProfile, StatusHistory
from app.db.models.identity import HRJobAssignment
from app.db.models.ops import JobQueueItem
from app.db.session import SessionLocal
from app.ingest.extract import extract_text
from app.ingest.mask import mask_pii, pre_mask_raw_text
from app.ingest.rule_parser import detect_fake_cv_signals, parse_cv_rules
from app.interview.service import build_and_publish_report
from app.notifications.service import dispatch_outbox_batch, enqueue_notification
from app.rag.corpus import index_all_knowledge
from app.security.audit import log_event
from app.vault.store import get_vault
from app.worker.queue import claim_next_job, complete_job, fail_job, heartbeat_job

log = logging.getLogger("tawzeef.worker")


def current_ram_gb() -> float:
    return psutil.virtual_memory().used / (1024**3)


def _handle_screen_cv(job: JobQueueItem) -> None:
    """Isolated CV extract -> local rule parse -> 3-pass mask -> vault PII -> 6-agent screen (NO DB lock during AI!)."""
    app_id = uuid.UUID(job.payload["application_id"])

    # Step A: Short DB read for metadata + duplicate check
    with SessionLocal() as db:
        app = db.get(Application, app_id)
        if app is None:
            raise ValueError("application_not_found")
        if app.deleted_at or app.status not in ("applied", "uploading", "parsed"):
            return
        version = app.version
        if "version" in job.payload and version != job.payload["version"]:
            # A retry after successful extraction can resume from the stored profile.
            if app.status != "parsed" or version != job.payload["version"] + 1:
                return
        if app.cv_vault_ref is None or app.status == "parsed":
            profile = db.get(CandidateProfile, app_id)
            if profile is not None and profile.parse_status == "parsed" and profile.masked_json is not None:
                ctx = load_screening_context(db, app_id, identity_values_for_leak_check={})
                blob_ref = None
            else:
                raise ValueError("cv_missing_in_vault")
        else:
            if not app.cv_filename:
                raise ValueError("cv_missing_in_vault")
            blob_ref = app.cv_vault_ref
            filename = app.cv_filename
            sha = app.cv_sha256
            job_id = app.job_id
            dup = (
                db.query(Application.id)
                .filter(
                    Application.job_id == job_id,
                    Application.cv_sha256 == sha,
                    Application.id != app_id,
                    Application.deleted_at.is_(None),
                )
                .first()
                is not None
            )
    # DB session closed!

    if blob_ref is not None:
        vault = get_vault()
        raw_bytes = vault.get_bytes(blob_ref, aad=f"cv:{app_id}".encode())
        # Step B: Heavy isolated extraction & local rule-first parsing/masking (NO DB transaction held!)
        extracted = extract_text(filename, raw_bytes, isolated=True)
        # Pre-mask raw text before anything else touches it — raw PII NEVER leaves host!
        _ = pre_mask_raw_text(extracted.text)
        parsed = parse_cv_rules(extracted.text)
        flags = sorted(set(parsed.flags) | set(extracted.flags) | set(detect_fake_cv_signals(extracted.text, parsed)) | ({"duplicate_cv"} if dup else set()))
        parsed.flags = flags
        masked = mask_pii(parsed)

        identity_values = {
            k: getattr(parsed, k)
            for k in ("name", "email", "phone", "governorate", "date_of_birth", "marital_status", "military_status", "nationality", "religion", "gender")
            if getattr(parsed, k)
        }
        identity_field_names = sorted(identity_values.keys())

        # Encrypt original parsed PII inside vault outside plaintext DB columns
        pii_obj = vault.put_json("pii", parsed.model_dump(mode="json"), aad=f"pii:{app_id}".encode())

        # Step C: Short DB write to store parsed/masked profile + load screening context
        with SessionLocal() as db:
            app = db.get(Application, app_id, with_for_update=True)
            if app is None:
                raise ValueError("application_not_found")
            if app.deleted_at or app.status not in ("applied", "uploading") or app.version != version or app.cv_vault_ref != blob_ref:
                return
            profile = db.get(CandidateProfile, app_id) or CandidateProfile(application_id=app_id)
            profile.parse_status = "parsed"
            profile.masked_json = masked.model_dump(mode="json")
            profile.pii_vault_ref = pii_obj.blob_ref
            profile.pii_vault_key_id = pii_obj.key_id
            profile.flags = flags
            profile.identity_field_names = identity_field_names
            profile.parser_used_llm = False
            profile.parser_model = "rule_first_local"
            db.add(profile)
            old_status = app.status
            app.status = "parsed"
            app.version += 1
            db.add(
                StatusHistory(
                    entity_type="application",
                    entity_id=app.id,
                    old_status=old_status,
                    new_status="parsed",
                    actor_role="system",
                    note="cv extracted and 3-pass masked",
                )
            )
            db.commit()
            ctx = load_screening_context(db, app_id, identity_values_for_leak_check=identity_values)
    # DB session closed BEFORE calling any LLM in the 6-agent orchestrator!

    # Step D: Run 6-agent orchestrator outside DB transaction
    outcome = execute_agents_no_db(ctx)

    # Step E: Short atomic publish
    with SessionLocal() as db:
        publish_screening_outcome(db, ctx, outcome)


def _handle_build_report(job: JobQueueItem) -> None:
    interview_id = uuid.UUID(job.payload["interview_id"])
    with SessionLocal() as db:
        build_and_publish_report(db, interview_id, trigger_reason=job.payload.get("reason", "queued"))


def _handle_rag_index(_job: JobQueueItem) -> None:
    with SessionLocal() as db:
        index_all_knowledge(db)


def _handle_cleanup(_job: JobQueueItem) -> None:
    vault = get_vault()
    with SessionLocal() as db:
        app_refs = {r[0] for r in db.query(Application.cv_vault_ref).filter(Application.cv_vault_ref.is_not(None)).all()}
        pii_refs = {r[0] for r in db.query(CandidateProfile.pii_vault_ref).filter(CandidateProfile.pii_vault_ref.is_not(None)).all()}
        dispatch_outbox_batch(db, limit=50)
    vault.cleanup_orphans(app_refs | pii_refs)


def _escalate_permanent_failure(job: JobQueueItem, error_msg: str) -> None:
    """Route permanent CV screening failures to hr_review and alert assigned HR/ops."""
    with SessionLocal() as db:
        if job.job_type == "screen_cv" and "application_id" in job.payload:
            app_id = uuid.UUID(job.payload["application_id"])
            app = db.get(Application, app_id, with_for_update=True)
            if (app is not None and not app.deleted_at and app.status in ("applied", "uploading", "parsed")
                    and app.version - job.payload.get("version", app.version) in ({0, 1} if app.status == "parsed" else {0})):
                old = app.status
                app.status = "hr_review"
                app.version += 1
                db.add(
                    StatusHistory(
                        entity_type="application",
                        entity_id=app.id,
                        old_status=old,
                        new_status="hr_review",
                        actor_role="system",
                        note=f"permanent worker failure: {error_msg[:120]}",
                    )
                )
                for hr_id in db.query(HRJobAssignment.hr_user_id).filter(HRJobAssignment.job_id == app.job_id).all():
                    enqueue_notification(
                        db,
                        recipient_user_id=hr_id[0],
                        event_type="worker_permanent_failure",
                        dedupe_key=f"permfail:{job.id}:{hr_id[0]}",
                        title="Screening job requires manual review",
                        body=f"Job {app.job_id}: automated screening hit a permanent failure.",
                        entity_type="application",
                        entity_id=str(app.id),
                    )
        log_event(
            db,
            action="worker_job_failed_permanent",
            entity="job_queue",
            entity_id=str(job.id),
            actor_role="system",
            details={"job_type": job.job_type, "attempts": job.attempts, "error": error_msg[:120]},
            commit=True,
        )


def process_one_job(worker_id: str | None = None, *, allowed_types: tuple[str, ...] | None = None) -> bool:
    """Claim and execute a single queued job with background heartbeat thread."""
    cfg = get_settings()
    wid = worker_id or f"worker-{os.getpid()}"
    with SessionLocal() as db:
        job = claim_next_job(db, wid, lease_seconds=cfg.worker_lease_seconds, allowed_types=allowed_types)
    if job is None:
        return False

    stop_hb = threading.Event()

    def _hb_loop() -> None:
        while not stop_hb.wait(cfg.worker_heartbeat_seconds):
            with SessionLocal() as hb_db:
                ok = heartbeat_job(hb_db, job.id, wid, job.generation_token, lease_seconds=cfg.worker_lease_seconds)
                if not ok:
                    break

    hb_thread = threading.Thread(target=_hb_loop, daemon=True)
    hb_thread.start()
    try:
        if job.job_type == "screen_cv":
            _handle_screen_cv(job)
        elif job.job_type == "build_report":
            _handle_build_report(job)
        elif job.job_type == "rag_index":
            _handle_rag_index(job)
        elif job.job_type == "cleanup":
            _handle_cleanup(job)
        else:
            log.info("skipping unsupported inline job_type=%s", job.job_type)
        with SessionLocal() as db:
            accepted = complete_job(db, job.id, wid, job.generation_token)
            if not accepted:
                log.warning("stale worker completion rejected for job=%s gen=%s", job.id, job.generation_token)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        log.exception("worker job failed id=%s type=%s", job.id, job.job_type)
        with SessionLocal() as db:
            status = fail_job(db, job.id, wid, job.generation_token, err)
        if status == "dead_letter":
            _escalate_permanent_failure(job, err)
    finally:
        stop_hb.set()
        hb_thread.join(timeout=2.0)
    return True


def run_worker_forever() -> None:
    cfg = get_settings()
    wid = f"worker-{os.getpid()}"
    log.info("Starting TawzeefAI worker %s (heartbeat=%ss lease=%ss)", wid, cfg.worker_heartbeat_seconds, cfg.worker_lease_seconds)
    high_ram_since: float | None = None
    while True:
        used_gb = current_ram_gb()
        allowed: tuple[str, ...] | None = None
        if used_gb > cfg.local_ram_hard_limit_gb:
            high_ram_since = high_ram_since or time.monotonic()
            if time.monotonic() - high_ram_since >= 30.0:
                # Shed background indexing/precache under memory pressure (16 GB host ceiling)
                allowed = ("transcribe", "turn_reply", "build_report", "screen_cv")
        else:
            high_ram_since = None

        worked = process_one_job(wid, allowed_types=allowed)
        if not worked:
            with SessionLocal() as db:
                dispatch_outbox_batch(db, limit=10)
            time.sleep(cfg.worker_poll_interval_seconds)
