"""Idempotency-Key request hashing and replay storage + Origin/CSRF validators."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.ops import IdempotencyKey


def hash_request_payload(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_origin_allowed(origin: str | None) -> bool:
    """Reject cross-origin state changes unless explicitly allowlisted."""
    if not origin:
        return True  # Same-origin non-CORS / CLI requests without Origin header rely on CSRF token
    allowed = set(get_settings().allowed_origins_list)
    return origin.rstrip("/") in {a.rstrip("/") for a in allowed}


class IdempotencyConflict(ValueError):
    """Raised when an Idempotency-Key is reused with a different request payload."""


def lookup_idempotency(db: Session, scope: str, key: str, request_hash: str) -> tuple[int, dict] | None:
    row = db.scalar(select(IdempotencyKey).where(IdempotencyKey.scope == scope, IdempotencyKey.key == key))
    if row is None:
        return None
    if row.request_hash != request_hash:
        raise IdempotencyConflict("Idempotency-Key reused with a different request body")
    return row.response_status, row.response_body


def save_idempotency(
    db: Session,
    *,
    scope: str,
    actor_id,
    key: str,
    request_hash: str,
    response_status: int,
    response_body: dict,
    ttl_hours: int = 24,
) -> None:
    now = datetime.now(UTC)
    db.add(
        IdempotencyKey(
            scope=scope,
            actor_id=actor_id,
            key=key,
            request_hash=request_hash,
            response_status=response_status,
            response_body=response_body,
            created_at=now,
            expires_at=now + timedelta(hours=ttl_hours),
        )
    )
    db.flush()
