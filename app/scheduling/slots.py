"""Atomic conditional interview slot booking (UTC) with conflict alternatives."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.applications import Application, StatusHistory
from app.db.models.identity import User
from app.db.models.interviews import Interview, InterviewSlot
from app.db.models.ops import OutboxMessage
from app.domain.question_bank import BankCandidateQuestion, build_interview_plan
from app.domain.status_machine import can_transition
from app.security.audit import log_event


class SlotConflictError(RuntimeError):
    """Raised when a slot is taken, past, or mismatched; carries alternative available slots."""

    def __init__(self, message: str, alternatives: list[dict] | None = None):
        super().__init__(message)
        self.alternatives = alternatives or []


def find_alternative_slots(db: Session, job_id: str, *, exclude_slot_id: uuid.UUID | None = None, limit: int = 5) -> list[dict]:
    now = datetime.now(UTC)
    q = (
        select(InterviewSlot)
        .where(
            InterviewSlot.job_id == job_id,
            InterviewSlot.booked_application_id.is_(None),
            InterviewSlot.start_at > now,
        )
        .order_by(InterviewSlot.start_at.asc())
        .limit(limit)
    )
    if exclude_slot_id is not None:
        q = q.where(InterviewSlot.id != exclude_slot_id)
    return [
        {
            "id": str(s.id),
            "job_id": s.job_id,
            "start_at": s.start_at.isoformat(),
            "end_at": s.end_at.isoformat(),
            "interviewer_label": s.interviewer_label,
        }
        for s in db.scalars(q).all()
    ]


def _load_bank_for_planning(db: Session, job_id: str) -> tuple[list[str], list[BankCandidateQuestion], int]:
    from app.db.models.jobs import JobSkill, QuestionBankItem

    skills = db.scalars(
        select(JobSkill.skill_key).where(JobSkill.job_id == job_id).order_by(JobSkill.sort_order.asc())
    ).all()
    items = db.scalars(
        select(QuestionBankItem).where(
            QuestionBankItem.job_id == job_id,
            QuestionBankItem.lifecycle == "published",
        )
    ).all()
    max_ver = max((i.version for i in items), default=1)
    candidates = [
        BankCandidateQuestion(
            id=str(i.id),
            code=i.code,
            skill_key=i.skill_key,
            kind=i.kind,
            lifecycle=i.lifecycle,
            version=i.version,
            difficulty=i.difficulty,
            missing_anchor_key=i.missing_anchor_key,
            anchor_keys=tuple(a["key"] for a in (i.rubric_anchors_json or [])),
            parent_question_id=str(i.parent_question_id) if i.parent_question_id else None,
        )
        for i in items
    ]
    return list(skills), candidates, max_ver


def book_slot_atomically(
    db: Session,
    *,
    slot_id: uuid.UUID,
    application_id: uuid.UUID,
    actor: User,
    preferred_lang: str = "mixed",
    mode: str = "mixed",
) -> tuple[InterviewSlot, Interview]:
    """Conditionally claim a slot (`WHERE booked_application_id IS NULL`) and create a pinned interview session."""
    app = db.scalar(select(Application).where(Application.id == application_id).with_for_update().execution_options(populate_existing=True))
    if app is None or app.deleted_at is not None:
        raise ValueError("application not found")
    if app.candidate_id != actor.id:
        raise PermissionError("not_owner")

    if db.scalar(select(Interview.id).where(
        Interview.application_id == app.id,
        Interview.status.not_in(("needs_reschedule", "cancelled", "withdrawn")),
    ).limit(1)):
        raise SlotConflictError("application already has an interview")

    slot = db.get(InterviewSlot, slot_id)
    if slot is None or slot.job_id != app.job_id:
        raise ValueError("slot not found for this job")

    now = datetime.now(UTC)
    start_at = slot.start_at if slot.start_at.tzinfo else slot.start_at.replace(tzinfo=UTC)
    if start_at <= now:
        raise SlotConflictError("slot is in the past", find_alternative_slots(db, app.job_id, exclude_slot_id=slot_id))

    if app.status not in ("shortlisted", "interview_invited", "interview"):
        allowed, msg = can_transition(app.status, "interview", "system")
        if not allowed:
            raise ValueError(msg)

    # Atomic conditional UPDATE guarantees zero double-booking across concurrent transactions!
    res = db.execute(
        update(InterviewSlot)
        .where(InterviewSlot.id == slot_id, InterviewSlot.booked_application_id.is_(None))
        .values(booked_application_id=application_id)
    )
    if res.rowcount != 1:
        db.rollback()
        alts = find_alternative_slots(db, app.job_id, exclude_slot_id=slot_id)
        raise SlotConflictError("slot was already booked", alts)

    skills, bank_items, bank_version = _load_bank_for_planning(db, app.job_id)
    seed = secrets.randbits(31)
    plan = build_interview_plan(required_skills=skills, questions=bank_items, seed=seed, max_followups_per_skill=1)

    existing_attempts = db.scalars(select(Interview.attempt_number).where(Interview.application_id == app.id)).all()
    next_attempt = max(existing_attempts, default=0) + 1

    interview = Interview(
        application_id=app.id,
        slot_id=slot.id,
        attempt_number=next_attempt,
        status="scheduled",
        mode=mode,
        preferred_lang=preferred_lang,
        bank_version=bank_version,
        rubric_version=1,
        plan_seed=seed,
        question_plan_json=plan,
    )
    db.add(interview)
    db.flush()

    if app.status != "interview":
        old_status = app.status
        app.status = "interview"
        app.version += 1
        db.add(
            StatusHistory(
                entity_type="application",
                entity_id=app.id,
                old_status=old_status,
                new_status="interview",
                actor_id=actor.id,
                actor_role="system",
                note="interview slot booked",
            )
        )

    db.add(
        OutboxMessage(
            dedupe_key=f"slot_booked:{slot.id}:{app.id}",
            channel="internal",
            event_type="interview_booked",
            recipient_ref=str(actor.id),
            payload={"application_id": str(app.id), "interview_id": str(interview.id), "start_at": start_at.isoformat()},
        )
    )
    log_event(
        db,
        action="interview_booked",
        entity="interview",
        entity_id=str(interview.id),
        actor=actor,
        details={"slot_id": str(slot.id), "bank_version": bank_version},
        commit=False,
    )
    db.commit()
    db.refresh(slot)
    db.refresh(interview)
    return slot, interview
