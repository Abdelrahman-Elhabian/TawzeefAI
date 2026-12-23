"""Public jobs listing and HR job activation (blocked without full question-bank coverage)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, assigned_job_ids, require_roles
from app.db.models.jobs import Job, JobSkill, QuestionBankItem
from app.db.session import get_db
from app.domain.question_bank import BankCandidateQuestion, validate_job_bank_coverage
from app.security.audit import log_event

router = APIRouter(prefix="/v1/jobs", tags=["jobs"])


class JobStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str


@router.get("")
def list_public_jobs(db: Annotated[Session, Depends(get_db)], include_inactive: bool = False):
    q = select(Job).order_by(Job.tier.desc(), Job.job_id.asc())
    if not include_inactive:
        q = q.where(Job.status == "active", Job.tier == "pilot")
    jobs = db.scalars(q).all()
    out = []
    for j in jobs:
        skills = db.scalars(select(JobSkill).where(JobSkill.job_id == j.job_id).order_by(JobSkill.sort_order)).all()
        out.append({
            "job_id": j.job_id,
            "title": j.title,
            "title_ar": j.title_ar,
            "tier": j.tier,
            "status": j.status,
            "version": j.version,
            "department": j.spec.get("department", ""),
            "seniority": j.spec.get("seniority", "mid"),
            "min_years": j.spec.get("min_years", 0),
            "description_text": j.spec.get("description_text", ""),
            "must_have": [s["skill"] for s in j.spec.get("must_have", [])],
            "responsibilities": j.spec.get("responsibilities", []),
            "interview_skills": [
                {"skill_key": s.skill_key, "label_en": s.label_en, "label_ar": s.label_ar, "weight": s.weight}
                for s in skills
            ],
        })
    return out


@router.get("/{job_id}")
def get_public_job(job_id: str, db: Annotated[Session, Depends(get_db)]):
    j = db.get(Job, job_id)
    if j is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    skills = db.scalars(select(JobSkill).where(JobSkill.job_id == j.job_id).order_by(JobSkill.sort_order)).all()
    return {
        "job_id": j.job_id,
        "title": j.title,
        "title_ar": j.title_ar,
        "tier": j.tier,
        "status": j.status,
        "version": j.version,
        "spec": j.spec,
        "public_faq": j.public_faq,
        "interview_skills": [
            {"skill_key": s.skill_key, "label_en": s.label_en, "label_ar": s.label_ar, "weight": s.weight}
            for s in skills
        ],
    }


@router.patch("/{job_id}/status")
def update_job_status(
    job_id: str,
    body: JobStatusUpdate,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    if job_id not in set(assigned_job_ids(db, ctx.user.id)):
        raise HTTPException(status_code=403, detail="job_not_assigned")
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    if body.status not in ("draft", "active", "paused", "archived"):
        raise HTTPException(status_code=422, detail="invalid_job_status")

    if body.status == "active":
        skills = db.scalars(select(JobSkill.skill_key).where(JobSkill.job_id == job_id)).all()
        items = db.scalars(select(QuestionBankItem).where(QuestionBankItem.job_id == job_id)).all()
        ok, errors = validate_job_bank_coverage(
            list(skills),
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
        if not ok:
            raise HTTPException(status_code=409, detail={"code": "incomplete_question_bank_coverage", "errors": errors})

    job.status = body.status
    log_event(db, action="job_status_updated", entity="job", entity_id=job_id, actor=ctx.user, details={"status": body.status}, commit=False)
    db.commit()
    return {"job_id": job_id, "status": job.status}
