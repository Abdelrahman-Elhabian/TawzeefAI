"""Durable PostgreSQL job queue using FOR UPDATE SKIP LOCKED (no Redis/Celery needed).

Priority order (lower = higher priority):
  transcribe (10) > turn_reply (20) > build_report (30) > screen_cv (40) > tts_precache (50) > rag_index (60) > cleanup (70)
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.ops import JobQueueItem

PRIORITIES: dict[str, int] = {
    "transcribe": 10,
    "turn_reply": 20,
    "build_report": 30,
    "screen_cv": 40,
    "tts_precache": 50,
    "rag_index": 60,
    "cleanup": 70,
}


def enqueue_job(
    db: Session,
    job_type: str,
    payload: dict,
    *,
    max_attempts: int = 3,
    commit: bool = False,
) -> JobQueueItem:
    if job_type not in PRIORITIES:
        raise ValueError(f"unknown job_type: {job_type}")
    item = JobQueueItem(
        job_type=job_type,
        priority=PRIORITIES[job_type],
        status="queued",
        payload=payload,
        max_attempts=max_attempts,
        available_at=datetime.now(UTC),
    )
    db.add(item)
    if commit:
        db.commit()
    else:
        db.flush()
    return item


def claim_next_job(
    db: Session,
    worker_id: str,
    *,
    lease_seconds: int = 60,
    allowed_types: tuple[str, ...] | None = None,
) -> JobQueueItem | None:
    """Atomically claim the highest-priority ready job (or reclaim an expired lease) and commit BEFORE compute."""
    now = datetime.now(UTC)
    stmt = (
        select(JobQueueItem)
        .where(
            (
                (JobQueueItem.status == "queued") & (JobQueueItem.available_at <= now)
            )
            | (
                (JobQueueItem.status == "leased") & (JobQueueItem.lease_expires_at < now)
            )
        )
        .order_by(JobQueueItem.priority.asc(), JobQueueItem.created_at.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if allowed_types:
        stmt = stmt.where(JobQueueItem.job_type.in_(allowed_types))
    job = db.scalar(stmt)
    if job is None:
        return None
    job.status = "leased"
    job.lease_owner = worker_id
    job.generation_token += 1
    job.attempts += 1
    job.heartbeat_at = now
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    job.updated_at = now
    db.commit()  # Transaction CLOSED before any heavy AI compute starts!
    db.refresh(job)
    return job


def heartbeat_job(db: Session, job_id: uuid.UUID, worker_id: str, generation_token: int, lease_seconds: int = 60) -> bool:
    now = datetime.now(UTC)
    res = db.execute(
        update(JobQueueItem)
        .where(
            JobQueueItem.id == job_id,
            JobQueueItem.status == "leased",
            JobQueueItem.lease_owner == worker_id,
            JobQueueItem.generation_token == generation_token,
        )
        .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds), updated_at=now)
    )
    db.commit()
    return res.rowcount == 1


def complete_job(db: Session, job_id: uuid.UUID, worker_id: str, generation_token: int) -> bool:
    """Only accept completion from the current lease holder + generation token (rejects stale workers!)."""
    now = datetime.now(UTC)
    res = db.execute(
        update(JobQueueItem)
        .where(
            JobQueueItem.id == job_id,
            JobQueueItem.status == "leased",
            JobQueueItem.lease_owner == worker_id,
            JobQueueItem.generation_token == generation_token,
        )
        .values(status="completed", lease_expires_at=None, updated_at=now)
    )
    db.commit()
    return res.rowcount == 1


def fail_job(
    db: Session,
    job_id: uuid.UUID,
    worker_id: str,
    generation_token: int,
    error_message: str,
    *,
    permanent: bool = False,
) -> str:
    """Retry transient errors up to max_attempts with exponential backoff; mark permanent failures for ops/HR review."""
    now = datetime.now(UTC)
    job = db.scalar(
        select(JobQueueItem)
        .where(
            JobQueueItem.id == job_id,
            JobQueueItem.lease_owner == worker_id,
            JobQueueItem.generation_token == generation_token,
        )
        .with_for_update()
    )
    if job is None:
        db.rollback()
        return "stale_worker_rejected"
    job.last_error = (error_message or "unknown_error")[:300]
    job.lease_expires_at = None
    job.updated_at = now
    if permanent or job.attempts >= job.max_attempts:
        job.status = "failed_permanent"
    else:
        backoff = 10 * (2 ** max(0, job.attempts - 1))
        job.status = "queued"
        job.available_at = now + timedelta(seconds=backoff)
    db.commit()
    return job.status
