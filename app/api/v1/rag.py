"""Audience-scoped RAG endpoints with strict server-side isolation and 3 deterministic pre-LLM refusal gates.

Security guarantees:
- Clients can NEVER supply `audience` or `doc_types` (extra="forbid" rejects spoofing with 422).
- Scope is derived strictly server-side from the authenticated role and route:
  - candidate      -> audience="candidate_public", doc_types={"job_description", "public_faq"}
  - employee / hr  -> audience="hr_internal",      doc_types={"policy"}
  - planner (hr)   -> audience="question_bank",    doc_types={"question_bank"} (assigned job only)
- Every query passes through app.rag.answer.answer_scoped_question(), enforcing:
  1) rarest-term gate, 2) unknown-term ratio gate (>34%), 3) coverage gate (>=50%).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, assigned_job_ids, get_auth, require_roles
from app.db.session import get_db
from app.rag.answer import GroundedReply, answer_scoped_question
from app.security.audit import log_event

router = APIRouter(prefix="/v1/rag", tags=["rag"])

_CANDIDATE_DOC_TYPES = frozenset({"job_description", "public_faq"})
_POLICY_DOC_TYPES = frozenset({"policy"})
_PLANNER_DOC_TYPES = frozenset({"question_bank"})


class RagQuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=1000)
    job_id: str | None = Field(default=None, max_length=64)


class PlannerRagQuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=1000)
    job_id: str = Field(min_length=1, max_length=64)


def _format_reply(reply: GroundedReply, *, audience: str, doc_types: set[str], job_id: str | None) -> dict:
    return {
        "audience": audience,
        "doc_types": sorted(doc_types),
        "job_id": job_id,
        "found": reply.found,
        "answer": reply.answer,
        "refusal_gate": reply.refusal_gate,
        "used_llm": reply.used_llm,
        "sources": [
            {"doc": s.doc, "section": s.section, "version": s.version, "page": s.page}
            for s in reply.sources
        ],
    }


def _run_scoped_query(
    db: Session,
    ctx: AuthContext,
    *,
    question: str,
    audience: str,
    doc_types: set[str],
    job_id: str | None = None,
) -> dict:
    reply = answer_scoped_question(
        db,
        question.strip(),
        audience=audience,
        doc_types=doc_types,
        job_id=job_id,
        use_llm=True,
    )
    log_event(
        db,
        action="rag_query",
        entity="rag",
        actor=ctx.user,
        details={
            "audience": audience,
            "job_id": job_id,
            "found": reply.found,
            "refusal_gate": reply.refusal_gate,
            "used_llm": reply.used_llm,
        },
        commit=False,
    )
    db.commit()
    return _format_reply(reply, audience=audience, doc_types=doc_types, job_id=job_id)


@router.post("/ask")
def ask_role_scoped(
    body: RagQuestionIn,
    ctx: Annotated[AuthContext, Depends(get_auth)],
    db: Annotated[Session, Depends(get_db)],
):
    """Role-scoped RAG entry point: scope is locked server-side from ctx.user.role."""
    if ctx.user.role == "candidate":
        return _run_scoped_query(
            db,
            ctx,
            question=body.question,
            audience="candidate_public",
            doc_types=set(_CANDIDATE_DOC_TYPES),
            job_id=body.job_id,
        )
    if ctx.user.role in ("employee", "hr"):
        return _run_scoped_query(
            db,
            ctx,
            question=body.question,
            audience="hr_internal",
            doc_types=set(_POLICY_DOC_TYPES),
            job_id=None,
        )
    raise HTTPException(status_code=403, detail="forbidden_role")


@router.post("/public")
def ask_public_job_or_faq(
    body: RagQuestionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "employee", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Explicit candidate_public endpoint: published job descriptions + public FAQ only."""
    return _run_scoped_query(
        db,
        ctx,
        question=body.question,
        audience="candidate_public",
        doc_types=set(_CANDIDATE_DOC_TYPES),
        job_id=body.job_id,
    )


@router.post("/policy")
def ask_internal_policy(
    body: RagQuestionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("employee", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Explicit internal HR policy endpoint (blocked for candidates, admin, auditor)."""
    return _run_scoped_query(
        db,
        ctx,
        question=body.question,
        audience="hr_internal",
        doc_types=set(_POLICY_DOC_TYPES),
        job_id=None,
    )


@router.post("/question-bank")
def ask_planner_question_bank(
    body: PlannerRagQuestionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Planner-scoped question-bank lookup restricted strictly to HR's assigned jobs."""
    if body.job_id not in set(assigned_job_ids(db, ctx.user.id)):
        raise HTTPException(status_code=403, detail="job_not_assigned")
    return _run_scoped_query(
        db,
        ctx,
        question=body.question,
        audience="question_bank",
        doc_types=set(_PLANNER_DOC_TYPES),
        job_id=body.job_id,
    )
