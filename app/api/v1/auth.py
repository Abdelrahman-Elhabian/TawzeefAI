"""Authentication, opaque __Host-session cookies, logout, CSRF, and TOTP 2FA setup/verification."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    TypeAdapter,
    ValidationError,
    WithJsonSchema,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip, get_auth
from app.config import get_settings
from app.db.models.identity import User
from app.db.session import get_db
from app.security.audit import log_event
from app.security.idempotency import check_origin_allowed
from app.security.passwords import hash_password, verify_password
from app.security.ratelimit import PostgresRateLimiter
from app.security.sessions import STAFF_ROLES, create_session, revoke_all_user_sessions, revoke_session
from app.security.totp import (
    build_provisioning_uri,
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_secret,
    store_totp_secret,
    verify_totp_with_replay_guard,
)
from app.vault.store import get_vault

router = APIRouter(prefix="/v1/auth", tags=["auth"])

_email_adapter = TypeAdapter(EmailStr)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _validate_email_address(value: str) -> str:
    normalized = value.strip().lower()
    if get_settings().app_env == "dev" and normalized.endswith("@tawzeef.local"):
        # Validate the dev-only reserved address using EmailStr with a non-reserved test domain.
        try:
            validated = _email_adapter.validate_python(normalized.removesuffix(".local") + ".example")
        except ValidationError as exc:
            raise ValueError("value is not a valid email address") from exc
        return validated.removesuffix(".example") + ".local"

    try:
        return _email_adapter.validate_python(normalized)
    except ValidationError as exc:
        raise ValueError("value is not a valid email address") from exc


EmailAddress = Annotated[
    str,
    Field(strict=True, min_length=3, max_length=254),
    AfterValidator(_validate_email_address),
    WithJsonSchema({"type": "string", "format": "email"}),
]


class RegisterIn(_Strict):
    email: EmailAddress
    password: str = Field(min_length=10, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)


class LoginIn(_Strict):
    email: EmailAddress
    password: str = Field(min_length=1, max_length=128)
    totp_code: str | None = Field(default=None, max_length=32)
    recovery_code: str | None = Field(default=None, max_length=64)


class TOTPVerifyIn(_Strict):
    code: str = Field(min_length=6, max_length=10)


def _set_session_cookie(response: Response, raw_token: str) -> None:
    cfg = get_settings()
    response.set_cookie(
        key=cfg.cookie_name,
        value=raw_token,
        httponly=True,
        secure=cfg.cookie_secure or cfg.app_env == "production",
        samesite="lax",
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    cfg = get_settings()
    response.delete_cookie(key=cfg.cookie_name, path="/")


def _limiter() -> PostgresRateLimiter:
    cfg = get_settings()
    return PostgresRateLimiter(
        max_attempts=cfg.login_rate_limit_attempts,
        window_seconds=cfg.login_rate_limit_window_seconds,
    )


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request, response: Response, db: Annotated[Session, Depends(get_db)]):
    if not check_origin_allowed(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="origin_not_allowed")
    email = body.email.lower().strip()
    existing = db.scalar(select(User.id).where(User.email == email))
    if existing is not None:
        # Generic response avoiding email enumeration
        raise HTTPException(status_code=409, detail="account_cannot_be_created")
    user = User(
        email=email,
        hashed_password=hash_password(body.password),
        full_name=body.full_name.strip(),
        role="candidate",  # Self-registration ALWAYS assigns lowest privilege 'candidate'
    )
    db.add(user)
    db.flush()
    issued = create_session(db, user, mfa_verified=False, ip_address=client_ip(request), user_agent=request.headers.get("user-agent", ""))
    log_event(db, action="user_registered", entity="user", entity_id=str(user.id), actor=user, commit=False)
    db.commit()
    _set_session_cookie(response, issued.raw_session_token)
    return {
        "user": {"id": str(user.id), "email": user.email, "full_name": user.full_name, "role": user.role, "totp_enabled": False},
        "csrf_token": issued.raw_csrf_token,
    }


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Annotated[Session, Depends(get_db)]):
    if not check_origin_allowed(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="origin_not_allowed")
    cfg = get_settings()
    email = body.email.lower().strip()
    ip = client_ip(request)
    lim = _limiter()
    email_key = f"login:email:{email}"
    ip_key = f"login:ip:{ip}"

    if cfg.app_env != "test":
        retry = max(lim.retry_after(db, email_key), lim.retry_after(db, ip_key))
        if retry > 0:
            response.headers["Retry-After"] = str(retry)
            raise HTTPException(status_code=429, detail={"code": "rate_limited", "retry_after": retry})

    user = db.scalar(select(User).where(User.email == email))
    pw_ok = user is not None and user.is_active and verify_password(body.password, user.hashed_password)
    if not pw_ok:
        retry = max(lim.record_failure(db, email_key), lim.record_failure(db, ip_key))
        log_event(db, action="login_failed", entity="auth", details={"reason": "invalid_credentials"})
        if cfg.app_env != "test" and retry > 0:
            raise HTTPException(status_code=429, detail={"code": "rate_limited", "retry_after": retry}, headers={"Retry-After": str(retry)})
        raise HTTPException(status_code=401, detail="invalid_credentials")

    assert user is not None
    mfa_ok = False
    require_mfa = (user.role in STAFF_ROLES and cfg.require_mfa_for_staff) or user.totp_enabled
    if require_mfa:
        if not user.totp_enabled:
            raise HTTPException(status_code=403, detail="mfa_enrollment_required")
        vault = get_vault()
        if body.totp_code:
            mfa_ok = verify_totp_with_replay_guard(db, user, body.totp_code, vault)
        elif body.recovery_code:
            mfa_ok = consume_recovery_code(db, user, body.recovery_code)
        if not mfa_ok:
            lim.record_failure(db, email_key)
            log_event(db, action="mfa_failed", entity="user", entity_id=str(user.id), actor=user)
            raise HTTPException(status_code=401, detail="invalid_mfa_code")

    lim.reset(db, email_key)
    lim.reset(db, ip_key)
    # Rotate prior session cookie if present
    old_raw = request.cookies.get(cfg.cookie_name)
    if old_raw:
        from app.security.sessions import validate_session

        old_res = validate_session(db, old_raw)
        if old_res:
            revoke_session(db, old_res[0].id)

    issued = create_session(db, user, mfa_verified=mfa_ok, ip_address=ip, user_agent=request.headers.get("user-agent", ""))
    log_event(db, action="login_succeeded", entity="user", entity_id=str(user.id), actor=user, details={"mfa_verified": mfa_ok}, commit=False)
    db.commit()
    _set_session_cookie(response, issued.raw_session_token)
    return {
        "user": {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role,
            "pseudonym": user.pseudonym,
            "totp_enabled": user.totp_enabled,
        },
        "csrf_token": issued.raw_csrf_token,
    }


@router.post("/logout")
def logout(response: Response, ctx: Annotated[AuthContext, Depends(get_auth)], db: Annotated[Session, Depends(get_db)]):
    revoke_session(db, ctx.session.id)
    log_event(db, action="logout", entity="user", entity_id=str(ctx.user.id), actor=ctx.user, commit=False)
    db.commit()
    _clear_session_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(ctx: Annotated[AuthContext, Depends(get_auth)]):
    return {
        "id": str(ctx.user.id),
        "email": ctx.user.email,
        "full_name": ctx.user.full_name,
        "role": ctx.user.role,
        "pseudonym": ctx.user.pseudonym,
        "totp_enabled": ctx.user.totp_enabled,
        "mfa_verified": ctx.session.mfa_verified,
    }


@router.post("/mfa/setup")
def setup_mfa(ctx: Annotated[AuthContext, Depends(get_auth)], db: Annotated[Session, Depends(get_db)]):
    if ctx.user.totp_enabled and not ctx.session.mfa_verified:
        raise HTTPException(status_code=403, detail="mfa_verification_required")
    vault = get_vault()
    secret = generate_totp_secret()
    store_totp_secret(ctx.user, secret, vault)
    ctx.user.totp_last_step = None
    log_event(db, action="mfa_setup_initiated", entity="user", entity_id=str(ctx.user.id), actor=ctx.user, commit=False)
    db.commit()
    return {
        "secret_base32": secret,
        "provisioning_uri": build_provisioning_uri(secret, ctx.user.email),
    }


@router.post("/mfa/confirm")
def confirm_mfa(
    body: TOTPVerifyIn,
    request: Request,
    response: Response,
    ctx: Annotated[AuthContext, Depends(get_auth)],
    db: Annotated[Session, Depends(get_db)],
):
    vault = get_vault()
    if not verify_totp_with_replay_guard(db, ctx.user, body.code, vault):
        raise HTTPException(status_code=400, detail="invalid_totp_code")
    ctx.user.totp_enabled = True
    recovery_codes = generate_recovery_codes(db, ctx.user, count=8)
    revoke_all_user_sessions(db, ctx.user.id)
    issued = create_session(
        db,
        ctx.user,
        mfa_verified=True,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    log_event(db, action="mfa_enabled", entity="user", entity_id=str(ctx.user.id), actor=ctx.user, commit=False)
    db.commit()
    _set_session_cookie(response, issued.raw_session_token)
    return {"totp_enabled": True, "recovery_codes": recovery_codes, "csrf_token": issued.raw_csrf_token}
