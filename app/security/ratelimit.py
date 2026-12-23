"""Atomic PostgreSQL-backed rate limiter shared across workers and restarts."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models.ops import RateLimitBucket


class PostgresRateLimiter:
    """Sliding-window rate limiter with progressive backoff stored in rate_limit_buckets."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 300):
        self.max_attempts = max(1, max_attempts)
        self.window_seconds = max(1, window_seconds)

    def _ensure_bucket(self, db: Session, key: str, now: datetime) -> RateLimitBucket:
        stmt = (
            insert(RateLimitBucket)
            .values(bucket_key=key, attempts=0, window_started_at=now, blocked_until=None, updated_at=now)
            .on_conflict_do_nothing(index_elements=["bucket_key"])
        )
        db.execute(stmt)
        bucket = db.scalar(
            select(RateLimitBucket).where(RateLimitBucket.bucket_key == key).with_for_update()
        )
        assert bucket is not None
        return bucket

    def retry_after(self, db: Session, key: str, *, now: datetime | None = None) -> int:
        current = now or datetime.now(UTC)
        bucket = db.get(RateLimitBucket, key)
        if bucket is None:
            return 0
        if bucket.blocked_until is not None:
            blocked = bucket.blocked_until if bucket.blocked_until.tzinfo else bucket.blocked_until.replace(tzinfo=UTC)
            if current < blocked:
                return max(1, math.ceil((blocked - current).total_seconds()))
        return 0

    def record_failure(self, db: Session, key: str, *, now: datetime | None = None) -> int:
        """Atomically increment failures; return retry_after seconds when throttled."""
        current = now or datetime.now(UTC)
        bucket = self._ensure_bucket(db, key, current)
        ws = bucket.window_started_at if bucket.window_started_at.tzinfo else bucket.window_started_at.replace(tzinfo=UTC)
        if (current - ws).total_seconds() >= self.window_seconds:
            bucket.attempts = 1
            bucket.window_started_at = current
            bucket.blocked_until = None
        else:
            bucket.attempts += 1

        retry = 0
        if bucket.attempts >= self.max_attempts:
            overflow = bucket.attempts - self.max_attempts
            # Progressive backoff: 15s, 30s, 60s, ..., capped at window_seconds
            delay = min(self.window_seconds, 15 * (2 ** min(overflow, 5)))
            bucket.blocked_until = current + timedelta(seconds=delay)
            retry = int(delay)
        bucket.updated_at = current
        db.commit()
        return retry

    def reset(self, db: Session, key: str) -> None:
        db.execute(delete(RateLimitBucket).where(RateLimitBucket.bucket_key == key))
        db.commit()
