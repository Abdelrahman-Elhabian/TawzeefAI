"""Job postings, weighted interview skills, and versioned approved question bank models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base, utcnow


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("tier IN ('pilot', 'catalogue')", name="ck_jobs_tier"),
        CheckConstraint("status IN ('draft', 'active', 'paused', 'archived')", name="ck_jobs_status"),
        CheckConstraint("min_skill_coverage >= 1", name="ck_jobs_min_skill_coverage"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    title_ar: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="pilot", index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    min_skill_coverage: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    spec: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    public_faq: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    skills: Mapped[list[JobSkill]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="JobSkill.sort_order"
    )
    question_bank: Mapped[list[QuestionBankItem]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class JobSkill(Base):
    __tablename__ = "job_skills"
    __table_args__ = (
        UniqueConstraint("job_id", "skill_key", name="uq_job_skills_job_key"),
        CheckConstraint("weight >= 0 AND weight <= 1", name="ck_job_skills_weight"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False, index=True
    )
    skill_key: Mapped[str] = mapped_column(String(100), nullable=False)
    label_en: Mapped[str] = mapped_column(String(200), nullable=False)
    label_ar: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.25)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    job: Mapped[Job] = relationship(back_populates="skills")


class QuestionBankItem(Base):
    __tablename__ = "question_bank"
    __table_args__ = (
        UniqueConstraint("job_id", "code", "version", name="uq_question_bank_job_code_version"),
        CheckConstraint(
            "kind IN ('primary', 'followup', 'alternative', 'practical_check')",
            name="ck_question_bank_kind",
        ),
        CheckConstraint(
            "lifecycle IN ('draft', 'review', 'published', 'retired')",
            name="ck_question_bank_lifecycle",
        ),
        Index("ix_question_bank_job_skill_lifecycle", "job_id", "skill_key", "lifecycle"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False, index=True
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    skill_key: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    domain: Mapped[str] = mapped_column(String(100), nullable=False, default="general")
    level: Mapped[str] = mapped_column(String(32), nullable=False, default="mid")
    difficulty: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="primary")
    lifecycle: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)

    text_en: Mapped[str] = mapped_column(Text, nullable=False)
    text_ar: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rubric_anchors_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    parent_question_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("question_bank.id", ondelete="SET NULL"), nullable=True
    )
    missing_anchor_key: Mapped[str | None] = mapped_column(String(100), nullable=True)

    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    job: Mapped[Job] = relationship(back_populates="question_bank")
