"""AI interview lifecycle endpoints: start, WS ticket, state, turn confirm, pause/resume/rebook/withdraw, consent, mic test."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.stt.provider import wipe_pcm_buffer
from app.ai.tts.provider import get_tts_provider
from app.api.v1.deps import AuthContext, assigned_job_ids, get_auth, require_roles
from app.db.models.applications import Application, StatusHistory
from app.db.models.identity import ConsentRecord
from app.db.models.interviews import CandidateInquiry, Interview, InterviewReport, InterviewTurn
from app.db.session import get_db
from app.domain.access_control import check_application_access
from app.domain.status_machine import can_transition_interview
from app.interview.service import (
    acquire_seat_and_start,
    answer_candidate_side_question,
    confirm_candidate_turn,
    get_current_prompt,
    has_consent,
)
from app.interview.tickets import TICKET_TTL_SECONDS, issue_ws_ticket
from app.interview.vad import SAMPLE_RATE, pcm16_rms
from app.scheduling.slots import SlotConflictError, book_slot_atomically
from app.security.audit import log_event
from app.security.idempotency import (
    IdempotencyConflict,
    hash_request_payload,
    lookup_idempotency,
    save_idempotency,
)

router = APIRouter(prefix="/v1/interviews", tags=["interviews"])

_MAX_MIC_TEST_B64_LEN = 64000  # ~1.5s mono PCM16 16kHz max for ephemeral mic check
_ALLOWED_CONSENT_TYPES = frozenset({"interview_voice", "interview_text", "cloud_whisper"})


class InterviewConsentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent_type: Literal["interview_voice", "interview_text", "cloud_whisper"] = "interview_voice"
    notice_version: str = Field(default="v1.0", min_length=1, max_length=32)
    granted: bool = True


class MicTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sample_rate: int = Field(default=SAMPLE_RATE)
    channels: int = Field(default=1)
    pcm16_b64: str | None = Field(default=None, max_length=_MAX_MIC_TEST_B64_LEN)
    measured_rms: float | None = Field(default=None, ge=0.0, le=1.0)


class TurnConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_seq: int = Field(ge=1)
    confirmed_text: str = Field(min_length=1, max_length=8000)
    modality: Literal["voice", "text", "mixed"] = "text"
    lang_detected: Literal["ar", "en", "mixed"] = "mixed"
    replaces_turn_id: uuid.UUID | None = None


class SideQuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=1000)


class InterviewTransitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=500)


class RebookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: uuid.UUID | None = None
    preferred_lang: Literal["ar", "en", "mixed"] = "mixed"
    mode: Literal["voice", "text", "mixed"] = "mixed"
    reason: str | None = Field(default=None, max_length=500)


def _load_accessible_interview(
    interview_id: uuid.UUID,
    ctx: AuthContext,
    db: Session,
) -> tuple[Interview, Application]:
    """IDOR-safe interview loader: returns 404 (never 403) on owner/assignment mismatch."""
    interview = db.get(Interview, interview_id, with_for_update=True, populate_existing=True)
    if interview is None:
        raise HTTPException(status_code=404, detail="interview_not_found")
    app = db.get(Application, interview.application_id, with_for_update=True, populate_existing=True)
    if app is None or app.deleted_at is not None:
        raise HTTPException(status_code=404, detail="interview_not_found")
    jobs = assigned_job_ids(db, ctx.user.id) if ctx.user.role == "hr" else ()
    decision = check_application_access(
        actor_role=ctx.user.role,
        actor_id=str(ctx.user.id),
        owner_candidate_id=str(app.candidate_id),
        job_id=app.job_id,
        assigned_job_ids=jobs,
    )
    if not decision.allowed:
        log_event(
            db,
            action="access_denied",
            entity="interview",
            entity_id=str(interview_id),
            actor=ctx.user,
            details={"reason": decision.reason},
        )
        raise HTTPException(
            status_code=decision.status_code,
            detail="interview_not_found" if decision.status_code == 404 else "forbidden",
        )
    return interview, app


def _prompt_with_tts_meta(prompt: dict | None, *, lang: str, job_id: str) -> dict | None:
    if prompt is None:
        return None
    text = prompt.get("text_ar") if lang == "ar" and prompt.get("text_ar") else prompt.get("text_en", "")
    tts = get_tts_provider().synthesize_approved_prompt(text, lang=lang, job_id=job_id)
    enriched = dict(prompt)
    enriched["tts"] = {
        "available": tts.available,
        "voice": tts.voice,
        "model_version": tts.model_version,
        "ai_voice_disclosure": tts.ai_voice_disclosure,
    }
    return enriched


@router.get("/{interview_id}")
def get_interview_state(
    interview_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(get_auth)],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    turns = db.scalars(
        select(InterviewTurn)
        .where(
            InterviewTurn.interview_id == interview.id,
            InterviewTurn.is_side_thread.is_(False),
            InterviewTurn.confirmed_text.is_not(None),
        )
        .order_by(InterviewTurn.turn_seq.asc(), InterviewTurn.revision_number.asc())
    ).all()
    inquiries = db.scalars(
        select(CandidateInquiry)
        .where(CandidateInquiry.interview_id == interview.id)
        .order_by(CandidateInquiry.created_at.asc())
    ).all()
    plan = interview.question_plan_json or []
    prompt = _prompt_with_tts_meta(
        get_current_prompt(db, interview),
        lang=interview.preferred_lang,
        job_id=app.job_id,
    )
    return {
        "interview_id": str(interview.id),
        "application_id": str(app.id),
        "job_id": app.job_id,
        "status": interview.status,
        "application_status": app.status,
        "attempt_number": interview.attempt_number,
        "mode": interview.mode,
        "text_consent": has_consent(db, app, "interview_text"),
        "voice_consent": has_consent(db, app, "interview_voice"),
        "preferred_lang": interview.preferred_lang,
        "bank_version": interview.bank_version,
        "seat_generation": interview.seat_generation,
        "current_step_index": interview.current_step_index,
        "total_steps": len(plan),
        "active_turn_seq": interview.active_turn_seq,
        "completed": interview.status == "completed",
        "current_question": prompt,
        "turns": [
            {
                "turn_id": str(t.id),
                "turn_seq": t.turn_seq,
                "speaker": t.speaker,
                "skill_key": t.skill_key,
                "question_code": t.question_code,
                "is_followup": t.is_followup,
                "modality": t.modality,
                "lang_detected": t.lang_detected,
                "revision_number": t.revision_number,
                "confirmed_text": t.confirmed_text,
                "audio_wiped": t.audio_wiped,
            }
            for t in turns
        ],
        "inquiries": [
            {
                "inquiry_id": str(i.id),
                "question_text": i.question_text,
                "answer_text": i.answer_text,
                "answer_status": i.answer_status,
                "sources": i.sources_json or [],
            }
            for i in inquiries
        ],
    }


@router.get("/{interview_id}/prompt.wav")
def current_audio(interview_id: uuid.UUID, ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
                  db: Annotated[Session, Depends(get_db)]):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    prompt = get_current_prompt(db, interview)
    if not prompt or interview.status != "in_progress":
        raise HTTPException(404)
    lang = "ar" if interview.preferred_lang == "ar" and prompt.get("text_ar") else "en"
    audio = get_tts_provider().synthesize_approved_prompt(prompt[f"text_{lang}"], lang=lang, job_id=app.job_id)
    if not audio.audio_bytes:
        raise HTTPException(404)
    return Response(audio.audio_bytes, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/{interview_id}/consent")
def record_interview_consent(
    interview_id: uuid.UUID,
    body: InterviewConsentIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    if body.consent_type not in _ALLOWED_CONSENT_TYPES:
        raise HTTPException(status_code=422, detail="invalid_consent_type")
    db.add(
        ConsentRecord(
            user_id=ctx.user.id,
            application_id=app.id,
            notice_version=body.notice_version,
            consent_type=body.consent_type,
            granted=body.granted,
        )
    )
    if body.granted and interview.status == "scheduled":
        ok, _ = can_transition_interview(interview.status, "ready", ctx.user.role)
        if ok:
            old_status = interview.status
            interview.status = "ready"
            interview.version += 1
            db.add(
                StatusHistory(
                    entity_type="interview",
                    entity_id=interview.id,
                    old_status=old_status,
                    new_status="ready",
                    actor_id=ctx.user.id,
                    actor_role=ctx.user.role,
                    note=f"consent recorded ({body.consent_type})",
                )
            )
    log_event(
        db,
        action="interview_consent_recorded",
        entity="interview",
        entity_id=str(interview.id),
        actor=ctx.user,
        details={"consent_type": body.consent_type, "granted": body.granted, "notice_version": body.notice_version},
        commit=False,
    )
    db.commit()
    return {
        "interview_id": str(interview.id),
        "consent_type": body.consent_type,
        "granted": body.granted,
        "interview_status": interview.status,
    }


@router.post("/{interview_id}/mic-test")
def mic_test(
    interview_id: uuid.UUID,
    body: MicTestIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, _ = _load_accessible_interview(interview_id, ctx, db)
    if body.sample_rate != SAMPLE_RATE or body.channels != 1:
        raise HTTPException(status_code=422, detail="pcm16_mono_16khz_required")

    rms = body.measured_rms
    buf: bytearray | None = None
    try:
        if body.pcm16_b64 is not None:
            try:
                raw = base64.b64decode(body.pcm16_b64, validate=True)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="invalid_pcm16_base64") from exc
            if len(raw) % 2 != 0:
                raise HTTPException(status_code=422, detail="invalid_pcm16_alignment")
            buf = bytearray(raw)
            rms = pcm16_rms(buf)
    finally:
        # Zero/wipe ephemeral mic-test audio immediately — never persisted.
        wipe_pcm_buffer(buf)

    if rms is None:
        raise HTTPException(status_code=422, detail="pcm16_b64_or_measured_rms_required")

    level_ok = rms >= 0.005
    clipping = rms >= 0.92
    recommendation = "ok" if (level_ok and not clipping) else ("lower_gain" if clipping else "check_mic_or_use_text_mode")

    if interview.status == "scheduled":
        ok, _ = can_transition_interview(interview.status, "ready", ctx.user.role)
        if ok:
            old_status = interview.status
            interview.status = "ready"
            interview.version += 1
            db.add(
                StatusHistory(
                    entity_type="interview",
                    entity_id=interview.id,
                    old_status=old_status,
                    new_status="ready",
                    actor_id=ctx.user.id,
                    actor_role=ctx.user.role,
                    note="mic test completed",
                )
            )
    log_event(
        db,
        action="interview_mic_test",
        entity="interview",
        entity_id=str(interview.id),
        actor=ctx.user,
        details={"level_ok": level_ok, "clipping": clipping, "audio_wiped": True},
        commit=False,
    )
    db.commit()
    return {
        "interview_id": str(interview.id),
        "rms": round(float(rms), 5),
        "level_ok": level_ok,
        "clipping": clipping,
        "audio_wiped": True,
        "recommendation": recommendation,
        "interview_status": interview.status,
    }


@router.post("/{interview_id}/start")
def start_interview(
    interview_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    old_status = interview.status
    try:
        acquire_seat_and_start(db, interview, owner_label=f"http:{ctx.session.id}")
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if old_status != interview.status:
        db.add(
            StatusHistory(
                entity_type="interview",
                entity_id=interview.id,
                old_status=old_status,
                new_status=interview.status,
                actor_id=ctx.user.id,
                actor_role=ctx.user.role,
                note="interview started",
            )
        )
    log_event(
        db,
        action="interview_started",
        entity="interview",
        entity_id=str(interview.id),
        actor=ctx.user,
        details={"seat_generation": interview.seat_generation, "previous_status": old_status},
        commit=False,
    )
    db.commit()
    prompt = _prompt_with_tts_meta(get_current_prompt(db, interview), lang=interview.preferred_lang, job_id=app.job_id)
    return {
        "interview_id": str(interview.id),
        "status": interview.status,
        "seat_generation": interview.seat_generation,
        "bank_version": interview.bank_version,
        "current_question": prompt,
    }


@router.post("/{interview_id}/ws-ticket")
def create_ws_ticket(
    interview_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, _ = _load_accessible_interview(interview_id, ctx, db)
    if interview.status != "in_progress":
        raise HTTPException(status_code=409, detail="interview_not_joinable")
    try:
        # Each replacement socket owns a distinct generation, even in the same browser.
        acquire_seat_and_start(db, interview, owner_label=f"ws_ticket:{ctx.session.id}")
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raw_ticket = issue_ws_ticket(
        db,
        interview_id=interview.id,
        user_id=ctx.user.id,
        session_id=ctx.session.id,
        seat_generation=interview.seat_generation,
        ttl_seconds=TICKET_TTL_SECONDS,
    )
    log_event(
        db,
        action="ws_ticket_issued",
        entity="interview",
        entity_id=str(interview.id),
        actor=ctx.user,
        details={"seat_generation": interview.seat_generation, "ttl_seconds": TICKET_TTL_SECONDS},
        commit=False,
    )
    db.commit()
    return {
        "interview_id": str(interview.id),
        "ws_path": f"/v1/interviews/{interview.id}/live",
        "ticket": raw_ticket,
        "seat_generation": interview.seat_generation,
        "expires_in_seconds": TICKET_TTL_SECONDS,
    }


@router.post("/{interview_id}/turns/confirm")
def confirm_turn(
    interview_id: uuid.UUID,
    body: TurnConfirmIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    scope = f"turn_confirm:{interview.id}:{ctx.user.id}"
    req_hash = hash_request_payload(body.model_dump(mode="json"))

    if idempotency_key:
        try:
            cached = lookup_idempotency(db, scope, idempotency_key, req_hash)
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if cached is not None:
            return cached[1]

    try:
        result = confirm_candidate_turn(
            db,
            interview=interview,
            actor=ctx.user,
            turn_seq=body.turn_seq,
            confirmed_text=body.confirmed_text,
            modality=body.modality,
            lang_detected=body.lang_detected,
            replaces_turn_id=body.replaces_turn_id,
            idempotency_key=idempotency_key,
            request_hash=req_hash,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if result.get("next_question") is not None:
        result["next_question"] = _prompt_with_tts_meta(
            result["next_question"],
            lang=interview.preferred_lang,
            job_id=app.job_id,
        )

    if idempotency_key:
        save_idempotency(
            db,
            scope=scope,
            actor_id=ctx.user.id,
            key=idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=result,
        )
    db.commit()
    return result


@router.post("/{interview_id}/side-question")
def ask_side_question(
    interview_id: uuid.UUID,
    body: SideQuestionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, _ = _load_accessible_interview(interview_id, ctx, db)
    try:
        return answer_candidate_side_question(
            db,
            interview=interview,
            actor=ctx.user,
            question_text=body.question,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{interview_id}/pause")
def pause_interview(
    interview_id: uuid.UUID,
    body: InterviewTransitionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    ok, msg = can_transition_interview(interview.status, "paused", ctx.user.role, body.reason)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    old_status = interview.status
    interview.status = "paused"
    interview.version += 1
    db.add(
        StatusHistory(
            entity_type="interview",
            entity_id=interview.id,
            old_status=old_status,
            new_status="paused",
            actor_id=ctx.user.id,
            actor_role=ctx.user.role,
            note=body.reason or "interview paused",
        )
    )
    log_event(db, action="interview_paused", entity="interview", entity_id=str(interview.id), actor=ctx.user, commit=False)
    db.commit()
    return {"interview_id": str(interview.id), "status": interview.status, "application_status": app.status}


@router.post("/{interview_id}/resume")
def resume_interview(
    interview_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    old_status = interview.status
    try:
        acquire_seat_and_start(db, interview, owner_label=f"resume:{ctx.session.id}")
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if old_status != interview.status:
        db.add(
            StatusHistory(
                entity_type="interview",
                entity_id=interview.id,
                old_status=old_status,
                new_status=interview.status,
                actor_id=ctx.user.id,
                actor_role=ctx.user.role,
                note="interview resumed",
            )
        )
    log_event(
        db,
        action="interview_resumed",
        entity="interview",
        entity_id=str(interview.id),
        actor=ctx.user,
        details={"seat_generation": interview.seat_generation},
        commit=False,
    )
    db.commit()
    prompt = _prompt_with_tts_meta(get_current_prompt(db, interview), lang=interview.preferred_lang, job_id=app.job_id)
    return {
        "interview_id": str(interview.id),
        "status": interview.status,
        "seat_generation": interview.seat_generation,
        "current_question": prompt,
    }


@router.post("/{interview_id}/rebook")
def rebook_interview(
    interview_id: uuid.UUID,
    body: RebookIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    if interview.status != "needs_reschedule":
        ok, msg = can_transition_interview(interview.status, "needs_reschedule", ctx.user.role, body.reason)
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        old_status = interview.status
        interview.status = "needs_reschedule"
        interview.version += 1
        db.add(
            StatusHistory(
                entity_type="interview",
                entity_id=interview.id,
                old_status=old_status,
                new_status="needs_reschedule",
                actor_id=ctx.user.id,
                actor_role=ctx.user.role,
                note=body.reason or "reschedule requested",
            )
        )
        log_event(db, action="interview_reschedule_requested", entity="interview", entity_id=str(interview.id), actor=ctx.user, commit=False)
        db.flush()

    if body.slot_id is None:
        db.commit()
        return {
            "interview_id": str(interview.id),
            "status": interview.status,
            "application_status": app.status,
            "rebooked": False,
        }

    if ctx.user.role != "candidate":
        raise HTTPException(status_code=403, detail="candidate_only_slot_booking")

    try:
        slot, new_interview = book_slot_atomically(
            db,
            slot_id=body.slot_id,
            application_id=app.id,
            actor=ctx.user,
            preferred_lang=body.preferred_lang,
            mode=body.mode,
        )
    except SlotConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "slot_unavailable", "message": str(exc), "alternatives": exc.alternatives},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail="interview_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {
        "previous_interview_id": str(interview.id),
        "interview_id": str(new_interview.id),
        "slot_id": str(slot.id),
        "status": new_interview.status,
        "start_at": slot.start_at.isoformat(),
        "end_at": slot.end_at.isoformat(),
        "rebooked": True,
    }


@router.post("/{interview_id}/withdraw")
def withdraw_interview(
    interview_id: uuid.UUID,
    body: InterviewTransitionIn,
    ctx: Annotated[AuthContext, Depends(require_roles("candidate", "hr"))],
    db: Annotated[Session, Depends(get_db)],
):
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    ok, msg = can_transition_interview(interview.status, "withdrawn", ctx.user.role, body.reason)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    old_status = interview.status
    interview.status = "withdrawn"
    interview.ended_at = datetime.now(UTC)
    interview.version += 1
    db.add(
        StatusHistory(
            entity_type="interview",
            entity_id=interview.id,
            old_status=old_status,
            new_status="withdrawn",
            actor_id=ctx.user.id,
            actor_role=ctx.user.role,
            note=body.reason or "interview withdrawn",
        )
    )
    log_event(db, action="interview_withdrawn", entity="interview", entity_id=str(interview.id), actor=ctx.user, commit=False)
    db.commit()
    return {"interview_id": str(interview.id), "status": interview.status, "application_status": app.status}


@router.get("/{interview_id}/report")
def get_interview_report(
    interview_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(require_roles("hr", "auditor"))],
    db: Annotated[Session, Depends(get_db)],
):
    """Return the latest published interview report for assigned HR or read-only auditor."""
    interview, app = _load_accessible_interview(interview_id, ctx, db)
    report = db.scalar(
        select(InterviewReport)
        .where(InterviewReport.interview_id == interview.id, InterviewReport.is_current.is_(True))
        .order_by(InterviewReport.report_version.desc())
    )
    if report is None:
        raise HTTPException(status_code=404, detail="report_not_found")
    return {
        "report_id": str(report.id),
        "interview_id": str(interview.id),
        "application_id": str(app.id),
        "report_version": report.report_version,
        "status": report.status,
        "bank_version": report.bank_version,
        "rubric_version": report.rubric_version,
        "coverage_complete": report.coverage_complete,
        "total_score": report.total_score,
        "skill_scores": report.skill_scores,
        "weights_snapshot": report.weights_snapshot,
        "model_fingerprints": report.model_fingerprints,
        "summary_text": report.summary_text,
        "practical_recommendations": report.practical_recommendations,
    }
