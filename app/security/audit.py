"""Append-only, PII-redacted, SHA-256 hash-chained audit writer."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.identity import User
from app.db.models.ops import AuditCheckpoint, AuditLog

PII_KEYS = frozenset({
    "name", "full_name", "email", "phone", "dob", "date_of_birth", "address",
    "governorate", "password", "hashed_password", "token", "raw_text",
    "national_id", "totp_secret", "recovery_code", "pcm16_b64", "transcript",
})

_EMAIL_RE = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")


def redact_details(value: Any, extra_sensitive_values: list[str] | None = None) -> Any:
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in PII_KEYS else redact_details(v, extra_sensitive_values))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_details(v, extra_sensitive_values) for v in value]
    if isinstance(value, str):
        cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
        for raw in extra_sensitive_values or []:
            if raw and len(raw) >= 4:
                cleaned = re.sub(re.escape(raw), "[REDACTED]", cleaned, flags=re.IGNORECASE)
        return cleaned
    return value


def _compute_row_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode()).hexdigest()


def log_event(
    db: Session,
    *,
    action: str,
    entity: str = "",
    entity_id: str | None = None,
    actor: User | None = None,
    actor_role: str | None = None,
    actor_pseudonym: str | None = None,
    purpose: str | None = None,
    details: dict[str, Any] | None = None,
    extra_sensitive_values: list[str] | None = None,
    commit: bool = True,
) -> AuditLog:
    """Append an immutable, hash-chained audit record. PII keys and email patterns are stripped."""
    prev_hash = db.scalar(select(AuditLog.row_hash).order_by(AuditLog.id.desc()).limit(1)) or ("0" * 64)
    clean_details = redact_details(details or {}, extra_sensitive_values)
    resolved_role = actor_role or (actor.role if actor else "anonymous")
    resolved_pseudo = actor_pseudonym or (actor.pseudonym if actor else resolved_role)
    resolved_eid = None if entity_id is None else str(entity_id)

    row_hash = _compute_row_hash(
        prev_hash,
        {
            "action": action,
            "actor_pseudonym": resolved_pseudo,
            "actor_role": resolved_role,
            "details": clean_details,
            "entity": entity,
            "entity_id": resolved_eid,
            "purpose": purpose,
        },
    )
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_pseudonym=resolved_pseudo,
        actor_role=resolved_role,
        action=action,
        entity=entity,
        entity_id=resolved_eid,
        purpose=purpose,
        details=clean_details,
        prev_hash=prev_hash,
        row_hash=row_hash,
    )
    db.add(entry)
    if commit:
        db.commit()
    else:
        db.flush()
    return entry


def write_checkpoint(db: Session) -> AuditCheckpoint | None:
    latest = db.scalar(select(AuditLog).order_by(AuditLog.id.desc()).limit(1))
    if latest is None:
        return None
    cp = AuditCheckpoint(last_audit_id=latest.id, chain_hash=latest.row_hash)
    db.add(cp)
    db.commit()
    return cp


def verify_audit_chain(db: Session) -> tuple[bool, int, str]:
    """Verify hash-chain integrity across all audit_log rows."""
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.asc())).all()
    prev = "0" * 64
    for row in rows:
        expected = _compute_row_hash(
            prev,
            {
                "action": row.action,
                "actor_pseudonym": row.actor_pseudonym,
                "actor_role": row.actor_role,
                "details": row.details,
                "entity": row.entity,
                "entity_id": row.entity_id,
                "purpose": row.purpose,
            },
        )
        if row.prev_hash != prev or row.row_hash != expected:
            return False, row.id, f"hash chain break at audit_log id={row.id}"
        prev = row.row_hash
    return True, len(rows), "ok"
