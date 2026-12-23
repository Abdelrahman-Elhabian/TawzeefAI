"""UTC interview slot listing, creation (assigned HR), and atomic conditional booking (candidate)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, assigned_job_ids, get_accessible_application, require_roles
from app.db.models.interviews import InterviewSlot
from app.db.session import get_db
from app.scheduling.slots import SlotConflictError, book_slot_atomically
from app.security.audit import log_event

router = APIRouter(prefix="/v1/slots", tags=["scheduling"])


class SlotCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    start_at: datetime
    end_at: datetime
    interviewer_label: str = "TawzeefAI + HR Panel"

    @model_validator(mode="after")
    def validate_times(self):
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class SlotBookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: uuid.UUID
    preferred_lang: str = "mixed"
    mode: str = "mixed"


@router.get("")
def list_free_slots(
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "employee", "hr"))],
    db: Annotated[Session, Depends(get_db)],
    job_id: str | None = None,
):
    now = datetime.now(UTC)
    q = (
        select(InterviewSlot)
        .where(InterviewSlot.booked_application_id.is_(None), InterviewSlot.start_at > now)
        .order_by(InterviewSlot.start_at.asc())
        .limit(100)
    )
    if job_id:
        q = q.where(InterviewSlot.job_id == job_id)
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


@router.post("", status_code=201)
def create_slot(
    body: SlotCreateIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    if body.job_id not in set(assigned_job_ids(db, ctx.user.id)):
        raise HTTPException(status_code=403, detail="job_not_assigned")
    start_utc = body.start_at.astimezone(UTC) if body.start_at.tzinfo else body.start_at.replace(tzinfo=UTC)
    end_utc = body.end_at.astimezone(UTC) if body.end_at.tzinfo else body.end_at.replace(tzinfo=UTC)
    slot = InterviewSlot(job_id=body.job_id, start_at=start_utc, end_at=end_utc, interviewer_label=body.interviewer_label)
    db.add(slot)
    db.flush()
    log_event(db, action="slot_created", entity="interview_slot", entity_id=str(slot.id), actor=ctx.user, details={"job_id": body.job_id}, commit=False)
    db.commit()
    return {"id": str(slot.id), "job_id": slot.job_id, "start_at": slot.start_at.isoformat(), "end_at": slot.end_at.isoformat()}


@router.post("/{slot_id}/book")
def book_slot(
    slot_id: uuid.UUID,
    body: SlotBookIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    # Ensure caller owns the application (IDOR 404 on mismatch)
    get_accessible_application(body.application_id, ctx, db)
    if body.preferred_lang not in ("ar", "en", "mixed") or body.mode not in ("voice", "text", "mixed"):
        raise HTTPException(status_code=422, detail="invalid_interview_preference")
    try:
        slot, interview = book_slot_atomically(
            db,
            slot_id=slot_id,
            application_id=body.application_id,
            actor=ctx.user,
            preferred_lang=body.preferred_lang,
            mode=body.mode,
        )
    except SlotConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "slot_unavailable", "message": str(exc), "alternatives": exc.alternatives}) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="application_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "slot_id": str(slot.id),
        "interview_id": str(interview.id),
        "status": interview.status,
        "start_at": slot.start_at.isoformat(),
        "end_at": slot.end_at.isoformat(),
        "bank_version": interview.bank_version,
    }
