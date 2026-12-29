"""Candidate applications router: create (consent+idempotency), async CV upload (202), manual fallback, withdraw, public timeline."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, get_accessible_application, require_roles
from app.config import get_settings
from app.db.models.applications import Application, CandidateProfile, StatusHistory
from app.db.models.identity import ConsentRecord
from app.db.models.jobs import Job
from app.db.session import get_db
from app.domain.retention import entity_ref_hash
from app.domain.status_machine import can_transition
from app.ingest.mask import mask_pii
from app.ingest.rule_parser import parse_cv_rules
from app.ingest.validate import read_limited_stream, validate_file
from app.schemas.contracts import Education, Experience, FileValidationError, ParsedCV
from app.security.audit import log_event
from app.security.idempotency import (
    IdempotencyConflict,
    hash_request_payload,
    lookup_idempotency,
    save_idempotency,
)
from app.vault.store import get_vault
from app.worker.queue import enqueue_job

router = APIRouter(prefix="/v1/applications", tags=["applications"])


class ApplicationCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    consent_cv_processing: bool = Field(default=False)
    notice_version: str = Field(default="1.0", max_length=32)


class ManualCVIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: list[str] = Field(default_factory=list, max_length=100)
    experience_years: float = Field(default=0.0, ge=0, le=50)
    job_title: str = Field(default="", max_length=120)
    summary: str = Field(min_length=20, max_length=8000)
    degree: str = Field(default="", max_length=80)
    field: str = Field(default="", max_length=120)
    projects: list[str] = Field(default_factory=list, max_length=20)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^\w.\- ]", "_", Path(name or "cv").name)[:120] or "cv"


@router.post("", status_code=201)
def create_application(
    body: ApplicationCreateIn,
    response: Response,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    if not body.consent_cv_processing:
        raise HTTPException(status_code=422, detail="explicit_cv_consent_required")

    req_hash = hash_request_payload(body.model_dump())
    if idempotency_key:
        try:
            cached = lookup_idempotency(db, f"app_create:{ctx.user.id}", idempotency_key, req_hash)
            if cached is not None:
                response.status_code = cached[0]
                return cached[1]
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    job = db.get(Job, body.job_id)
    if job is None or job.status != "active":
        raise HTTPException(status_code=404, detail="active_job_not_found")

    dup = db.scalar(
        select(Application.id).where(
            Application.candidate_id == ctx.user.id,
            Application.job_id == body.job_id,
            Application.status != "withdrawn",
            Application.deleted_at.is_(None),
        )
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="already_applied_to_job")

    app = Application(candidate_id=ctx.user.id, job_id=job.job_id, job_version=job.version, status="applied")
    db.add(app)
    db.flush()
    from app.db.models.identity import IdentityLink

    db.add(IdentityLink(application_id=app.id, candidate_id=ctx.user.id))
    db.add(
        ConsentRecord(
            user_id=ctx.user.id,
            application_id=app.id,
            notice_version=body.notice_version,
            consent_type="cv_processing",
            granted=True,
        )
    )
    db.add(
        StatusHistory(
            entity_type="application",
            entity_id=app.id,
            old_status=None,
            new_status="applied",
            actor_id=ctx.user.id,
            actor_role=ctx.user.role,
            note="application created with consent",
        )
    )
    result = {"id": str(app.id), "job_id": app.job_id, "status": app.status, "version": app.version}
    if idempotency_key:
        save_idempotency(db, scope=f"app_create:{ctx.user.id}", actor_id=ctx.user.id, key=idempotency_key, request_hash=req_hash, response_status=201, response_body=result)
    log_event(db, action="application_created", entity="application", entity_id=str(app.id), actor=ctx.user, details={"job_id": app.job_id}, commit=False)
    db.commit()
    return result


@router.get("/mine")
def my_applications(
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    apps = db.scalars(
        select(Application).where(Application.candidate_id == ctx.user.id, Application.deleted_at.is_(None)).order_by(Application.created_at.desc())
    ).all()
    return [
        {
            "id": str(a.id),
            "job_id": a.job_id,
            "status": a.status,
            "version": a.version,
            "cv_filename": a.cv_filename,
            "hr_decision": a.hr_decision,
            "hr_decision_reason": a.hr_decision_reason if a.hr_decision == "rejected" else None,
            "created_at": a.created_at.isoformat(),
        }
        for a in apps
    ]


@router.get("/{application_id}")
def get_application(app: Annotated[Application, Depends(get_accessible_application)]):
    return {
        "id": str(app.id),
        "job_id": app.job_id,
        "status": app.status,
        "version": app.version,
        "cv_filename": app.cv_filename,
        "hr_decision": app.hr_decision,
        "created_at": app.created_at.isoformat(),
    }


@router.get("/{application_id}/status")
def application_timeline(
    app: Annotated[Application, Depends(get_accessible_application)],
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    rows = db.scalars(
        select(StatusHistory).where(StatusHistory.entity_type == "application", StatusHistory.entity_id == app.id).order_by(StatusHistory.created_at.asc())
    ).all()
    is_hr = ctx.user.role == "hr"
    return {
        "application_id": str(app.id),
        "status": app.status,
        "history": [
            {
                "status": r.new_status,
                "created_at": r.created_at.isoformat(),
                "actor_role": r.actor_role,
                # Candidates NEVER see private internal HR notes!
                "note": r.note if is_hr else "",
            }
            for r in rows
        ],
    }


@router.put("/{application_id}/cv", status_code=202)
def upload_cv(
    application_id: uuid.UUID,
    file: UploadFile,
    request: Request,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    app = get_accessible_application(application_id, ctx, db)
    db.refresh(app, with_for_update=True)
    if app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="application_not_found")
    if app.status not in ("applied", "parse_failed", "cv_rejected"):
        raise HTTPException(status_code=409, detail=f"cannot_upload_in_status:{app.status}")

    cfg = get_settings()
    content = read_limited_stream(file.file, cfg.max_upload_bytes)
    try:
        ext, mime = validate_file(file.filename or "cv", content)
    except FileValidationError as exc:
        log_event(db, action="cv_rejected", entity="application", entity_id=str(app.id), actor=ctx.user, details={"code": exc.code})
        status_code = 413 if exc.code == "too_large" else 422
        raise HTTPException(status_code=status_code, detail={"code": exc.code, "message": exc.message}) from exc

    vault = get_vault()
    obj = vault.put_bytes("cvs", content, aad=f"cv:{app.id}".encode())
    app.cv_filename = _safe_filename(file.filename or f"cv.{ext}")
    app.cv_sha256 = hashlib.sha256(content).hexdigest()
    app.cv_vault_ref = obj.blob_ref
    app.cv_vault_key_id = obj.key_id
    app.cv_size_bytes = obj.byte_size
    app.cv_mime_type = mime
    db.add(StatusHistory(entity_type="application", entity_id=app.id, old_status=app.status,
                         new_status="uploading", actor_id=ctx.user.id, actor_role="candidate", note="CV queued"))
    app.status = "uploading"
    app.version += 1

    # Enqueue background screening job (NO LLM calls inside HTTP request!)
    queued = enqueue_job(db, "screen_cv", {"application_id": str(app.id), "version": app.version}, commit=False)
    log_event(
        db,
        action="cv_uploaded_queued",
        entity="application",
        entity_id=str(app.id),
        actor=ctx.user,
        details={"sha256_prefix": app.cv_sha256[:12], "bytes": obj.byte_size, "job_queue_id": str(queued.id)},
        commit=False,
    )
    db.commit()
    return {"application_id": str(app.id), "status": app.status, "job_id": str(queued.id), "queued": True}


@router.post("/{application_id}/cv/manual", status_code=202)
def manual_cv_entry(
    application_id: uuid.UUID,
    body: ManualCVIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Accessible manual fallback when a candidate cannot upload a valid text PDF/DOCX."""
    app = get_accessible_application(application_id, ctx, db)
    db.refresh(app, with_for_update=True)
    if app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="application_not_found")
    if app.status not in ("applied", "parse_failed", "cv_rejected"):
        raise HTTPException(status_code=409, detail=f"cannot_submit_in_status:{app.status}")

    raw_text = f"Skills: {', '.join(body.skills)}\n{body.job_title}\n{body.summary}\nProjects:\n" + "\n".join(f"• {p}" for p in body.projects)
    parsed = parse_cv_rules(raw_text)
    parsed.skills = list(dict.fromkeys([*body.skills, *parsed.skills]))
    if body.job_title or body.experience_years:
        parsed.experience = [Experience(title=body.job_title or "Role", years=body.experience_years, bullets=[body.summary])]
    if body.degree or body.field:
        parsed.education = [Education(degree=body.degree, field=body.field)]
    parsed.projects = list(body.projects)
    masked = mask_pii(parsed)

    profile = db.get(CandidateProfile, app.id) or CandidateProfile(application_id=app.id)
    profile.parse_status = "parsed"
    profile.masked_json = masked.model_dump(mode="json")
    profile.flags = list(parsed.flags)
    profile.identity_field_names = []
    profile.parser_used_llm = False
    profile.parser_model = "manual_entry"
    db.add(profile)
    app.cv_vault_ref = None
    app.status = "parsed"
    app.version += 1
    db.add(StatusHistory(entity_type="application", entity_id=app.id, old_status="applied", new_status="parsed", actor_id=ctx.user.id, actor_role=ctx.user.role, note="manual CV entry"))
    queued = enqueue_job(db, "screen_cv", {"application_id": str(app.id), "version": app.version}, commit=False)
    log_event(db, action="manual_cv_queued", entity="application", entity_id=str(app.id), actor=ctx.user, details={"job_queue_id": str(queued.id)}, commit=False)
    db.commit()
    return {"application_id": str(app.id), "status": app.status, "parse_status": "parsed", "job_id": str(queued.id), "queued": True}


@router.post("/{application_id}/withdraw")
def withdraw_application(
    application_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    from app.db.models.ops import DeletionLedger

    app = get_accessible_application(application_id, ctx, db)
    db.refresh(app, with_for_update=True)
    if app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="application_not_found")
    ok, msg = can_transition(app.status, "withdrawn", ctx.user.role)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    old = app.status
    app.status = "withdrawn"
    app.withdrawn_at = datetime.now(UTC)
    app.version += 1
    db.add(StatusHistory(entity_type="application", entity_id=app.id, old_status=old, new_status="withdrawn", actor_id=ctx.user.id, actor_role=ctx.user.role, note="explicit candidate withdrawal"))
    db.add(
        DeletionLedger(
            entity_type="application",
            entity_ref_hash=entity_ref_hash("application", str(app.id), get_settings().session_pepper),
            reason="candidate_withdrawn",
        )
    )
    log_event(db, action="application_withdrawn", entity="application", entity_id=str(app.id), actor=ctx.user, commit=False)
    db.commit()
    return {"application_id": str(app.id), "status": app.status}
