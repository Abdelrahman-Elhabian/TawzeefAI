"""Interview scheduling slots, sessions, single-use WS tickets, confirmed turns, inquiries, evidence, reports, overrides, and TTS cache."""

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
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base, utcnow


class InterviewSlot(Base):
    __tablename__ = "interview_slots"
    __table_args__ = (
        CheckConstraint("end_at > start_at", name="ck_interview_slots_time_range"),
        UniqueConstraint("job_id", "start_at", "end_at", "interviewer_label", name="uq_interview_slots_unique"),
        Index("ix_interview_slots_open", "job_id", "start_at", "booked_application_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interviewer_label: Mapped[str] = mapped_column(String(160), nullable=False, default="TawzeefAI + HR Panel")
    booked_application_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="SET NULL"), nullable=True
    )
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class Interview(Base):
    __tablename__ = "interviews"
    __table_args__ = (
        UniqueConstraint("application_id", "attempt_number", name="uq_interviews_app_attempt"),
        UniqueConstraint("slot_id", name="uq_interviews_slot_id"),
        CheckConstraint(
            "status IN ("
            "'scheduled','ready','in_progress','paused','disconnected','interrupted',"
            "'completed','cancelled','withdrawn','needs_reschedule')",
            name="ck_interviews_status",
        ),
        CheckConstraint("mode IN ('voice', 'text', 'mixed')", name="ck_interviews_mode"),
        CheckConstraint("preferred_lang IN ('ar', 'en', 'mixed')", name="ck_interviews_lang"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interview_slots.id", ondelete="SET NULL"), nullable=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled", index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="mixed")
    preferred_lang: Mapped[str] = mapped_column(String(16), nullable=False, default="mixed")
    bank_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rubric_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    plan_seed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    question_plan_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    current_step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pending_followup_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("question_bank.id", ondelete="SET NULL"), nullable=True
    )
    active_turn_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Single-seat lease fencing
    seat_lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    seat_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    seat_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seat_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    turns: Mapped[list[InterviewTurn]] = relationship(back_populates="interview", cascade="all, delete-orphan")
    reports: Mapped[list[InterviewReport]] = relationship(back_populates="interview", cascade="all, delete-orphan")
    inquiries: Mapped[list[CandidateInquiry]] = relationship(
        back_populates="interview", cascade="all, delete-orphan"
    )


class WSTicket(Base):
    """Single-use short-lived WebSocket ticket passed in the FIRST WS message only."""

    __tablename__ = "ws_tickets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ticket_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    seat_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class InterviewTurn(Base):
    __tablename__ = "interview_turns"
    __table_args__ = (
        UniqueConstraint("interview_id", "turn_seq", "revision_number", name="uq_interview_turns_seq_rev"),
        Index("ix_interview_turns_skill", "interview_id", "skill_key", "speaker"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    turn_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    replaces_turn_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interview_turns.id", ondelete="SET NULL"), nullable=True
    )
    speaker: Mapped[str] = mapped_column(String(32), nullable=False)
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("question_bank.id", ondelete="SET NULL"), nullable=True
    )
    question_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    question_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    skill_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_followup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_side_thread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    modality: Mapped[str] = mapped_column(String(16), nullable=False, default="text")
    lang_detected: Mapped[str] = mapped_column(String(16), nullable=False, default="mixed")
    confirmed_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    audio_wiped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    interview: Mapped[Interview] = relationship(back_populates="turns")


class CandidateInquiry(Base):
    __tablename__ = "candidate_inquiries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_status: Mapped[str] = mapped_column(String(32), nullable=False, default="escalated_to_hr")
    sources_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    hr_reply_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    hr_replied_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    hr_replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    interview: Mapped[Interview] = relationship(back_populates="inquiries")


class InterviewEvidence(Base):
    __tablename__ = "interview_evidence"
    __table_args__ = (
        Index("ix_interview_evidence_report", "interview_id", "report_version", "skill_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    report_version: Mapped[int] = mapped_column(Integer, nullable=False)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interview_turns.id", ondelete="CASCADE"), nullable=False
    )
    skill_key: Mapped[str] = mapped_column(String(100), nullable=False)
    anchor_key: Mapped[str] = mapped_column(String(100), nullable=False)
    anchor_met: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quote_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    char_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verified_verbatim: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extractor_model: Mapped[str] = mapped_column(String(128), nullable=False, default="deterministic_rules")
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False, default="interview_eval_v1")
    used_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class InterviewReport(Base):
    __tablename__ = "interview_reports"
    __table_args__ = (
        UniqueConstraint("interview_id", "report_version", name="uq_interview_reports_version"),
        Index("ix_interview_reports_current", "interview_id", "is_current"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    interview_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    report_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interview_reports.id", ondelete="SET NULL"), nullable=True
    )
    invalidated_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    bank_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rubric_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    weights_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    model_fingerprints: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    skill_scores: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    total_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    practical_recommendations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    interview: Mapped[Interview] = relationship(back_populates="reports")


class InterviewReportOverride(Base):
    """Human HR override ledger (REVOKE INSERT, UPDATE, DELETE from worker_role in roles_init.sql)."""

    __tablename__ = "interview_report_overrides"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interview_reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    hr_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    skill_key: Mapped[str] = mapped_column(String(100), nullable=False)
    original_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    override_score: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TTSCacheEntry(Base):
    """Approved-prompt-only TTS cache index (referenced by worker_role grants in roles_init.sql)."""

    __tablename__ = "tts_cache_entries"

    cache_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False, index=True
    )
    lang: Mapped[str] = mapped_column(String(16), nullable=False)
    voice: Mapped[str] = mapped_column(String(64), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    text_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
