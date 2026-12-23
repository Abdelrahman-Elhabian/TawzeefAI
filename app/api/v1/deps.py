"""Shared FastAPI v1 dependencies: cookie session auth, CSRF/Origin checks, RBAC, job assignment, IDOR 404 helper."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.applications import Application
from app.db.models.identity import HRJobAssignment, SessionRecord, User
from app.db.session import get_db
from app.domain.access_control import Permission, check_application_access, has_permission
from app.security.audit import log_event
from app.security.idempotency import check_origin_allowed
from app.security.sessions import validate_session, verify_csrf_token


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: SessionRecord


def client_ip(request: Request) -> str:
    cfg = get_settings()
    if cfg.trust_proxy_headers:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def get_auth(request: Request, db: Annotated[Session, Depends(get_db)]) -> AuthContext:
    cfg = get_settings()
    raw_token = request.cookies.get(cfg.cookie_name)
    if not raw_token:
        raise HTTPException(status_code=401, detail="authentication_required")
    result = validate_session(db, raw_token)
    if result is None:
        raise HTTPException(status_code=401, detail="invalid_or_expired_session")
    session_rec, user = result
    db.commit()  # persist sliding last_seen_at / idle extension

    # Enforce Origin + CSRF token on every state-changing request
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if not check_origin_allowed(origin):
            log_event(db, action="origin_rejected", entity="http", actor=user, details={"path": request.url.path})
            raise HTTPException(status_code=403, detail="origin_not_allowed")
        csrf_hdr = request.headers.get("x-csrf-token")
        if not verify_csrf_token(session_rec, csrf_hdr):
            log_event(db, action="csrf_rejected", entity="http", actor=user, details={"path": request.url.path})
            raise HTTPException(status_code=403, detail="csrf_token_invalid")

    return AuthContext(user=user, session=session_rec)


def require_roles(*allowed_roles: str):
    allowed = frozenset(allowed_roles)

    def _dep(ctx: Annotated[AuthContext, Depends(get_auth)]) -> AuthContext:
        if ctx.user.role not in allowed:
            raise HTTPException(status_code=403, detail="forbidden_role")
        return ctx

    return _dep


def require_permission(perm: Permission):
    def _dep(ctx: Annotated[AuthContext, Depends(get_auth)]) -> AuthContext:
        if not has_permission(ctx.user.role, perm):
            raise HTTPException(status_code=403, detail="forbidden_permission")
        return ctx

    return _dep


def assigned_job_ids(db: Session, hr_user_id: uuid.UUID) -> list[str]:
    return list(db.scalars(select(HRJobAssignment.job_id).where(HRJobAssignment.hr_user_id == hr_user_id)).all())


def get_accessible_application(
    application_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(get_auth)],
    db: Annotated[Session, Depends(get_db)],
) -> Application:
    """IDOR-safe loader: returns 404 (never 403!) when candidate accesses another candidate's app or HR is unassigned."""
    app = db.get(Application, application_id)
    if app is None or app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="application_not_found")
    jobs = assigned_job_ids(db, ctx.user.id) if ctx.user.role == "hr" else ()
    decision = check_application_access(
        actor_role=ctx.user.role,
        actor_id=str(ctx.user.id),
        owner_candidate_id=str(app.candidate_id),
        job_id=app.job_id,
        assigned_job_ids=jobs,
    )
    if not decision.allowed:
        log_event(
            db,
            action="access_denied",
            entity="application",
            entity_id=str(application_id),
            actor=ctx.user,
            details={"reason": decision.reason},
        )
        raise HTTPException(status_code=decision.status_code, detail="application_not_found" if decision.status_code == 404 else "forbidden")
    return app
