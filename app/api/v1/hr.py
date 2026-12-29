"""HR workspace endpoints: assigned jobs only, cursor-ranked CV scores, evidence-backed reports, audited PII reveal, and revision-locked human decisions."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, assigned_job_ids, require_roles
from app.db.models.applications import Application, CandidateProfile, CVScore, StatusHistory
from app.db.models.identity import IdentityLink, User
from app.db.models.interviews import (
    CandidateInquiry,
    Interview,
    InterviewEvidence,
    InterviewReport,
    InterviewReportOverride,
)
from app.db.models.jobs import Job
from app.db.models.ops import Notification
from app.db.session import get_db
from app.domain.status_machine import can_transition
from app.notifications.service import enqueue_notification
from app.security.audit import log_event
from app.vault.store import get_vault

router = APIRouter(prefix="/v1/hr", tags=["hr"])


class InquiryReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply_text: str = Field(min_length=2, max_length=2000)


class ReportOverrideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_key: str = Field(min_length=1, max_length=100)
    override_score: float = Field(ge=0.0, le=100.0)
    reason: str = Field(min_length=5, max_length=1000)


class PIIRevealIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: str = Field(min_length=5, max_length=500)


class HRDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["clarify", "hold", "accept", "reject"]
    target_status: str | None = Field(default=None, max_length=32)
    reason: str = Field(min_length=5, max_length=2000)
    expected_application_version: int = Field(ge=1)
    expected_report_version: int | None = Field(default=None, ge=1)


def _require_assigned_job(db: Session, ctx: AuthContext, job_id: str) -> Job:
    if job_id not in set(assigned_job_ids(db, ctx.user.id)):
        log_event(
            db,
            action="access_denied",
            entity="job",
            entity_id=job_id,
            actor=ctx.user,
            details={"reason": "not_assigned_job"},
        )
        raise HTTPException(status_code=404, detail="job_not_found")
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return job


def _require_assigned_application(db: Session, ctx: AuthContext, application_id: uuid.UUID) -> Application:
    app = db.get(Application, application_id)
    if app is None or app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="application_not_found")
    if app.job_id not in set(assigned_job_ids(db, ctx.user.id)):
        log_event(
            db,
            action="access_denied",
            entity="application",
            entity_id=str(application_id),
            actor=ctx.user,
            details={"reason": "not_assigned_job"},
        )
        raise HTTPException(status_code=404, detail="application_not_found")
    return app


def _encode_cursor(score: float, created_at: datetime, app_id: uuid.UUID) -> str:
    raw = json.dumps({"s": score, "t": created_at.isoformat(), "id": str(app_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[float, datetime, uuid.UUID]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
        return float(data["s"]), datetime.fromisoformat(data["t"]), uuid.UUID(data["id"])
    except Exception as exc:
        raise HTTPException(status_code=422, detail="invalid_cursor") from exc


@router.get("/dashboard")
def hr_dashboard(
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    job_ids = assigned_job_ids(db, ctx.user.id)
    if not job_ids:
        return {
            "assigned_jobs": [],
            "application_funnel": {},
            "interview_counts": {},
            "pending_inquiries": 0,
            "avg_cv_score": None,
            "unread_notifications": 0,
        }

    app_rows = db.execute(
        select(Application.status, func.count(Application.id))
        .where(Application.job_id.in_(job_ids), Application.deleted_at.is_(None))
        .group_by(Application.status)
    ).all()
    funnel = {str(status): int(cnt) for status, cnt in app_rows}

    int_rows = db.execute(
        select(Interview.status, func.count(Interview.id))
        .join(Application, Application.id == Interview.application_id)
        .where(Application.job_id.in_(job_ids), Application.deleted_at.is_(None))
        .group_by(Interview.status)
    ).all()
    interview_counts = {str(status): int(cnt) for status, cnt in int_rows}

    pending_inquiries = int(
        db.scalar(
            select(func.count(CandidateInquiry.id))
            .join(Application, Application.id == CandidateInquiry.application_id)
            .where(
                Application.job_id.in_(job_ids),
                Application.deleted_at.is_(None),
                CandidateInquiry.answer_status == "escalated_to_hr",
            )
        )
        or 0
    )

    avg_cv = db.scalar(
        select(func.avg(CVScore.total))
        .join(Application, Application.id == CVScore.application_id)
        .where(
            Application.job_id.in_(job_ids),
            Application.deleted_at.is_(None),
            CVScore.is_current.is_(True),
        )
    )
    unread_notifs = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.recipient_user_id == ctx.user.id,
                Notification.read_at.is_(None),
            )
        )
        or 0
    )
    return {
        "assigned_jobs": job_ids,
        "application_funnel": funnel,
        "interview_counts": interview_counts,
        "pending_inquiries": pending_inquiries,
        "avg_cv_score": round(float(avg_cv), 2) if avg_cv is not None else None,
        "unread_notifications": unread_notifs,
    }


@router.get("/jobs/{job_id}/ranking")
def job_ranking(
    job_id: str,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    status: str | None = None,
):
    """Cursor-paginated ranking reading stored CVScore rows only (never rescores on GET)."""
    _require_assigned_job(db, ctx, job_id)

    stmt = (
        select(Application, CVScore, CandidateProfile)
        .join(
            CVScore,
            (CVScore.application_id == Application.id) & (CVScore.is_current.is_(True)),
        )
        .outerjoin(CandidateProfile, CandidateProfile.application_id == Application.id)
        .where(Application.job_id == job_id, Application.deleted_at.is_(None))
    )
    if status:
        stmt = stmt.where(Application.status == status)
    if cursor:
        c_score, c_time, c_id = _decode_cursor(cursor)
        stmt = stmt.where(
            (CVScore.total < c_score)
            | ((CVScore.total == c_score) & (Application.created_at < c_time))
            | (
                (CVScore.total == c_score)
                & (Application.created_at == c_time)
                & (Application.id < c_id)
            )
        )
    stmt = stmt.order_by(CVScore.total.desc(), Application.created_at.desc(), Application.id.desc()).limit(limit + 1)
    rows = db.execute(stmt).all()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    app_ids = [app.id for app, _, _ in page_rows]

    interview_scores: dict[uuid.UUID, dict] = {}
    if app_ids:
        rep_rows = db.scalars(
            select(InterviewReport).where(
                InterviewReport.application_id.in_(app_ids),
                InterviewReport.is_current.is_(True),
            )
        ).all()
        for rep in rep_rows:
            interview_scores[rep.application_id] = {
                "report_id": str(rep.id),
                "report_version": rep.report_version,
                "status": rep.status,
                "total_score": rep.total_score,
                "coverage_complete": rep.coverage_complete,
            }

    items = []
    for app, score, profile in page_rows:
        items.append(
            {
                "application_id": str(app.id),
                "job_id": app.job_id,
                "status": app.status,
                "version": app.version,
                "created_at": app.created_at.isoformat(),
                "parse_status": profile.parse_status if profile else "pending",
                "masked_profile": profile.masked_json if profile else None,
                "cv_flags": score.flags or [],
                # Strict separation: CV score vs Interview score never blended silently
                "cv_score": {
                    "total": score.total,
                    "route": score.route,
                    "config_version": score.config_version,
                    "rubric_hash": score.rubric_hash,
                },
                "interview_score": interview_scores.get(app.id),
            }
        )

    next_cursor = None
    if has_more and page_rows:
        last_app, last_score, _ = page_rows[-1]
        next_cursor = _encode_cursor(last_score.total, last_app.created_at, last_app.id)

    return {"job_id": job_id, "items": items, "next_cursor": next_cursor, "has_more": has_more}


@router.get("/applications/{application_id}")
def get_masked_application_review(
    application_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Masked screening view + separated CV/Interview scores + clickable verbatim evidence spans."""
    app = _require_assigned_application(db, ctx, application_id)
    profile = db.get(CandidateProfile, app.id)
    cv_score = db.scalar(
        select(CVScore).where(CVScore.application_id == app.id, CVScore.is_current.is_(True))
    )
    interview = db.scalar(
        select(Interview)
        .where(Interview.application_id == app.id)
        .order_by(Interview.attempt_number.desc())
    )
    report = None
    evidence_items: list[dict] = []
    overrides: list[dict] = []
    inquiries: list[dict] = []

    if interview is not None:
        report = db.scalar(
            select(InterviewReport)
            .where(InterviewReport.interview_id == interview.id, InterviewReport.is_current.is_(True))
            .order_by(InterviewReport.report_version.desc())
        )
        if report is not None:
            ev_rows = db.scalars(
                select(InterviewEvidence).where(
                    InterviewEvidence.interview_id == interview.id,
                    InterviewEvidence.report_version == report.report_version,
                )
            ).all()
            evidence_items = [
                {
                    "evidence_id": str(ev.id),
                    "turn_id": str(ev.turn_id),
                    "skill_key": ev.skill_key,
                    "anchor_key": ev.anchor_key,
                    "anchor_met": ev.anchor_met,
                    "quote_text": ev.quote_text,
                    "char_start": ev.char_start,
                    "char_end": ev.char_end,
                    "verified_verbatim": ev.verified_verbatim,
                    "extractor_model": ev.extractor_model,
                    "used_llm": ev.used_llm,
                }
                for ev in ev_rows
            ]
            ov_rows = db.scalars(
                select(InterviewReportOverride)
                .where(InterviewReportOverride.report_id == report.id)
                .order_by(InterviewReportOverride.created_at.desc())
            ).all()
            overrides = [
                {
                    "override_id": str(ov.id),
                    "skill_key": ov.skill_key,
                    "original_score": ov.original_score,
                    "override_score": ov.override_score,
                    "reason": ov.reason,
                    "created_at": ov.created_at.isoformat(),
                }
                for ov in ov_rows
            ]
        inq_rows = db.scalars(
            select(CandidateInquiry)
            .where(CandidateInquiry.interview_id == interview.id)
            .order_by(CandidateInquiry.created_at.asc())
        ).all()
        inquiries = [
            {
                "inquiry_id": str(i.id),
                "question_text": i.question_text,
                "answer_text": i.answer_text,
                "answer_status": i.answer_status,
                "sources": i.sources_json or [],
                "hr_reply_text": i.hr_reply_text,
                "hr_replied_at": i.hr_replied_at.isoformat() if i.hr_replied_at else None,
            }
            for i in inq_rows
        ]

    history = db.scalars(
        select(StatusHistory)
        .where(StatusHistory.entity_type == "application", StatusHistory.entity_id == app.id)
        .order_by(StatusHistory.created_at.asc())
    ).all()

    return {
        "application_id": str(app.id),
        "job_id": app.job_id,
        "job_version": app.job_version,
        "status": app.status,
        "version": app.version,
        "hr_decision": app.hr_decision,
        "masked_profile": profile.masked_json if profile else None,
        "profile_flags": profile.flags if profile else [],
        "identity_field_names": profile.identity_field_names if profile else [],
        "cv_score": (
            {
                "run_id": str(cv_score.run_id),
                "total": cv_score.total,
                "route": cv_score.route,
                "route_reasons": cv_score.route_reasons,
                "breakdown": cv_score.breakdown,
                "evidence": cv_score.evidence,
                "flags": cv_score.flags,
                "config_version": cv_score.config_version,
                "rubric_hash": cv_score.rubric_hash,
            }
            if cv_score
            else None
        ),
        "interview": (
            {
                "interview_id": str(interview.id),
                "status": interview.status,
                "attempt_number": interview.attempt_number,
                "bank_version": interview.bank_version,
                "report": (
                    {
                        "report_id": str(report.id),
                        "report_version": report.report_version,
                        "status": report.status,
                        "total_score": report.total_score,
                        "coverage_complete": report.coverage_complete,
                        "skill_scores": report.skill_scores,
                        "weights_snapshot": report.weights_snapshot,
                        "model_fingerprints": report.model_fingerprints,
                        "summary_text": report.summary_text,
                        "practical_recommendations": report.practical_recommendations,
                        "evidence_spans": evidence_items,
                        "overrides": overrides,
                    }
                    if report
                    else None
                ),
            }
            if interview
            else None
        ),
        "inquiries": inquiries,
        "status_history": [
            {
                "old_status": h.old_status,
                "new_status": h.new_status,
                "actor_role": h.actor_role,
                "note": h.note,
                "created_at": h.created_at.isoformat(),
            }
            for h in history
        ],
    }


@router.post("/inquiries/{inquiry_id}/reply")
def reply_to_inquiry(
    inquiry_id: uuid.UUID,
    body: InquiryReplyIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    inquiry = db.get(CandidateInquiry, inquiry_id)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="inquiry_not_found")
    app = _require_assigned_application(db, ctx, inquiry.application_id)

    now = datetime.now(UTC)
    inquiry.hr_reply_text = body.reply_text.strip()
    inquiry.hr_replied_by = ctx.user.id
    inquiry.hr_replied_at = now
    inquiry.answer_status = "answered_by_hr"

    enqueue_notification(
        db,
        recipient_user_id=app.candidate_id,
        event_type="hr_inquiry_reply",
        dedupe_key=f"inquiry_reply:{inquiry.id}",
        title="HR answered your interview question",
        body="Sign in to TawzeefAI to view the HR response to your question.",
        entity_type="application",
        entity_id=str(app.id),
    )
    log_event(
        db,
        action="inquiry_replied",
        entity="candidate_inquiry",
        entity_id=str(inquiry.id),
        actor=ctx.user,
        details={"application_id": str(app.id)},
        commit=False,
    )
    db.commit()
    return {
        "inquiry_id": str(inquiry.id),
        "answer_status": inquiry.answer_status,
        "hr_replied_at": now.isoformat(),
    }


@router.post("/reports/{report_id}/overrides", status_code=201)
def create_report_override(
    report_id: uuid.UUID,
    body: ReportOverrideIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    report = db.get(InterviewReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="report_not_found")
    app = _require_assigned_application(db, ctx, report.application_id)

    original_score = None
    for s in report.skill_scores or []:
        if s.get("skill_key") == body.skill_key:
            original_score = s.get("score")
            break

    override = InterviewReportOverride(
        report_id=report.id,
        hr_user_id=ctx.user.id,
        skill_key=body.skill_key,
        original_score=original_score,
        override_score=body.override_score,
        reason=body.reason.strip(),
    )
    db.add(override)
    db.flush()
    log_event(
        db,
        action="interview_report_overridden",
        entity="interview_report",
        entity_id=str(report.id),
        actor=ctx.user,
        purpose=body.reason.strip()[:120],
        details={
            "application_id": str(app.id),
            "skill_key": body.skill_key,
            "original_score": original_score,
            "override_score": body.override_score,
        },
        commit=False,
    )
    db.commit()
    return {
        "override_id": str(override.id),
        "report_id": str(report.id),
        "skill_key": override.skill_key,
        "original_score": original_score,
        "override_score": override.override_score,
    }


@router.post("/applications/{application_id}/pii-reveal")
def reveal_candidate_pii(
    application_id: uuid.UUID,
    body: PIIRevealIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Purpose-bound audited PII reveal via IdentityLink + EncryptedVault."""
    app = _require_assigned_application(db, ctx, application_id)
    purpose = body.purpose.strip()
    link = db.get(IdentityLink, app.id)
    candidate = db.get(User, link.candidate_id) if link is not None else db.get(User, app.candidate_id)
    profile = db.get(CandidateProfile, app.id)

    parsed_pii: dict = {}
    if profile is not None and profile.pii_vault_ref:
        try:
            parsed_pii = get_vault().get_json(profile.pii_vault_ref, aad=f"pii:{app.id}".encode())
        except (FileNotFoundError, ValueError):
            parsed_pii = {"error": "pii_blob_unavailable"}

    # Always write immutable audit entry BEFORE returning decrypted PII
    log_event(
        db,
        action="pii_revealed",
        entity="application",
        entity_id=str(app.id),
        actor=ctx.user,
        purpose=purpose[:128],
        details={"job_id": app.job_id, "has_vault_pii": bool(profile and profile.pii_vault_ref)},
        commit=True,
    )
    return {
        "application_id": str(app.id),
        "purpose_logged": purpose,
        "account_identity": (
            {
                "full_name": candidate.full_name,
                "email": candidate.email,
                "pseudonym": candidate.pseudonym,
            }
            if candidate is not None
            else None
        ),
        "cv_identity": parsed_pii,
    }


@router.post("/applications/{application_id}/decision")
def record_hr_decision(
    application_id: uuid.UUID,
    body: HRDecisionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Revision-locked human HR decision (clarify | hold | accept | reject). Zero auto-reject."""
    app = db.scalar(
        select(Application)
        .where(Application.id == application_id, Application.deleted_at.is_(None))
        .with_for_update()
    )
    if app is None:
        raise HTTPException(status_code=404, detail="application_not_found")
    if app.job_id not in set(assigned_job_ids(db, ctx.user.id)):
        log_event(
            db,
            action="access_denied",
            entity="application",
            entity_id=str(application_id),
            actor=ctx.user,
            details={"reason": "not_assigned_job"},
        )
        raise HTTPException(status_code=404, detail="application_not_found")

    if app.version != body.expected_application_version:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "stale_application_revision",
                "expected": body.expected_application_version,
                "current": app.version,
            },
        )

    latest_attempt = db.scalar(select(Interview).where(Interview.application_id == app.id)
                               .order_by(Interview.attempt_number.desc()).limit(1))
    latest_report = db.scalar(
        select(InterviewReport)
        .where(InterviewReport.application_id == app.id, InterviewReport.is_current.is_(True),
               InterviewReport.interview_id == (latest_attempt.id if latest_attempt else None))
        .order_by(InterviewReport.report_version.desc())
    )
    if body.action in ("accept", "reject") and (
        latest_attempt or app.status in ("interview", "interviewed", "offer") or body.target_status in ("offer", "hired")
    ):
        if (not latest_attempt or latest_attempt.status != "completed" or not latest_report
                or latest_report.status != "complete" or not latest_report.coverage_complete
                or latest_report.total_score is None or body.expected_report_version is None):
            raise HTTPException(status_code=409, detail="complete_current_report_required")
    if body.expected_report_version is not None:
        current_rep_ver = latest_report.report_version if latest_report is not None else 0
        if current_rep_ver != body.expected_report_version:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "stale_report_revision",
                    "expected": body.expected_report_version,
                    "current": current_rep_ver,
                },
            )

    reason = body.reason.strip()
    old_status = app.status

    if body.action == "clarify":
        new_status = "clarification"
    elif body.action == "reject":
        new_status = "rejected"
    elif body.action == "accept":
        if body.target_status:
            new_status = body.target_status
        else:
            new_status = "offer" if old_status == "interviewed" else "shortlisted"
    else:  # hold
        new_status = old_status

    if new_status != old_status:
        ok, msg = can_transition(old_status, new_status, ctx.user.role, reason=reason)
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        app.status = new_status

    now = datetime.now(UTC)
    app.version += 1
    app.hr_decision = {
        "action": body.action,
        "status": new_status,
        "reason": reason,
        "decided_by_pseudonym": ctx.user.pseudonym,
        "decided_at": now.isoformat(),
        "report_version": latest_report.report_version if latest_report else None,
    }
    db.add(
        StatusHistory(
            entity_type="application",
            entity_id=app.id,
            old_status=old_status,
            new_status=new_status,
            actor_id=ctx.user.id,
            actor_role=ctx.user.role,
            note=f"[{body.action}] {reason}",
        )
    )
    enqueue_notification(
        db,
        recipient_user_id=app.candidate_id,
        event_type=f"application_decision_{body.action}",
        dedupe_key=f"decision:{app.id}:v{app.version}",
        title="Application status updated",
        body="Sign in to TawzeefAI to review the latest update on your application.",
        entity_type="application",
        entity_id=str(app.id),
    )
    log_event(
        db,
        action=f"hr_decision_{body.action}",
        entity="application",
        entity_id=str(app.id),
        actor=ctx.user,
        purpose=reason[:128],
        details={
            "old_status": old_status,
            "new_status": new_status,
            "new_version": app.version,
            "report_version": latest_report.report_version if latest_report else None,
        },
        commit=False,
    )
    db.commit()
    return {
        "application_id": str(app.id),
        "action": body.action,
        "old_status": old_status,
        "new_status": new_status,
        "version": app.version,
        "hr_decision": app.hr_decision,
    }


@router.get("/notifications")
def list_hr_notifications(
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
):
    rows = db.scalars(
        select(Notification)
        .where(Notification.recipient_user_id == ctx.user.id)
        .order_by(Notification.created_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "id": str(n.id),
            "event_type": n.event_type,
            "title": n.title,
            "body": n.body,
            "entity_type": n.entity_type,
            "entity_id": n.entity_id,
            "read_at": n.read_at.isoformat() if n.read_at else None,
            "created_at": n.created_at.isoformat(),
        }
        for n in rows
    ]
