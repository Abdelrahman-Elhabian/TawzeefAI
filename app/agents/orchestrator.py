"""Unified 6-agent screening orchestrator (zero LangGraph, DB transaction closed before any AI calls).

Hard guarantees enforced in Python:
1. Screening runs first; ANY risk flag (hidden_text, possible_injection, duplicate_cv) or mask leak halts immediately
   and sends the application to `hr_review` with NO CVScore row written.
2. No model can remove a flag or clear a leak.
3. Unanimity required for `shortlisted` (score >= 60 AND every specialist agrees).
4. `rejected` is UNREACHABLE from this orchestrator.
5. Bias Auditor receives identity field NAMES only, never values.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm.provider import LLMError, LLMRouter, get_llm
from app.db.models.applications import AgentRun, Application, CandidateProfile, CVScore, StatusHistory
from app.db.models.identity import HRJobAssignment
from app.db.models.jobs import Job
from app.db.models.ops import Notification, OutboxMessage
from app.domain.scoring_cv import SHORTLIST_THRESHOLD, score_candidate
from app.domain.status_machine import can_transition
from app.ingest.injection import detect_injection, detect_invisible_chars
from app.ingest.mask import detect_identity_leaks
from app.rag.retrieve import retrieve_scoped
from app.schemas.contracts import (
    BiasAuditOutput,
    MaskedCV,
    ParserOutput,
    PolicyCheckOutput,
    RankingOutput,
    ScoreResult,
    ScreeningOutput,
)
from app.security.audit import log_event

SUSPICIOUS_FLAGS = frozenset({"possible_injection", "hidden_text", "invisible_characters"})
REVIEW_FLAGS = SUSPICIOUS_FLAGS | frozenset({"duplicate_cv", "mask_leak"})
PROMPT_VERSION = "agents_v1"


@dataclass
class AgentExecutionRecord:
    agent_name: str
    output: dict[str, Any]
    used_llm: bool
    model_id: str
    prompt_version: str
    fallback_reason: str | None
    tools_used: list[str]
    latency_ms: int
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class ScreeningContext:
    application_id: uuid.UUID
    job_id: str
    job_spec: dict[str, Any]
    masked_dict: dict[str, Any]
    profile_flags: list[str]
    identity_field_names: list[str]
    mask_leak_fields: list[str]
    policy_excerpts: list[dict[str, Any]]
    expected_app_version: int


@dataclass
class ScreeningOutcome:
    route: str  # 'shortlisted' | 'hr_review'
    reasons: list[str]
    halted: bool
    score: ScoreResult | None
    agent_records: list[AgentExecutionRecord] = field(default_factory=list)


def _run_llm_or_fallback(
    llm: LLMRouter | None,
    *,
    agent_name: str,
    system: str,
    user: str,
    schema,
    tools_used: list[str],
    fallback_fn,
) -> AgentExecutionRecord:
    t0 = time.monotonic()
    router = llm or get_llm()
    try:
        parsed, meta = router.complete_json(system, user, schema, max_tokens=500, prompt_version=PROMPT_VERSION)
        return AgentExecutionRecord(
            agent_name=agent_name,
            output=parsed.model_dump(mode="json"),
            used_llm=meta.used_llm,
            model_id=meta.model_id,
            prompt_version=meta.prompt_version,
            fallback_reason=None,
            tools_used=tools_used,
            latency_ms=meta.latency_ms,
            tokens_in=meta.tokens_in,
            tokens_out=meta.tokens_out,
        )
    except (LLMError, ValueError) as exc:
        fb = fallback_fn()
        return AgentExecutionRecord(
            agent_name=agent_name,
            output=fb.model_dump(mode="json"),
            used_llm=False,
            model_id="deterministic_rules",
            prompt_version=PROMPT_VERSION,
            fallback_reason=str(exc)[:120],
            tools_used=tools_used,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )


def load_screening_context(db: Session, application_id: uuid.UUID, identity_values_for_leak_check: dict | None = None) -> ScreeningContext:
    """Phase 1 (short DB read): load masked profile, job spec, flags, and policy excerpts; caller closes tx before AI!"""
    app = db.get(Application, application_id)
    if app is None:
        raise ValueError("application not found")
    if app.status != "parsed":
        raise ValueError(f"screening expects status 'parsed', got '{app.status}'")
    profile = db.get(CandidateProfile, application_id)
    if profile is None or profile.masked_json is None:
        raise ValueError("masked profile missing")
    job = db.get(Job, app.job_id)
    if job is None:
        raise ValueError("job not found")

    masked_text = (profile.masked_json or {}).get("raw_text") or ""
    leak_fields = detect_identity_leaks(masked_text, identity_values_for_leak_check or {})

    policy_hits = retrieve_scoped(
        db,
        "automated screening human review discrimination data protection hiring",
        audience="hr_internal",
        doc_types={"policy"},
        k=3,
    )
    excerpts = [
        {"doc": h.doc_name, "section": h.section, "version": h.version, "text": h.content[:400]}
        for h in policy_hits
    ]
    return ScreeningContext(
        application_id=app.id,
        job_id=job.job_id,
        job_spec=job.spec,
        masked_dict=profile.masked_json,
        profile_flags=list(profile.flags or []),
        identity_field_names=list(profile.identity_field_names or []),
        mask_leak_fields=leak_fields,
        policy_excerpts=excerpts,
        expected_app_version=app.version,
    )


def execute_agents_no_db(ctx: ScreeningContext, *, llm: LLMRouter | None = None) -> ScreeningOutcome:
    """Phase 2 (ZERO DB locks held!): run the 5 specialist agents + orchestrator rules over masked data ONLY."""
    masked = MaskedCV.model_validate(ctx.masked_dict)
    records: list[AgentExecutionRecord] = []

    # 1. Parser Agent
    total_years = round(sum(float(e.years or 0.0) for e in masked.experience), 1)
    seniority = "senior" if total_years >= 5 else ("mid" if total_years >= 2 else ("junior" if total_years > 0 else "unknown"))
    missing_sections = [
        name
        for name, present in (("skills", masked.skills), ("experience", masked.experience), ("education", masked.education))
        if not present
    ]
    parser_rec = _run_llm_or_fallback(
        llm,
        agent_name="parser",
        system="Summarize the masked CV profile concisely. Never include personal data or infer protected traits.",
        user=f"Skills: {masked.skills[:30]}\nYears: {total_years}\nMissing sections: {missing_sections}",
        schema=ParserOutput,
        tools_used=["read_masked_profile"],
        fallback_fn=lambda: ParserOutput(
            summary=f"Masked profile with {len(masked.skills)} skills and {total_years} years experience.",
            skills=list(masked.skills),
            years_experience=total_years,
            seniority=seniority,
            profile_complete=len(missing_sections) == 0,
            missing_sections=missing_sections,
        ),
    )
    records.append(parser_rec)

    # 2. Screening Agent (Security gate — monotonic flags!)
    detected_signals = set(ctx.profile_flags) & REVIEW_FLAGS
    if detect_injection(masked.raw_text):
        detected_signals.add("possible_injection")
    if detect_invisible_chars(masked.raw_text):
        detected_signals.add("invisible_characters")
    if ctx.mask_leak_fields:
        detected_signals.add("mask_leak")
    sorted_signals = sorted(detected_signals)

    screening_rec = _run_llm_or_fallback(
        llm,
        agent_name="screening",
        system="Check if this masked CV is safe to screen. Never remove a detected flag; only add signals if suspicious.",
        user=f"Flags: {sorted_signals}\nLeak field names: {ctx.mask_leak_fields}",
        schema=ScreeningOutput,
        tools_used=["read_profile_flags", "scan_text_for_hidden_instructions", "is_duplicate_cv"],
        fallback_fn=lambda: ScreeningOutput(
            verdict="suspicious" if sorted_signals else "clean",
            signals=sorted_signals,
            explanation="Flagged for human review." if sorted_signals else "No blocking risk signals detected.",
            needs_human=bool(sorted_signals),
        ),
    )
    records.append(screening_rec)

    # Monotonic rule: LLM cannot erase any deterministic flag!
    merged_signals = sorted(set(screening_rec.output.get("signals") or []) | detected_signals)
    if screening_rec.output.get("verdict") == "suspicious" or merged_signals:
        reasons = [f"halted for human review: {', '.join(merged_signals) or 'suspicious_verdict'}"]
        return ScreeningOutcome(route="hr_review", reasons=reasons, halted=True, score=None, agent_records=records)

    # 3. Deterministic Rubric v5 Score + Ranking Agent (explains score, never changes it)
    score_result = score_candidate(masked, ctx.job_spec)
    fit = "strong" if score_result.total >= 75 else ("medium" if score_result.total >= SHORTLIST_THRESHOLD else "weak")
    default_rec = "shortlist" if score_result.total >= SHORTLIST_THRESHOLD and (masked.skills or masked.experience) else "hr_review"
    ranking_rec = _run_llm_or_fallback(
        llm,
        agent_name="ranking",
        system="Explain the deterministic Rubric v5 score. Never modify the number or recommend rejection.",
        user=f"Score: {score_result.total}\nBreakdown: {score_result.breakdown}\nFlags: {score_result.flags}\nThreshold: {SHORTLIST_THRESHOLD}",
        schema=RankingOutput,
        tools_used=["read_rubric_score", "read_job_requirements", "shortlist_threshold"],
        fallback_fn=lambda: RankingOutput(
            fit=fit,
            recommendation=default_rec,
            strengths=[f"{k}: {v}" for k, v in score_result.breakdown.items() if v > 0][:3],
            gaps=[f for f in score_result.flags if f.startswith("missing_must_have:")],
            reasons=[] if default_rec == "shortlist" else [f"score {score_result.total} below shortlist bar {SHORTLIST_THRESHOLD}"],
        ),
    )
    records.append(ranking_rec)

    # 4. Bias Auditor Agent (receives identity field NAMES only — NEVER values!)
    bias_rec = _run_llm_or_fallback(
        llm,
        agent_name="bias",
        system="Verify that zero protected identity attributes leaked into scoring. You see field NAMES only.",
        user=f"Original identity field names: {ctx.identity_field_names}\nLeak field names: {ctx.mask_leak_fields}",
        schema=BiasAuditOutput,
        tools_used=["list_identity_fields", "find_identity_leaks", "read_rubric_score"],
        fallback_fn=lambda: BiasAuditOutput(
            risk="high" if ctx.mask_leak_fields else "low",
            attributes_considered=list(ctx.identity_field_names),
            score_is_job_related=not bool(ctx.mask_leak_fields),
            concerns=[f"identity_leak:{f}" for f in ctx.mask_leak_fields],
            recommendation="human_review" if ctx.mask_leak_fields else "proceed",
        ),
    )
    records.append(bias_rec)

    # 5. Policy Agent
    policy_rec = _run_llm_or_fallback(
        llm,
        agent_name="policy",
        system="Check compliance against internal HR policy excerpts. If excerpts are missing or conflicting, set compliant=false or checked=false.",
        user=f"Policy excerpts: {ctx.policy_excerpts}",
        schema=PolicyCheckOutput,
        tools_used=["search_policy"],
        fallback_fn=lambda: PolicyCheckOutput(
            checked=bool(ctx.policy_excerpts),
            compliant=bool(ctx.policy_excerpts),
            notes=[] if ctx.policy_excerpts else ["policy_index_empty_requires_human_review"],
            sources=[f"{p['doc']} - {p['section']}" for p in ctx.policy_excerpts],
        ),
    )
    records.append(policy_rec)

    # 6. Orchestrator deterministic unanimity rule
    reasons: list[str] = []
    if not masked.skills and not masked.experience:
        reasons.append("empty_masked_profile")
    if score_result.total < SHORTLIST_THRESHOLD:
        reasons.append(f"score {score_result.total} below threshold {SHORTLIST_THRESHOLD}")
    if ranking_rec.output.get("recommendation") == "hr_review":
        reasons.append("ranking_agent_requested_hr_review")
    if bias_rec.output.get("recommendation") == "human_review" or bias_rec.output.get("risk") == "high":
        reasons.append("bias_auditor_requested_human_review")
    if not policy_rec.output.get("checked") or not policy_rec.output.get("compliant"):
        reasons.append("policy_check_missing_or_non_compliant")

    route = "hr_review" if reasons else "shortlisted"
    return ScreeningOutcome(route=route, reasons=reasons, halted=False, score=score_result, agent_records=records)


def publish_screening_outcome(db: Session, ctx: ScreeningContext, outcome: ScreeningOutcome) -> str:
    """Phase 3 (short atomic DB write): persist status transitions, score, agent runs, audit, and HR inbox notice."""
    app = db.scalar(select(Application).where(Application.id == ctx.application_id).with_for_update())
    if app is None:
        raise ValueError("application not found")
    if app.deleted_at or app.status != "parsed":
        return app.status
    if app.version != ctx.expected_app_version:
        raise RuntimeError(f"stale screening write rejected: expected v{ctx.expected_app_version}, found v{app.version}")

    run_id = uuid.uuid4()
    # Step 1: parsed -> screened
    ok1, msg1 = can_transition(app.status, "screened", "system")
    if not ok1:
        raise ValueError(msg1)
    old1 = app.status
    app.status = "screened"
    db.add(
        StatusHistory(
            entity_type="application",
            entity_id=app.id,
            old_status=old1,
            new_status="screened",
            actor_role="system",
            note="halted after screening" if outcome.halted else "screening passed",
        )
    )

    # Step 2: store score ONLY if not halted
    if not outcome.halted and outcome.score is not None:
        for prev in db.scalars(select(CVScore).where(CVScore.application_id == app.id, CVScore.is_current.is_(True))).all():
            prev.is_current = False
        db.add(
            CVScore(
                application_id=app.id,
                run_id=run_id,
                config_version=outcome.score.config_version,
                rubric_hash=outcome.score.rubric_hash,
                total=outcome.score.total,
                breakdown=outcome.score.breakdown,
                evidence=[e.model_dump(mode="json") for e in outcome.score.evidence],
                flags=outcome.score.flags,
                route=outcome.route,
                route_reasons=outcome.reasons,
                is_current=True,
            )
        )
        app.latest_cv_score = outcome.score.total
        app.latest_score_run_id = run_id

    for rec in outcome.agent_records:
        db.add(
            AgentRun(
                application_id=app.id,
                run_id=run_id,
                agent_name=rec.agent_name,
                output_json=rec.output,
                used_llm=rec.used_llm,
                model_id=rec.model_id,
                prompt_version=rec.prompt_version,
                fallback_reason=rec.fallback_reason,
                tools_used=rec.tools_used,
                latency_ms=rec.latency_ms,
                tokens_in=rec.tokens_in,
                tokens_out=rec.tokens_out,
            )
        )

    # Step 3: screened -> shortlisted | hr_review (NEVER rejected!)
    ok2, msg2 = can_transition(app.status, outcome.route, "system")
    if not ok2:
        raise ValueError(msg2)
    old2 = app.status
    app.status = outcome.route
    app.version += 1
    db.add(
        StatusHistory(
            entity_type="application",
            entity_id=app.id,
            old_status=old2,
            new_status=outcome.route,
            actor_role="system",
            note="; ".join(outcome.reasons) if outcome.reasons else f"score >= {SHORTLIST_THRESHOLD}",
        )
    )

    log_event(
        db,
        action="application_screened",
        entity="application",
        entity_id=str(app.id),
        actor_role="system",
        details={
            "run_id": str(run_id),
            "route": outcome.route,
            "halted": outcome.halted,
            "score": outcome.score.total if outcome.score else None,
            "config_version": outcome.score.config_version if outcome.score else None,
            "reasons": outcome.reasons,
            "agents": {r.agent_name: {"used_llm": r.used_llm, "model_id": r.model_id} for r in outcome.agent_records},
        },
        commit=False,
    )

    # Notify assigned HR users via internal inbox + transactional outbox (zero PII!)
    hr_ids = db.scalars(select(HRJobAssignment.hr_user_id).where(HRJobAssignment.job_id == app.job_id)).all()
    for hr_id in hr_ids:
        dedupe = f"screened:{run_id}:{hr_id}"
        db.add(
            Notification(
                recipient_user_id=hr_id,
                event_type="application_screened",
                dedupe_key=dedupe,
                title=f"Application screened ({outcome.route})",
                body=f"Job {app.job_id}: screening completed with status {outcome.route}.",
                entity_type="application",
                entity_id=str(app.id),
            )
        )
        db.add(
            OutboxMessage(
                dedupe_key=f"outbox:{dedupe}",
                channel="internal",
                event_type="application_screened",
                recipient_ref=str(hr_id),
                payload={"application_id": str(app.id), "job_id": app.job_id, "route": outcome.route},
            )
        )

    db.commit()
    return outcome.route
