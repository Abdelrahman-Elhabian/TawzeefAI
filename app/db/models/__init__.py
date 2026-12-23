"""SQLAlchemy 2.0 ORM models package for TawzeefAI v1.0 (PostgreSQL 16 + pgvector).

Importing this package registers all tables on `Base.metadata` for Alembic migrations.
"""

from app.db.models.applications import (
    AgentRun,
    Application,
    CandidateProfile,
    CVScore,
    StatusHistory,
)
from app.db.models.identity import (
    ConsentRecord,
    HRJobAssignment,
    IdentityLink,
    SessionRecord,
    TotpRecoveryCode,
    User,
)
from app.db.models.interviews import (
    CandidateInquiry,
    Interview,
    InterviewEvidence,
    InterviewReport,
    InterviewReportOverride,
    InterviewSlot,
    InterviewTurn,
    TTSCacheEntry,
    WSTicket,
)
from app.db.models.jobs import Job, JobSkill, QuestionBankItem
from app.db.models.knowledge import EMBED_DIM, KnowledgeChunk, KnowledgeDocument
from app.db.models.ops import (
    AuditCheckpoint,
    AuditLog,
    DeletionLedger,
    IdempotencyKey,
    JobQueueItem,
    Notification,
    OutboxMessage,
    RateLimitBucket,
)
from app.db.session import Base

__all__ = [
    "Base",
    "EMBED_DIM",
    # identity
    "User",
    "SessionRecord",
    "TotpRecoveryCode",
    "HRJobAssignment",
    "ConsentRecord",
    "IdentityLink",
    # jobs
    "Job",
    "JobSkill",
    "QuestionBankItem",
    # applications
    "Application",
    "CandidateProfile",
    "CVScore",
    "AgentRun",
    "StatusHistory",
    # interviews
    "InterviewSlot",
    "Interview",
    "WSTicket",
    "InterviewTurn",
    "CandidateInquiry",
    "InterviewEvidence",
    "InterviewReport",
    "InterviewReportOverride",
    "TTSCacheEntry",
    # knowledge
    "KnowledgeDocument",
    "KnowledgeChunk",
    # ops
    "AuditLog",
    "AuditCheckpoint",
    "DeletionLedger",
    "IdempotencyKey",
    "RateLimitBucket",
    "Notification",
    "OutboxMessage",
    "JobQueueItem",
]
