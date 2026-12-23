"""HR Question Bank Studio router (bilingual CRUD, lifecycle draft->review->published->retired, coverage meter)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, assigned_job_ids, require_roles
from app.db.models.interviews import Interview
from app.db.models.jobs import Job, JobSkill, QuestionBankItem
from app.db.session import get_db
from app.domain.question_bank import BankCandidateQuestion, can_transition_question, validate_job_bank_coverage
from app.security.audit import log_event

router = APIRouter(prefix="/v1/bank", tags=["question_bank"])


class AnchorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=2, max_length=64)
    label_en: str = Field(min_length=3, max_length=255)
    label_ar: str = Field(min_length=3, max_length=255)
    keywords: list[str] = Field(default_factory=list)


class QuestionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=3, max_length=64)
    job_id: str
    domain: str = "general"
    level: str = "mid"
    skill_key: str
    difficulty: str = "medium"
    kind: str = "primary"
    parent_question_id: str | None = None
    missing_anchor_key: str | None = None
    text_en: str = Field(min_length=8)
    text_ar: str = Field(min_length=8)
    rubric_anchors: list[AnchorIn] = Field(default_factory=list)


class LifecycleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lifecycle: str
    reason: str | None = None
    major_flaw: bool = False


def _ensure_hr_job(ctx: AuthContext, db: Session, job_id: str) -> None:
    if job_id not in set(assigned_job_ids(db, ctx.user.id)):
        raise HTTPException(status_code=403, detail="job_not_assigned")


@router.get("/{job_id}")
def list_bank(
    job_id: str,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    _ensure_hr_job(ctx, db, job_id)
    items = db.scalars(
        select(QuestionBankItem).where(QuestionBankItem.job_id == job_id).order_by(QuestionBankItem.skill_key, QuestionBankItem.code, QuestionBankItem.version.desc())
    ).all()
    return [
        {
            "id": str(i.id),
            "code": i.code,
            "job_id": i.job_id,
            "skill_key": i.skill_key,
            "kind": i.kind,
            "difficulty": i.difficulty,
            "lifecycle": i.lifecycle,
            "version": i.version,
            "missing_anchor_key": i.missing_anchor_key,
            "text_en": i.text_en,
            "text_ar": i.text_ar,
            "rubric_anchors": i.rubric_anchors_json,
            "effective_from": i.effective_from.isoformat() if i.effective_from else None,
            "retired_reason": i.retired_reason,
        }
        for i in items
    ]


@router.get("/{job_id}/coverage")
def bank_coverage(
    job_id: str,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    _ensure_hr_job(ctx, db, job_id)
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    skills = list(db.scalars(select(JobSkill.skill_key).where(JobSkill.job_id == job_id).order_by(JobSkill.sort_order)).all())
    items = db.scalars(select(QuestionBankItem).where(QuestionBankItem.job_id == job_id)).all()
    ok, errors = validate_job_bank_coverage(
        skills,
        [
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
        ],
        min_primary_per_skill=job.min_skill_coverage,
    )
    per_skill = {
        sk: {
            "published_primary": sum(1 for i in items if i.skill_key == sk and i.kind == "primary" and i.lifecycle == "published"),
            "published_followup": sum(1 for i in items if i.skill_key == sk and i.kind == "followup" and i.lifecycle == "published"),
            "published_alternative": sum(1 for i in items if i.skill_key == sk and i.kind == "alternative" and i.lifecycle == "published"),
            "draft_or_review": sum(1 for i in items if i.skill_key == sk and i.lifecycle in ("draft", "review")),
        }
        for sk in skills
    }
    return {"job_id": job_id, "ready_to_activate": ok, "errors": errors, "skills": per_skill}


@router.post("", status_code=201)
def create_question(
    body: QuestionCreateIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    _ensure_hr_job(ctx, db, body.job_id)
    if body.kind == "primary" and len(body.rubric_anchors) != 4:
        raise HTTPException(status_code=422, detail="primary questions require exactly 4 scoring anchors")
    prev_vers = db.scalars(
        select(QuestionBankItem.version).where(QuestionBankItem.job_id == body.job_id, QuestionBankItem.code == body.code)
    ).all()
    item = QuestionBankItem(
        code=body.code,
        job_id=body.job_id,
        domain=body.domain,
        level=body.level,
        skill_key=body.skill_key,
        difficulty=body.difficulty,
        kind=body.kind,
        parent_question_id=uuid.UUID(body.parent_question_id) if body.parent_question_id else None,
        missing_anchor_key=body.missing_anchor_key,
        text_en=body.text_en,
        text_ar=body.text_ar,
        rubric_anchors_json=[a.model_dump() for a in body.rubric_anchors],
        version=max(prev_vers, default=0) + 1,
        lifecycle="draft",
    )
    db.add(item)
    log_event(db, action="bank_question_created", entity="question_bank", entity_id=body.code, actor=ctx.user, commit=False)
    db.commit()
    db.refresh(item)
    return {"id": str(item.id), "code": item.code, "version": item.version, "lifecycle": item.lifecycle}


@router.patch("/{question_id}/lifecycle")
def transition_question(
    question_id: uuid.UUID,
    body: LifecycleIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    item = db.get(QuestionBankItem, question_id)
    if item is None:
        raise HTTPException(status_code=404, detail="question_not_found")
    _ensure_hr_job(ctx, db, item.job_id)
    ok, msg = can_transition_question(item.lifecycle, body.lifecycle)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    if body.lifecycle == "published" and item.kind == "primary" and len(item.rubric_anchors_json or []) != 4:
        raise HTTPException(status_code=422, detail="cannot publish primary question without 4 anchors")
    item.lifecycle = body.lifecycle
    if body.lifecycle == "published":
        item.effective_from = datetime.now(UTC)
        item.approved_by = ctx.user.id
    suspended = 0
    if body.lifecycle == "retired":
        item.retired_reason = body.reason or "retired_by_hr"
        if body.major_flaw:
            from app.db.models.applications import StatusHistory

            # Suspend any active sessions pinned to this retired flawed question!
            active_sessions = db.scalars(select(Interview).where(Interview.status.in_(("scheduled", "ready", "in_progress", "paused")))).all()
            qid_str = str(item.id)
            for s in active_sessions:
                if any(step.get("primary_id") == qid_str for step in (s.question_plan_json or [])):
                    old_status = s.status
                    s.status = "interrupted"
                    s.version += 1
                    db.add(
                        StatusHistory(
                            entity_type="interview",
                            entity_id=s.id,
                            old_status=old_status,
                            new_status="interrupted",
                            actor_id=ctx.user.id,
                            actor_role=ctx.user.role,
                            note=f"pinned question {item.code} retired (major flaw)",
                        )
                    )
                    suspended += 1
    log_event(
        db,
        action="bank_question_lifecycle",
        entity="question_bank",
        entity_id=str(item.id),
        actor=ctx.user,
        details={"lifecycle": body.lifecycle, "major_flaw": body.major_flaw, "suspended_sessions": suspended},
        commit=False,
    )
    db.commit()
    return {"id": str(item.id), "lifecycle": item.lifecycle, "suspended_sessions": suspended}
