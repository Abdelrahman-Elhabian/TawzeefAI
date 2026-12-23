"""Pure domain retention schedules, dispute holds, and withdrawal/deletion policy."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

CV_AND_IDENTITY_RETENTION_DAYS = 90
TRANSCRIPT_AND_REPORT_RETENTION_DAYS = 90
AUDIT_LOG_RETENTION_DAYS = 365
BACKUP_RETENTION_DAYS = 30


@dataclass(frozen=True)
class RetentionDecision:
    eligible_for_purge: bool
    reason: str
    delete_after: datetime | None


def compute_delete_after(closed_at: datetime, *, retention_days: int = CV_AND_IDENTITY_RETENTION_DAYS) -> datetime:
    base = closed_at if closed_at.tzinfo else closed_at.replace(tzinfo=UTC)
    return base + timedelta(days=retention_days)


def evaluate_application_purge(
    *,
    closed_at: datetime | None,
    dispute_hold: bool,
    withdrawn_at: datetime | None,
    now: datetime | None = None,
    retention_days: int = CV_AND_IDENTITY_RETENTION_DAYS,
) -> RetentionDecision:
    """Freeze deletion during active dispute holds; otherwise purge after retention window or explicit withdrawal."""
    current = now or datetime.now(UTC)
    if dispute_hold:
        return RetentionDecision(False, "dispute_hold_active", None)
    if withdrawn_at is not None:
        return RetentionDecision(True, "candidate_withdrawn", withdrawn_at)
    if closed_at is None:
        return RetentionDecision(False, "application_still_active", None)
    delete_after = compute_delete_after(closed_at, retention_days=retention_days)
    if current >= delete_after:
        return RetentionDecision(True, "retention_expired", delete_after)
    return RetentionDecision(False, "within_retention_window", delete_after)


def entity_ref_hash(entity_type: str, entity_id: str, pepper: str) -> str:
    """One-way hash stored in deletion_ledger so post-restore replay never retains deleted PII."""
    return hashlib.sha256(f"{entity_type}:{entity_id}:{pepper}".encode()).hexdigest()
