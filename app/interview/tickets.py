"""Single-use short-lived WebSocket tickets passed in the FIRST WS message (never in URL query string)."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.interviews import WSTicket
from app.security.sessions import hash_token

TICKET_TTL_SECONDS = 90


def issue_ws_ticket(
    db: Session,
    *,
    interview_id: uuid.UUID,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    seat_generation: int,
    ttl_seconds: int = TICKET_TTL_SECONDS,
) -> str:
    raw = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    db.add(
        WSTicket(
            ticket_hash=hash_token(raw),
            interview_id=interview_id,
            user_id=user_id,
            session_id=session_id,
            seat_generation=seat_generation,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
    )
    db.flush()
    return raw


def consume_ws_ticket(db: Session, raw_ticket: str, interview_id: uuid.UUID) -> WSTicket | None:
    """Atomically verify and mark ticket as consumed (prevents replay attacks)."""
    if not raw_ticket or len(raw_ticket) < 20:
        return None
    digest = hash_token(raw_ticket)
    row = db.scalar(select(WSTicket).where(WSTicket.ticket_hash == digest).with_for_update())
    if row is None or row.consumed_at is not None:
        return None
    if row.interview_id != interview_id:
        return None
    now = datetime.now(UTC)
    exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    if now >= exp:
        return None
    row.consumed_at = now
    db.flush()
    return row
