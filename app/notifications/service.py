"""Internal HR inbox + transactional outbox dispatcher (+ optional zero-PII SMTP disabled by default)."""

from __future__ import annotations

import smtplib
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.ops import Notification, OutboxMessage


def enqueue_notification(
    db: Session,
    *,
    recipient_user_id: uuid.UUID,
    event_type: str,
    dedupe_key: str,
    title: str,
    body: str,
    entity_type: str = "",
    entity_id: str | None = None,
    mirror_smtp: bool = False,
) -> None:
    """Write internal inbox notification and transactional outbox event inside caller's transaction (zero PII in email!)."""
    existing = db.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key))
    if existing is None:
        db.add(
            Notification(
                recipient_user_id=recipient_user_id,
                event_type=event_type,
                dedupe_key=dedupe_key,
                title=title[:255],
                body=body,
                entity_type=entity_type,
                entity_id=entity_id,
            )
        )
    outbox_key = f"outbox:{dedupe_key}"
    if db.scalar(select(OutboxMessage.id).where(OutboxMessage.dedupe_key == outbox_key)) is None:
        db.add(
            OutboxMessage(
                dedupe_key=outbox_key,
                channel="smtp" if mirror_smtp else "internal",
                event_type=event_type,
                recipient_ref=str(recipient_user_id),
                payload={"entity_type": entity_type, "entity_id": entity_id, "event_type": event_type},
                status="pending",
            )
        )


def _send_zero_pii_smtp(recipient_email: str, event_type: str) -> None:
    cfg = get_settings()
    if not cfg.smtp_enabled or not cfg.smtp_host:
        raise RuntimeError("smtp_disabled")
    msg = EmailMessage()
    msg["Subject"] = f"TawzeefAI notification: {event_type}"
    msg["From"] = cfg.smtp_from
    msg["To"] = recipient_email
    # Hard privacy guarantee: NEVER include candidate name, score, or answer text in email!
    msg.set_content(
        "You have a new update inside TawzeefAI. Sign in to the internal HR portal to view details.\n"
        f"Event type: {event_type}\n"
    )
    with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=15) as smtp:
        smtp.starttls()
        if cfg.smtp_user and cfg.smtp_password:
            smtp.login(cfg.smtp_user, cfg.smtp_password)
        smtp.send_message(msg)


def dispatch_outbox_batch(db: Session, *, limit: int = 20) -> dict[str, int]:
    """Process pending outbox entries with retry/backoff and dead-lettering."""
    now = datetime.now(UTC)
    cfg = get_settings()
    rows = db.scalars(
        select(OutboxMessage)
        .where(OutboxMessage.status.in_(("pending", "failed_retryable")), OutboxMessage.next_attempt_at <= now)
        .order_by(OutboxMessage.created_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    stats = {"sent": 0, "retried": 0, "dead_letter": 0}
    for row in rows:
        row.attempts += 1
        try:
            if row.channel == "internal" or not cfg.smtp_enabled:
                row.status = "sent"
                row.sent_at = now
                stats["sent"] += 1
            else:
                from app.db.models.identity import User

                user = db.get(User, uuid.UUID(row.recipient_ref))
                if user is None:
                    raise ValueError("recipient_not_found")
                _send_zero_pii_smtp(user.email, row.event_type)
                row.status = "sent"
                row.sent_at = now
                stats["sent"] += 1
        except Exception as exc:
            row.last_error = type(exc).__name__
            if row.attempts >= 3:
                row.status = "dead_letter"
                stats["dead_letter"] += 1
            else:
                row.status = "failed_retryable"
                row.next_attempt_at = now + timedelta(seconds=15 * (2 ** (row.attempts - 1)))
                stats["retried"] += 1
    db.commit()
    return stats
