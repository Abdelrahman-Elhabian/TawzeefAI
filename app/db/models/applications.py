"""Application lifecycle, blind candidate profiles, versioned CV scores, agent runs, and status history."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base, utcnow


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'applied','uploading','cv_rejected','parsed','parse_failed','screened',"
            "'hr_review','shortlisted','interview_invited','interview','interviewed',"
            "'clarification','offer','hired','rejected','withdrawn')",
            name="ck_applications_status",
        ),
        Index("ix_applications_job_cv_sha", "job_id", "cv_sha256"),
        Index("ix_applications_candidate_job", "candidate_id", "job_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.job_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    job_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="applied", index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Encrypted CV blob pointer in Vault (raw file never stored in PostgreSQL)
    cv_vault_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cv_vault_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cv_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cv_mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cv_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cv_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # Cached latest screening summary (updated by worker_role per roles_init.sql)
    latest_cv_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    latest_score_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    # Human-only decision record (never writable by worker_role)
    hr_decision: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    profile: Mapped[CandidateProfile | None] = relationship(
        back_populates="application", uselist=False, cascade="all, delete-orphan"
    )
    scores: Mapped[list[CVScore]] = relationship(back_populates="application", cascade="all, delete-orphan")
    agent_runs: Mapped[list[AgentRun]] = relationship(back_populates="application", cascade="all, delete-orphan")


class CandidateProfile(Base):
    """3-pass PII-masked candidate profile; raw PII resides encrypted in Vault referenced by pii_vault_ref."""

    __tablename__ = "candidate_profiles"

    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True
    )
    parse_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    masked_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    pii_vault_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pii_vault_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    flags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    identity_field_names: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    parser_used_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    parser_model: Mapped[str] = mapped_column(String(128), nullable=False, default="rule_first_local")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    application: Mapped[Application] = relationship(back_populates="profile")


class CVScore(Base):
    __tablename__ = "cv_scores"
    __table_args__ = (
        Index("ix_cv_scores_app_current", "application_id", "is_current"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    config_version: Mapped[str] = mapped_column(String(64), nullable=False)
    rubric_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    total: Mapped[float] = mapped_column(Float, nullable=False)
    route: Mapped[str] = mapped_column(String(64), nullable=False)
    route_reasons: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    breakdown: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    flags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    application: Mapped[Application] = relationship(back_populates="scores")


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_runs_app_run", "application_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False, default="deterministic")
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v1")
    used_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tools_used: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    fallback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    application: Mapped[Application] = relationship(back_populates="agent_runs")


class StatusHistory(Base):
    """Immutable-intent transition ledger (guarded by trg_no_system_terminal_decision in 0001_initial_v1.py)."""

    __tablename__ = "status_history"
    __table_args__ = (
        Index("ix_status_history_entity", "entity_type", "entity_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    old_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_status: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
