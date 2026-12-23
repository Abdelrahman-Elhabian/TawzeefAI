"""SQLAlchemy 2 engine and session factory for PostgreSQL 16 + pgvector."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Shared declarative base for all PostgreSQL models."""


class AuditImmutableError(RuntimeError):
    """Raised when attempting to update or delete an append-only audit_log row."""


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine(database_url: str | None = None) -> Engine:
    global _engine, _session_factory
    if database_url is not None:
        return create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=get_settings().db_pool_size,
            max_overflow=get_settings().db_max_overflow,
            future=True,
        )
    if _engine is None:
        cfg = get_settings()
        _engine = create_engine(
            cfg.database_url,
            pool_pre_ping=True,
            pool_size=cfg.db_pool_size,
            max_overflow=cfg.db_max_overflow,
            future=True,
        )
        _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False, future=True)
    return _engine


def SessionLocal() -> Session:  # noqa: N802
    global _session_factory
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory()


def configure_engine(database_url: str) -> Engine:
    """Rebind the global engine and session factory (used cleanly by tests / CLI)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(
        database_url,
        pool_pre_ping=True,
        future=True,
    )
    _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False, future=True)
    return _engine


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
