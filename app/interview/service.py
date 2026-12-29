"""AI Interview session controller, adaptive turn progression, Q&A side-thread, evidence extractor & report builder.

Guarantees:
- Independent interview.status vs application.status.
- Approved question bank IDs ONLY; pinned to starting bank version; suspends if a pinned question is retired.
- Mandatory candidate confirmation before committing any turn.
- Editing/re-confirming a committed turn creates a NEW report revision (invalidating prior without silent deletion).
- Candidate Q&A side-thread searches ONLY `candidate_public` docs (never internal HR policies or rubric anchors!).
- Deterministic 4-anchor × 25pt scoring with verbatim quote span verification.
- Zero automated hire/reject recommendations in reports.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm.provider import LLMError, LLMRouter, get_llm
from app.db.models.applications import Application, StatusHistory
from app.db.models.identity import ConsentRecord, HRJobAssignment, User
from app.db.models.interviews import (
    CandidateInquiry,
    Interview,
    InterviewEvidence,
    InterviewReport,
    InterviewSlot,
    InterviewTurn,
)
from app.db.models.jobs import JobSkill, QuestionBankItem
from app.domain.question_bank import select_followup_for_missing_anchor
from app.domain.scoring_interview import AnchorEvidenceInput, score_interview, verify_verbatim_span
from app.domain.status_machine import can_transition_interview
from app.notifications.service import enqueue_notification
from app.rag.answer import answer_scoped_question
from app.schemas.contracts import SkillEvidenceExtraction
from app.security.audit import log_event
from app.worker.queue import enqueue_job


def _question_public_payload(q: QuestionBankItem, *, is_followup: bool = False, step_index: int = 0, total_steps: int = 4) -> dict:
    """Return ONLY candidate-safe fields — NEVER rubric_anchors_json!"""
    return {
        "question_id": str(q.id),
        "code": q.code,
        "version": q.version,
        "skill_key": q.skill_key,
        "is_followup": is_followup,
        "text_en": q.text_en,
        "text_ar": q.text_ar,
        "step_index": step_index,
        "total_steps": total_steps,
    }


def _check_pinned_questions_active(db: Session, interview: Interview) -> list[str]:
    """Return codes of any pinned question retired for a major flaw since interview start."""
    retired: list[str] = []
    for step in interview.question_plan_json or []:
        qid = uuid.UUID(step["primary_id"])
        q = db.get(QuestionBankItem, qid)
        if q is not None and q.lifecycle == "retired":
            retired.append(q.code)
    return retired


def has_consent(db: Session, app: Application, kind: str) -> bool:
    return db.scalar(select(ConsentRecord.granted).where(
        ConsentRecord.application_id == app.id,
        ConsentRecord.user_id == app.candidate_id,
        ConsentRecord.consent_type == kind,
    ).order_by(ConsentRecord.created_at.desc()).limit(1)) is True


def validate_appointment(db: Session, interview: Interview, modality: str) -> Application:
    app = db.get(Application, interview.application_id)
    slot = db.get(InterviewSlot, interview.slot_id) if interview.slot_id else None
    if not app or app.deleted_at or app.status != "interview":
        raise RuntimeError("application inactive")
    if not slot or slot.booked_application_id != app.id or not slot.start_at <= datetime.now(UTC) < slot.end_at:
        raise RuntimeError("outside booked appointment")
    kinds = ("text", "voice") if modality == "mixed" else (modality,)
    if not any(has_consent(db, app, "interview_" + kind) for kind in kinds):
        raise RuntimeError("interview consent required")
    return app


def acquire_seat_and_start(
    db: Session,
    interview: Interview,
    *,
    owner_label: str,
    lease_seconds: int = 60,
) -> Interview:
    if interview.status not in ("scheduled", "ready", "paused", "disconnected", "interrupted", "in_progress"):
        raise RuntimeError("interview not joinable")
    # A candidate may opt into text even for an originally voice-only booking.
    validate_appointment(db, interview, "text" if interview.mode == "text" else "mixed")
    retired = _check_pinned_questions_active(db, interview)
    if retired:
        if interview.status not in ("interrupted", "completed", "withdrawn"):
            interview.status = "interrupted"
            interview.version += 1
        db.commit()
        raise RuntimeError(f"interview suspended: pinned question(s) retired: {', '.join(retired)}")

    now = datetime.now(UTC)
    if interview.status in ("scheduled", "ready", "paused", "disconnected", "interrupted"):
        ok, msg = can_transition_interview(interview.status, "in_progress", "candidate")
        if not ok:
            raise ValueError(msg)
        interview.status = "in_progress"
        if interview.started_at is None:
            interview.started_at = now

    interview.seat_lease_owner = owner_label
    interview.seat_generation += 1
    interview.seat_heartbeat_at = now
    interview.seat_expires_at = now + timedelta(seconds=lease_seconds)
    interview.version += 1
    db.flush()
    return interview


def renew_seat_heartbeat(db: Session, interview_id: uuid.UUID, seat_generation: int, lease_seconds: int = 60) -> bool:
    interview = db.scalar(select(Interview).where(Interview.id == interview_id).with_for_update())
    if (interview is None or interview.seat_generation != seat_generation or interview.status != "in_progress"
            or not interview.seat_expires_at or interview.seat_expires_at <= datetime.now(UTC)):
        return False
    now = datetime.now(UTC)
    interview.seat_heartbeat_at = now
    interview.seat_expires_at = now + timedelta(seconds=lease_seconds)
    db.commit()
    return True


def get_current_prompt(db: Session, interview: Interview) -> dict | None:
    """Return the active approved question (pending follow-up or current primary step), never revealing anchors."""
    plan = interview.question_plan_json or []
    if interview.pending_followup_id is not None:
        q = db.get(QuestionBankItem, interview.pending_followup_id)
        if q is not None:
            return _question_public_payload(q, is_followup=True, step_index=interview.current_step_index, total_steps=len(plan))
    if interview.current_step_index >= len(plan):
        return None
    step = plan[interview.current_step_index]
    q = db.get(QuestionBankItem, uuid.UUID(step["primary_id"]))
    if q is None:
        return None
    return _question_public_payload(q, is_followup=False, step_index=interview.current_step_index, total_steps=len(plan))


def _match_anchors_deterministic(answer_text: str, anchors: list[dict]) -> list[dict]:
    """Extract deterministic anchor matches with exact verbatim quotes from the candidate's confirmed text."""
    results: list[dict] = []
    lower_text = answer_text.lower()
    for anchor in anchors:
        keywords = [str(k) for k in anchor.get("keywords", [])]
        matched_quote = ""
        for kw in keywords:
            idx = lower_text.find(kw.lower())
            if idx != -1:
                # Extract tight verbatim window containing the matched keyword from confirmed text
                start = max(0, lower_text.rfind(" ", 0, max(0, idx - 24)) + 1) if idx > 24 else 0
                end_space = lower_text.find(" ", min(len(answer_text), idx + len(kw) + 32))
                end = end_space if end_space != -1 else len(answer_text)
                candidate_quote = answer_text[start:end].strip()
                if verify_verbatim_span(answer_text, candidate_quote).verified:
                    matched_quote = candidate_quote
                    break
        results.append({
            "anchor_key": anchor["key"],
            "anchor_met": bool(matched_quote),
            "quote_text": matched_quote,
        })
    return results


def confirm_candidate_turn(
    db: Session,
    *,
    interview: Interview,
    actor: User,
    turn_seq: int,
    confirmed_text: str,
    modality: str = "text",
    lang_detected: str = "mixed",
    replaces_turn_id: uuid.UUID | None = None,
    idempotency_key: str | None = None,
    request_hash: str | None = None,
) -> dict:
    """Commit a candidate-confirmed turn and advance the adaptive planner (or enqueue new report revision on edit)."""
    text = (confirmed_text or "").strip()
    if not text:
        raise ValueError("confirmed_text cannot be blank")

    if interview.status == "completed" and replaces_turn_id:
        application = db.get(Application, interview.application_id)
        if not application or application.deleted_at or application.status != "interviewed":
            raise RuntimeError("revision closed")
    elif interview.status != "in_progress":
        raise RuntimeError("interview not active")
    else:
        validate_appointment(db, interview, "voice" if modality == "mixed" else modality)
    if not replaces_turn_id and turn_seq != interview.active_turn_seq + 1:
        raise RuntimeError("stale turn sequence")

    retired = _check_pinned_questions_active(db, interview)
    if retired:
        interview.status = "interrupted"
        db.commit()
        raise RuntimeError(f"session suspended due to retired question(s): {', '.join(retired)}")

    plan = list(interview.question_plan_json or [])
    is_revision = replaces_turn_id is not None
    current_prompt = get_current_prompt(db, interview)

    if is_revision:
        old_turn = db.get(InterviewTurn, replaces_turn_id)
        if old_turn is None or old_turn.interview_id != interview.id:
            raise ValueError("replaces_turn_id not found in this interview")
        if old_turn.speaker != "candidate" or old_turn.is_side_thread or old_turn.turn_seq != turn_seq or db.scalar(
            select(InterviewTurn.id).where(InterviewTurn.replaces_turn_id == old_turn.id)
        ):
            raise RuntimeError("stale turn revision")
        question_id = old_turn.question_id
        question_code = old_turn.question_code
        question_version = old_turn.question_version
        skill_key = old_turn.skill_key
        is_followup = old_turn.is_followup
        rev_num = old_turn.revision_number + 1
    else:
        if current_prompt is None:
            raise ValueError("no open interview question; interview evaluation phase is complete")
        question_id = uuid.UUID(current_prompt["question_id"])
        question_code = current_prompt["code"]
        question_version = current_prompt["version"]
        skill_key = current_prompt["skill_key"]
        is_followup = bool(current_prompt["is_followup"])
        rev_num = 1
        interview.active_turn_seq = turn_seq
        turn_seq = interview.active_turn_seq

    now = datetime.now(UTC)
    turn = InterviewTurn(
        interview_id=interview.id,
        turn_seq=turn_seq,
        speaker="candidate",
        question_id=question_id,
        question_code=question_code,
        question_version=question_version,
        skill_key=skill_key,
        is_followup=is_followup,
        is_side_thread=False,
        modality=modality,
        lang_detected=lang_detected,
        confirmed_text=text,
        confirmed_at=now,
        replaces_turn_id=replaces_turn_id,
        revision_number=rev_num,
        audio_wiped=True,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
    )
    db.add(turn)
    db.flush()

    next_prompt: dict | None = None
    completed = False
    if is_revision:
        # Invalidate previous current report without deleting it!
        prev_reports = db.scalars(
            select(InterviewReport).where(
                InterviewReport.interview_id == interview.id,
                InterviewReport.is_current.is_(True),
            )
        ).all()
        for rep in prev_reports:
            rep.is_current = False
            rep.status = "invalidated"
            rep.invalidated_reason = f"turn {turn_seq} revised by candidate (rev {rev_num})"
        completed = interview.status == "completed"
    else:
        step = plan[interview.current_step_index]
        primary_q = db.get(QuestionBankItem, uuid.UUID(step["primary_id"]))
        # Determine met anchors across all confirmed turns for this skill so far
        skill_turns = db.scalars(
            select(InterviewTurn).where(
                InterviewTurn.interview_id == interview.id,
                InterviewTurn.skill_key == skill_key,
                InterviewTurn.speaker == "candidate",
                InterviewTurn.confirmed_text.is_not(None),
            )
        ).all()
        combined = " ".join(t.confirmed_text or "" for t in skill_turns)
        anchor_hits = _match_anchors_deterministic(combined, primary_q.rubric_anchors_json if primary_q else [])
        met_keys = {a["anchor_key"] for a in anchor_hits if a["anchor_met"]}

        followup_id = None
        if not is_followup and len(met_keys) < 4:
            followup_id = select_followup_for_missing_anchor(step, met_keys)

        if followup_id is not None:
            step["followups_asked"] = int(step.get("followups_asked", 0)) + 1
            plan[interview.current_step_index] = step
            interview.question_plan_json = plan
            interview.pending_followup_id = uuid.UUID(followup_id)
        else:
            interview.pending_followup_id = None
            interview.current_step_index += 1

        if interview.current_step_index >= len(plan):
            ok, _ = can_transition_interview(interview.status, "completed", "system")
            if ok:
                old_int_status = interview.status
                interview.status = "completed"
                interview.ended_at = now
                completed = True
                db.add(
                    StatusHistory(
                        entity_type="interview",
                        entity_id=interview.id,
                        old_status=old_int_status,
                        new_status="completed",
                        actor_role="system",
                        note="all interview steps confirmed",
                    )
                )
            app = db.get(Application, interview.application_id)
            if app is not None and app.status == "interview":
                app.status = "interviewed"
                app.version += 1
                db.add(
                    StatusHistory(
                        entity_type="application",
                        entity_id=app.id,
                        old_status="interview",
                        new_status="interviewed",
                        actor_role="system",
                        note="interview completed",
                    )
                )
        else:
            next_prompt = get_current_prompt(db, interview)

    if completed:
        enqueue_job(
            db,
            "build_report",
            {"interview_id": str(interview.id), "reason": "turn_revision" if is_revision else "interview_completed"},
        )

    interview.version += 1
    log_event(
        db,
        action="turn_confirmed",
        entity="interview",
        entity_id=str(interview.id),
        actor=actor,
        details={"turn_seq": turn_seq, "revision": rev_num, "modality": modality, "skill_key": skill_key, "audio_wiped": True},
        commit=False,
    )
    db.flush()
    return {
        "turn_id": str(turn.id),
        "turn_seq": turn_seq,
        "revision_number": rev_num,
        "interview_status": interview.status,
        "completed": completed,
        "next_question": next_prompt,
    }


def answer_candidate_side_question(
    db: Session,
    *,
    interview: Interview,
    actor: User,
    question_text: str,
) -> dict:
    """Pause the current interview question, search candidate_public ONLY, abstain & escalate if unknown, then resume."""
    app = db.get(Application, interview.application_id)
    if app is None:
        raise ValueError("application not found")
    reply = answer_scoped_question(
        db,
        question_text,
        audience="candidate_public",
        doc_types={"job_description", "public_faq"},
        job_id=app.job_id,
        coverage_min=0.45,
        use_llm=True,
    )
    status = "answered_public" if reply.found else "escalated_to_hr"
    inquiry = CandidateInquiry(
        interview_id=interview.id,
        application_id=app.id,
        question_text=question_text.strip(),
        answer_text=reply.answer,
        answer_status=status,
        sources_json=[{"doc": s.doc, "section": s.section, "version": s.version} for s in reply.sources],
    )
    db.add(inquiry)
    db.flush()
    db.add(
        InterviewTurn(
            interview_id=interview.id,
            turn_seq=interview.active_turn_seq + 1000 + len(db.scalars(select(CandidateInquiry.id).where(CandidateInquiry.interview_id == interview.id)).all()),
            speaker="candidate_qa",
            is_side_thread=True,
            modality="text",
            confirmed_text=question_text.strip(),
            confirmed_at=datetime.now(UTC),
            audio_wiped=True,
        )
    )
    if not reply.found:
        hr_ids = db.scalars(select(HRJobAssignment.hr_user_id).where(HRJobAssignment.job_id == app.job_id)).all()
        for hr_id in hr_ids:
            enqueue_notification(
                db,
                recipient_user_id=hr_id,
                event_type="candidate_inquiry_escalated",
                dedupe_key=f"inquiry:{inquiry.id}:{hr_id}",
                title="Candidate question needs HR response",
                body=f"Job {app.job_id}: an interview side-question could not be answered from public docs.",
                entity_type="application",
                entity_id=str(app.id),
            )
    db.commit()
    return {
        "inquiry_id": str(inquiry.id),
        "answer_status": status,
        "answer": reply.answer,
        "sources": inquiry.sources_json,
        "resumed_question": get_current_prompt(db, interview),
    }


def _latest_confirmed_turns_by_skill(db: Session, interview_id: uuid.UUID) -> dict[str, list[InterviewTurn]]:
    turns = db.scalars(
        select(InterviewTurn)
        .where(
            InterviewTurn.interview_id == interview_id,
            InterviewTurn.speaker == "candidate",
            InterviewTurn.is_side_thread.is_(False),
            InterviewTurn.confirmed_text.is_not(None),
        )
        .order_by(InterviewTurn.turn_seq.asc(), InterviewTurn.revision_number.desc())
    ).all()
    # Keep ONLY the latest revision per turn_seq
    latest_by_seq: dict[int, InterviewTurn] = {}
    for t in turns:
        if t.turn_seq not in latest_by_seq:
            latest_by_seq[t.turn_seq] = t
    by_skill: dict[str, list[InterviewTurn]] = {}
    for t in sorted(latest_by_seq.values(), key=lambda x: x.turn_seq):
        if t.skill_key:
            by_skill.setdefault(t.skill_key, []).append(t)
    return by_skill


def build_and_publish_report(
    db: Session,
    interview_id: uuid.UUID,
    *,
    llm: LLMRouter | None = None,
    trigger_reason: str = "interview_completed",
) -> InterviewReport:
    """Extract verbatim evidence, run deterministic 4-anchor × 25pt math, and atomically publish report revision."""
    interview = db.get(Interview, interview_id, with_for_update=True, populate_existing=True)
    if interview is None:
        raise ValueError("interview not found")
    app = db.get(Application, interview.application_id)
    if app is None:
        raise ValueError("application not found")

    if interview.status != "completed":
        raise ValueError("interview incomplete")
    current = db.scalar(select(InterviewReport).where(
        InterviewReport.interview_id == interview.id, InterviewReport.is_current.is_(True)
    ))
    if current:
        return current

    job_skills = db.scalars(
        select(JobSkill).where(JobSkill.job_id == app.job_id).order_by(JobSkill.sort_order.asc())
    ).all()
    weights = {s.skill_key: float(s.weight) for s in job_skills}
    expected_anchors: dict[str, list[str]] = {}
    anchor_defs: dict[str, list[dict]] = {}
    for step in interview.question_plan_json or []:
        q = db.get(QuestionBankItem, uuid.UUID(step["primary_id"]))
        if q is not None:
            defs = q.rubric_anchors_json or []
            expected_anchors[step["skill_key"]] = [a["key"] for a in defs]
            anchor_defs[step["skill_key"]] = defs

    prev_reports = db.scalars(
        select(InterviewReport).where(InterviewReport.interview_id == interview.id).order_by(InterviewReport.report_version.desc())
    ).all()
    next_version = (prev_reports[0].report_version + 1) if prev_reports else 1
    for prev in prev_reports:
        prev.is_current = False

    turns_by_skill = _latest_confirmed_turns_by_skill(db, interview.id)
    claims: list[AnchorEvidenceInput] = []
    recommendations: list[dict] = []
    router = llm or get_llm()
    model_used = "deterministic_rules"

    for skill_key, s_turns in turns_by_skill.items():
        defs = anchor_defs.get(skill_key, [])
        if not defs:
            continue
        combined_items: list[dict] = []
        used_llm_for_skill = False
        try:
            prompt_turns = "\n".join(f"[{t.turn_seq}] {t.confirmed_text}" for t in s_turns)
            parsed, meta = router.complete_json(
                "Evaluate ONLY the candidate's confirmed transcript against the 4 rubric anchors. Quote EXACT verbatim substrings.",
                f"Skill: {skill_key}\nAnchors: {defs}\nTurns:\n{prompt_turns}",
                SkillEvidenceExtraction,
                max_tokens=500,
                prompt_version="interview_eval_v1",
            )
            if meta.used_llm:
                model_used = meta.model_id
                used_llm_for_skill = True
                for claim in parsed.anchors:
                    # Attribute to matching turn containing quote verbatim
                    matched_turn = next(
                        (t for t in s_turns if claim.quote_text and claim.quote_text in (t.confirmed_text or "")),
                        s_turns[0],
                    )
                    combined_items.append({
                        "turn": matched_turn,
                        "anchor_key": claim.anchor_key,
                        "anchor_met": claim.anchor_met,
                        "quote_text": claim.quote_text,
                        "used_llm": True,
                        "model_id": meta.model_id,
                    })
                if parsed.practical_recommendation:
                    recommendations.append({"skill_key": skill_key, "recommendation": parsed.practical_recommendation})
        except (LLMError, ValueError):
            pass

        if not used_llm_for_skill:
            # Deterministic fallback matching keywords into exact verbatim turn substrings
            for anchor in defs:
                best_turn = s_turns[0]
                best_quote = ""
                met = False
                for t in s_turns:
                    res = _match_anchors_deterministic(t.confirmed_text or "", [anchor])[0]
                    if res["anchor_met"]:
                        best_turn = t
                        best_quote = res["quote_text"]
                        met = True
                        break
                combined_items.append({
                    "turn": best_turn,
                    "anchor_key": anchor["key"],
                    "anchor_met": met,
                    "quote_text": best_quote,
                    "used_llm": False,
                    "model_id": "deterministic_rules",
                })

        for item in combined_items:
            t: InterviewTurn = item["turn"]
            span = verify_verbatim_span(t.confirmed_text or "", item["quote_text"])
            db.add(
                InterviewEvidence(
                    interview_id=interview.id,
                    report_version=next_version,
                    turn_id=t.id,
                    skill_key=skill_key,
                    anchor_key=item["anchor_key"],
                    anchor_met=bool(item["anchor_met"] and span.verified),
                    quote_text=span.quote_text,
                    char_start=span.char_start,
                    char_end=span.char_end,
                    verified_verbatim=span.verified,
                    extractor_model=item["model_id"],
                    prompt_version="interview_eval_v1",
                    used_llm=item["used_llm"],
                )
            )
            claims.append(
                AnchorEvidenceInput(
                    turn_id=str(t.id),
                    confirmed_text=t.confirmed_text or "",
                    skill_key=skill_key,
                    anchor_key=item["anchor_key"],
                    anchor_met=bool(item["anchor_met"]),
                    quote_text=item["quote_text"],
                )
            )

    scored = score_interview(
        skill_weights=weights,
        skill_expected_anchors=expected_anchors,
        answered_skills=set(turns_by_skill.keys()),
        evidence_claims=claims,
    )

    skill_payload = [
        {
            "skill_key": s.skill_key,
            "weight": s.weight,
            "score": s.score,
            "unmeasured_reason": s.unmeasured_reason,
            "anchors_met": s.anchors_met,
            "anchors_total": s.anchors_total,
            "evidence": s.evidence,
        }
        for s in scored.skills
    ]
    if scored.coverage_complete:
        formula = " + ".join(f"{s.score:.0f}*{s.weight:.2f}" for s in scored.skills) + f" = {scored.total_score:.2f}/100"
        summary = (
            f"All {len(scored.skills)} interview skills measured. Weighted total: {formula}. "
            "No automated hire/reject recommendation is generated; assigned HR reviews evidence and decides."
        )
    else:
        summary = (
            "Interview coverage is incomplete — total score withheld (needs_completion). "
            "Resume, rebook, or review unmeasured skills before deciding."
        )

    for s in scored.skills:
        if not any(r["skill_key"] == s.skill_key for r in recommendations):
            missing_count = s.anchors_total - len(s.anchors_met)
            recommendations.append({
                "skill_key": s.skill_key,
                "recommendation": (
                    "All 4 indicators evidenced; probe edge cases in panel interview."
                    if missing_count == 0
                    else f"Follow up on {missing_count} unevidenced indicator(s) for {s.skill_key} during live panel."
                ),
            })

    report = InterviewReport(
        interview_id=interview.id,
        application_id=app.id,
        report_version=next_version,
        status=scored.status,
        is_current=True,
        bank_version=interview.bank_version,
        rubric_version=interview.rubric_version,
        weights_snapshot=weights,
        model_fingerprints={"evidence_extractor": model_used, "scorer": "deterministic_4anchor_25pt_v1"},
        skill_scores=skill_payload,
        total_score=scored.total_score,
        coverage_complete=scored.coverage_complete,
        summary_text=summary,
        practical_recommendations=recommendations,
    )
    db.add(report)
    db.flush()

    if prev_reports:
        prev_reports[0].superseded_by_id = report.id

    hr_ids = db.scalars(select(HRJobAssignment.hr_user_id).where(HRJobAssignment.job_id == app.job_id)).all()
    for hr_id in hr_ids:
        enqueue_notification(
            db,
            recipient_user_id=hr_id,
            event_type="interview_report_ready",
            dedupe_key=f"report:{report.id}:{hr_id}",
            title=f"Interview report ready (v{next_version}, {report.status})",
            body=f"Job {app.job_id}: interview report revision {next_version} is ready for human review.",
            entity_type="interview_report",
            entity_id=str(report.id),
        )
    log_event(
        db,
        action="interview_report_built",
        entity="interview_report",
        entity_id=str(report.id),
        actor_role="system",
        details={
            "interview_id": str(interview.id),
            "report_version": next_version,
            "status": report.status,
            "coverage_complete": report.coverage_complete,
            "trigger": trigger_reason,
        },
        commit=False,
    )
    db.commit()
    db.refresh(report)
    return report
