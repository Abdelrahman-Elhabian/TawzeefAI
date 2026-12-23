"""Server-side opaque session management using 256-bit tokens hashed in PostgreSQL."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.identity import SessionRecord, User
from app.domain.status_machine import Role

STAFF_ROLES = frozenset({Role.hr.value, Role.admin.value, Role.auditor.value})


def _hash_with_pepper(value: str, pepper: str | None = None) -> str:
    key = (pepper or get_settings().session_pepper).encode("utf-8")
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_token(token: str) -> str:
    return _hash_with_pepper(token)


def hash_metadata(value: str) -> str:
    return _hash_with_pepper(value or "none")[:32]


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


@dataclass(frozen=True)
class IssuedSession:
    raw_session_token: str
    raw_csrf_token: str
    record: SessionRecord


def create_session(
    db: Session,
    user: User,
    *,
    mfa_verified: bool = False,
    ip_address: str = "",
    user_agent: str = "",
) -> IssuedSession:
    """Issue a fresh 256-bit session ID + CSRF token; store hashes ONLY in PostgreSQL."""
    cfg = get_settings()
    now = datetime.now(UTC)
    raw_session = secrets.token_urlsafe(32)  # 256 bits of CSPRNG entropy
    raw_csrf = secrets.token_urlsafe(32)

    if user.role in STAFF_ROLES:
        idle_expiry = now + timedelta(minutes=cfg.staff_idle_timeout_minutes)
        abs_expiry = now + timedelta(hours=cfg.staff_max_session_hours)
    else:
        idle_expiry = now + timedelta(hours=cfg.candidate_session_ttl_hours)
        abs_expiry = idle_expiry

    record = SessionRecord(
        token_hash=hash_token(raw_session),
        user_id=user.id,
        role_at_issue=user.role,
        csrf_token_hash=hash_token(raw_csrf),
        mfa_verified=mfa_verified,
        ip_hash=hash_metadata(ip_address),
        user_agent_hash=hash_metadata(user_agent),
        last_seen_at=now,
        expires_at=idle_expiry,
        absolute_expires_at=abs_expiry,
    )
    db.add(record)
    db.flush()
    return IssuedSession(raw_session_token=raw_session, raw_csrf_token=raw_csrf, record=record)


def validate_session(db: Session, raw_session_token: str) -> tuple[SessionRecord, User] | None:
    """Validate opaque cookie token, check revocation, idle timeout, absolute timeout, and role integrity."""
    if not raw_session_token or len(raw_session_token) < 20:
        return None
    token_hash = hash_token(raw_session_token)
    record = db.scalar(select(SessionRecord).where(SessionRecord.token_hash == token_hash))
    if record is None or record.revoked_at is not None:
        return None

    now = datetime.now(UTC)
    exp = record.expires_at if record.expires_at.tzinfo else record.expires_at.replace(tzinfo=UTC)
    abs_exp = (
        record.absolute_expires_at
        if record.absolute_expires_at.tzinfo
        else record.absolute_expires_at.replace(tzinfo=UTC)
    )
    if now >= exp or now >= abs_exp:
        record.revoked_at = now
        db.flush()
        return None

    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        record.revoked_at = now
        db.flush()
        return None

    # Always read role from live DB row; invalidate if role changed after session issue
    if user.role != record.role_at_issue:
        record.revoked_at = now
        db.flush()
        return None

    cfg = get_settings()
    record.last_seen_at = now
    if user.role in STAFF_ROLES:
        new_exp = min(now + timedelta(minutes=cfg.staff_idle_timeout_minutes), abs_exp)
        record.expires_at = new_exp
    db.flush()
    return record, user


def verify_csrf_token(record: SessionRecord, provided_csrf: str | None) -> bool:
    if not provided_csrf:
        return False
    return constant_time_equals(record.csrf_token_hash, hash_token(provided_csrf))


def revoke_session(db: Session, session_id) -> None:
    db.execute(
        update(SessionRecord)
        .where(SessionRecord.id == session_id, SessionRecord.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    db.flush()


def revoke_all_user_sessions(db: Session, user_id) -> int:
    result = db.execute(
        update(SessionRecord)
        .where(SessionRecord.user_id == user_id, SessionRecord.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    db.flush()
    return int(result.rowcount or 0)
