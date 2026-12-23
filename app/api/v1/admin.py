"""Admin operations router: users/roles/job assignments, TOTP setup, queue/health diagnostics, RAG rebuild, evaluation viewer, retention overview.

Separation of duties: admin has ZERO access to HR hiring decisions, raw candidate CVs/PII, or interview reports.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, require_roles
from app.config import PROJECT_ROOT, get_settings
from app.db.models.identity import HRJobAssignment, User
from app.db.models.jobs import Job
from app.db.models.ops import DeletionLedger, JobQueueItem, OutboxMessage
from app.db.session import get_db
from app.domain.retention import (
    AUDIT_LOG_RETENTION_DAYS,
    BACKUP_RETENTION_DAYS,
    CV_AND_IDENTITY_RETENTION_DAYS,
    TRANSCRIPT_AND_REPORT_RETENTION_DAYS,
)
from app.security.audit import log_event
from app.security.passwords import hash_password
from app.security.sessions import revoke_all_user_sessions
from app.security.totp import (
    build_provisioning_uri,
    generate_recovery_codes,
    generate_totp_secret,
    store_totp_secret,
    verify_totp_with_replay_guard,
)
from app.vault.store import get_vault
from app.worker.queue import enqueue_job
from app.worker.runner import current_ram_gb

router = APIRouter(prefix="/v1/admin", tags=["admin"])

_ALLOWED_ROLES = Literal["candidate", "employee", "hr", "admin", "auditor"]


class AdminUserCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=200)
    password: str = Field(min_length=10, max_length=128)
    role: _ALLOWED_ROLES


class AdminUserRoleUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: _ALLOWED_ROLES | None = None
    is_active: bool | None = None


class AssignmentCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hr_user_id: uuid.UUID
    job_id: str = Field(min_length=1, max_length=64)


class RecoveryCodesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    totp_code: str = Field(min_length=6, max_length=12)


@router.get("/users")
def list_users(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
    role: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    stmt = select(User).order_by(User.created_at.desc()).limit(limit)
    if role:
        stmt = stmt.where(User.role == role)
    users = db.scalars(stmt).all()
    assign_rows = db.execute(select(HRJobAssignment.hr_user_id, HRJobAssignment.job_id)).all()
    by_user: dict[uuid.UUID, list[str]] = {}
    for uid, jid in assign_rows:
        by_user.setdefault(uid, []).append(jid)
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "full_name": u.full_name,
            "role": u.role,
            "pseudonym": u.pseudonym,
            "is_active": u.is_active,
            "totp_enabled": u.totp_enabled,
            "assigned_job_ids": sorted(by_user.get(u.id, [])),
            "created_at": u.created_at.isoformat(),
        }
        for u in users
    ]


@router.post("/users", status_code=201)
def create_user(
    body: AdminUserCreateIn,
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    email_norm = str(body.email).strip().lower()
    if db.scalar(select(User.id).where(User.email == email_norm)) is not None:
        raise HTTPException(status_code=409, detail="email_already_exists")
    user = User(
        email=email_norm,
        full_name=body.full_name.strip(),
        hashed_password=hash_password(body.password),
        role=body.role,
    )
    db.add(user)
    db.flush()
    log_event(
        db,
        action="admin_user_created",
        entity="user",
        entity_id=str(user.id),
        actor=ctx.user,
        details={"role": user.role, "pseudonym": user.pseudonym},
        commit=False,
    )
    db.commit()
    return {"id": str(user.id), "email": user.email, "role": user.role, "pseudonym": user.pseudonym}


@router.patch("/users/{user_id}/role")
def update_user_role_or_status(
    user_id: uuid.UUID,
    body: AdminUserRoleUpdateIn,
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user_not_found")
    # Strict separation of duties: an admin cannot grant themselves the HR hiring role alone.
    if user.id == ctx.user.id and body.role == "hr":
        raise HTTPException(status_code=403, detail="self_hr_grant_forbidden")

    changed = False
    details: dict = {}
    if body.role is not None and body.role != user.role:
        details["old_role"] = user.role
        details["new_role"] = body.role
        user.role = body.role
        changed = True
    if body.is_active is not None and body.is_active != user.is_active:
        details["is_active"] = body.is_active
        user.is_active = body.is_active
        changed = True

    if changed:
        revoke_all_user_sessions(db, user.id)
        log_event(
            db,
            action="admin_user_updated",
            entity="user",
            entity_id=str(user.id),
            actor=ctx.user,
            details=details,
            commit=False,
        )
        db.commit()
    return {"id": str(user.id), "role": user.role, "is_active": user.is_active, "changed": changed}


@router.get("/assignments")
def list_assignments(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    rows = db.execute(
        select(HRJobAssignment.hr_user_id, HRJobAssignment.job_id, HRJobAssignment.assigned_at, User.pseudonym)
        .join(User, User.id == HRJobAssignment.hr_user_id)
        .order_by(HRJobAssignment.job_id.asc())
    ).all()
    return [
        {
            "hr_user_id": str(uid),
            "hr_pseudonym": pseudo,
            "job_id": jid,
            "assigned_at": ts.isoformat(),
        }
        for uid, jid, ts, pseudo in rows
    ]


@router.post("/assignments", status_code=201)
def assign_hr_to_job(
    body: AssignmentCreateIn,
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    if body.hr_user_id == ctx.user.id:
        raise HTTPException(status_code=403, detail="self_hr_assignment_forbidden")
    user = db.get(User, body.hr_user_id)
    if user is None or user.role != "hr":
        raise HTTPException(status_code=422, detail="target_user_must_be_hr")
    job = db.get(Job, body.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    exists = db.get(HRJobAssignment, (body.hr_user_id, body.job_id))
    if exists is not None:
        return {"hr_user_id": str(body.hr_user_id), "job_id": body.job_id, "created": False}
    db.add(HRJobAssignment(hr_user_id=body.hr_user_id, job_id=body.job_id))
    log_event(
        db,
        action="hr_job_assigned",
        entity="hr_job_assignment",
        entity_id=f"{body.hr_user_id}:{body.job_id}",
        actor=ctx.user,
        details={"job_id": body.job_id, "hr_pseudonym": user.pseudonym},
        commit=False,
    )
    db.commit()
    return {"hr_user_id": str(body.hr_user_id), "job_id": body.job_id, "created": True}


@router.delete("/assignments/{hr_user_id}/{job_id}")
def remove_hr_assignment(
    hr_user_id: uuid.UUID,
    job_id: str,
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    res = db.execute(
        delete(HRJobAssignment).where(
            HRJobAssignment.hr_user_id == hr_user_id,
            HRJobAssignment.job_id == job_id,
        )
    )
    if res.rowcount == 0:
        raise HTTPException(status_code=404, detail="assignment_not_found")
    log_event(
        db,
        action="hr_job_unassigned",
        entity="hr_job_assignment",
        entity_id=f"{hr_user_id}:{job_id}",
        actor=ctx.user,
        details={"job_id": job_id},
        commit=False,
    )
    db.commit()
    return {"removed": True, "hr_user_id": str(hr_user_id), "job_id": job_id}


@router.post("/mfa/setup")
def admin_mfa_setup(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    if ctx.user.totp_enabled and not ctx.session.mfa_verified:
        raise HTTPException(status_code=403, detail="mfa_verification_required")
    vault = get_vault()
    secret = generate_totp_secret()
    store_totp_secret(ctx.user, secret, vault)
    ctx.user.totp_last_step = None
    log_event(db, action="admin_mfa_setup_initiated", entity="user", entity_id=str(ctx.user.id), actor=ctx.user, commit=False)
    db.commit()
    return {
        "secret": secret,
        "provisioning_uri": build_provisioning_uri(secret, ctx.user.email),
    }


@router.post("/mfa/recovery-codes")
def admin_regenerate_recovery_codes(
    body: RecoveryCodesIn,
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    vault = get_vault()
    if not ctx.user.totp_enabled or not verify_totp_with_replay_guard(db, ctx.user, body.totp_code, vault):
        raise HTTPException(status_code=400, detail="invalid_totp_code")
    codes = generate_recovery_codes(db, ctx.user, count=8)
    log_event(db, action="admin_recovery_codes_regenerated", entity="user", entity_id=str(ctx.user.id), actor=ctx.user, commit=False)
    db.commit()
    return {"recovery_codes": codes, "count": len(codes)}


@router.get("/ops/queue")
def queue_diagnostics(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    now = datetime.now(UTC)
    by_status = {
        str(st): int(cnt)
        for st, cnt in db.execute(select(JobQueueItem.status, func.count(JobQueueItem.id)).group_by(JobQueueItem.status)).all()
    }
    by_type = {
        f"{jt}:{st}": int(cnt)
        for jt, st, cnt in db.execute(
            select(JobQueueItem.job_type, JobQueueItem.status, func.count(JobQueueItem.id)).group_by(
                JobQueueItem.job_type, JobQueueItem.status
            )
        ).all()
    }
    expired_leases = int(
        db.scalar(
            select(func.count(JobQueueItem.id)).where(
                JobQueueItem.status == "leased",
                JobQueueItem.lease_expires_at < now,
            )
        )
        or 0
    )
    failures = db.scalars(
        select(JobQueueItem)
        .where(JobQueueItem.status.in_(("failed", "dead_letter")))
        .order_by(JobQueueItem.updated_at.desc())
        .limit(25)
    ).all()
    return {
        "counts_by_status": by_status,
        "counts_by_type_status": by_type,
        "expired_leases": expired_leases,
        "recent_failures": [
            {
                "id": str(f.id),
                "job_type": f.job_type,
                "status": f.status,
                "attempts": f.attempts,
                "max_attempts": f.max_attempts,
                "last_error": (f.last_error or "")[:200],
                "updated_at": f.updated_at.isoformat(),
            }
            for f in failures
        ],
    }


@router.get("/ops/health")
def system_health_diagnostics(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    cfg = get_settings()
    outbox_counts = {
        str(st): int(cnt)
        for st, cnt in db.execute(select(OutboxMessage.status, func.count(OutboxMessage.id)).group_by(OutboxMessage.status)).all()
    }
    return {
        "app_env": cfg.app_env,
        "ai_mode": cfg.ai_mode,
        "embedding_provider": cfg.embedding_provider,
        "stt_provider": cfg.stt_provider,
        "tts_provider": cfg.tts_provider,
        "cookie_secure": cfg.cookie_secure,
        "require_mfa_for_staff": cfg.require_mfa_for_staff,
        "enable_docs": cfg.enable_docs,
        "smtp_enabled": cfg.smtp_enabled,
        "memory": {
            "current_ram_gb": round(current_ram_gb(), 3),
            "soft_limit_gb": cfg.local_ram_soft_limit_gb,
            "hard_limit_gb": cfg.local_ram_hard_limit_gb,
        },
        "outbox_counts": outbox_counts,
    }


@router.post("/rag/rebuild", status_code=202)
def rebuild_rag_index(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Non-blocking RAG index rebuild enqueued on the durable PostgreSQL job queue."""
    queued = enqueue_job(db, "rag_index", {"requested_by_pseudonym": ctx.user.pseudonym}, commit=False)
    log_event(
        db,
        action="rag_rebuild_enqueued",
        entity="job_queue",
        entity_id=str(queued.id),
        actor=ctx.user,
        commit=False,
    )
    db.commit()
    return {"queued": True, "job_id": str(queued.id), "job_type": queued.job_type, "status": queued.status}


@router.get("/evaluation/results")
def view_evaluation_results(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
):
    """Read-only viewer for evaluation/results/*.json preserving date, model, and synthetic disclaimers."""
    results_dir = PROJECT_ROOT / "evaluation" / "results"
    if not results_dir.is_dir():
        return {"results_dir_present": False, "count": 0, "items": []}
    items = []
    for path in sorted(results_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            items.append({"file": path.name, "error": "unreadable_json"})
            continue
        items.append(
            {
                "file": path.name,
                "date": payload.get("date") or payload.get("timestamp"),
                "model": payload.get("model") or payload.get("model_id"),
                "synthetic": payload.get("synthetic", True),
                "disclaimer": payload.get("disclaimer", "Synthetic benchmark results; not production hiring validity."),
                "data": payload,
            }
        )
    return {"results_dir_present": True, "count": len(items), "items": items}


@router.get("/retention/summary")
def retention_overview(
    ctx: Annotated[AuthContext, Depends(require_roles("admin"))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    rows = db.scalars(select(DeletionLedger).order_by(DeletionLedger.deleted_at.desc()).limit(limit)).all()
    total_erased = int(db.scalar(select(func.count(DeletionLedger.id))) or 0)
    return {
        "policy_days": {
            "cv_and_identity": CV_AND_IDENTITY_RETENTION_DAYS,
            "transcript_and_report": TRANSCRIPT_AND_REPORT_RETENTION_DAYS,
            "audit_log": AUDIT_LOG_RETENTION_DAYS,
            "backup": BACKUP_RETENTION_DAYS,
        },
        "total_ledger_entries": total_erased,
        "recent_entries": [
            {
                "id": r.id,
                "entity_type": r.entity_type,
                "entity_ref_hash": r.entity_ref_hash,
                "reason": r.reason,
                "deleted_at": r.deleted_at.isoformat(),
            }
            for r in rows
        ],
    }
