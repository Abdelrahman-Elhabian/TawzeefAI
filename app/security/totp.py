"""TOTP 2FA with anti-replay time-step tracking and single-use hashed recovery codes."""

from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime

import pyotp
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.identity import TotpRecoveryCode, User
from app.security.sessions import hash_token
from app.vault.store import EncryptedVault


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def build_provisioning_uri(secret: str, email: str, issuer: str = "TawzeefAI") -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=issuer)


def generate_recovery_codes(db: Session, user: User, count: int = 8) -> list[str]:
    plain_codes = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(count)]
    for code in plain_codes:
        db.add(TotpRecoveryCode(user_id=user.id, code_hash=hash_token(code)))
    db.flush()
    return plain_codes


def store_totp_secret(user: User, secret: str, vault: EncryptedVault) -> None:
    aad = f"totp:{user.id}".encode()
    user.totp_secret_enc = vault.encrypt_string_inline(secret, aad=aad)


def load_totp_secret(user: User, vault: EncryptedVault) -> str | None:
    if not user.totp_secret_enc:
        return None
    aad = f"totp:{user.id}".encode()
    return vault.decrypt_string_inline(user.totp_secret_enc, aad=aad)


def verify_totp_with_replay_guard(
    db: Session,
    user: User,
    code: str,
    vault: EncryptedVault,
    *,
    now_ts: int | None = None,
) -> bool:
    """Verify 6-digit TOTP code and reject reuse of the same or earlier 30s time step."""
    cleaned = (code or "").strip().replace(" ", "")
    if not cleaned:
        return False

    secret = load_totp_secret(user, vault)
    if not secret:
        return False

    totp = pyotp.TOTP(secret)
    ts = int(now_ts if now_ts is not None else time.time())
    current_step = ts // totp.interval

    # Allow +-1 step clock drift, rejecting any step <= last accepted step (anti-replay)
    for offset in (-1, 0, 1):
        candidate_step = current_step + offset
        if user.totp_last_step is not None and candidate_step <= user.totp_last_step:
            continue
        expected = totp.at(candidate_step * totp.interval)
        if secrets.compare_digest(expected, cleaned):
            user.totp_last_step = candidate_step
            db.flush()
            return True
    return False


def consume_recovery_code(db: Session, user: User, recovery_code: str) -> bool:
    """Single-use backup recovery code verification."""
    cleaned = (recovery_code or "").strip().lower()
    if not cleaned:
        return False
    digest = hash_token(cleaned)
    row = db.scalar(
        select(TotpRecoveryCode)
        .where(
            TotpRecoveryCode.user_id == user.id,
            TotpRecoveryCode.code_hash == digest,
            TotpRecoveryCode.used_at.is_(None),
        )
        .with_for_update()
    )
    if row is None:
        return False
    row.used_at = datetime.now(UTC)
    db.flush()
    return True
