"""Live interview WebSocket endpoint: WSS /v1/interviews/{interview_id}/live.

Security & privacy contract (matches app/schemas/ws_voice_frames.schema.json):
- First-message single-use ticket authentication ONLY (no tokens/tickets in URL query string).
- Strict Origin allowlist check prior to accepting the socket.
- Max 16 KB per frame; max 15 audio chunks/sec.
- PCM16 mono 16 kHz 100 ms chunks buffered transiently in memory only.
- Zero raw audio persisted to disk or database; buffers are overwritten with zeros and cleared
  immediately on end_speech, cancel_audio, barge_in, error, and disconnect.
- Transcripts are returned strictly as unconfirmed drafts; commitment requires HTTP confirm turn.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from collections import deque
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.ai.stt.provider import get_stt_provider, wipe_pcm_buffer
from app.config import get_settings
from app.db.models.identity import User
from app.db.models.interviews import Interview
from app.db.models.jobs import JobSkill
from app.db.session import SessionLocal
from app.domain.status_machine import can_transition_interview
from app.interview.service import (
    answer_candidate_side_question,
    has_consent,
    renew_seat_heartbeat,
    validate_appointment,
)
from app.interview.tickets import consume_ws_ticket
from app.interview.vad import (
    SAMPLE_RATE,
    EnergyVAD,
    deduplicate_overlap_text,
    pcm16_rms,
    split_overlapping_windows,
)
from app.security.idempotency import check_origin_allowed
from app.security.sessions import validate_session

router = APIRouter(tags=["interviews_ws"])

MAX_FRAME_BYTES = 16 * 1024
MAX_AUDIO_CHUNKS_PER_SEC = 15
MAX_AUDIO_BUFFER_BYTES = SAMPLE_RATE * 2 * 180  # 3 min hard cap (~5.76 MB RAM)
AUTH_TIMEOUT_SECONDS = 10.0

_VALID_LANGS = frozenset({"ar", "en", "mixed"})

_ALLOWED_FIELDS: dict[str, tuple[set[str], set[str]]] = {
    "auth": ({"type", "ticket"}, {"type", "ticket", "lang"}),
    "audio_chunk": (
        {"type", "turn_seq", "chunk_seq", "pcm16_b64"},
        {"type", "turn_seq", "chunk_seq", "sample_rate", "channels", "pcm16_b64", "rms"},
    ),
    "end_speech": ({"type", "turn_seq"}, {"type", "turn_seq", "lang", "cloud_whisper_consent"}),
    "barge_in": ({"type", "turn_seq"}, {"type", "turn_seq"}),
    "cancel_audio": ({"type", "turn_seq"}, {"type", "turn_seq"}),
    "heartbeat": ({"type", "seat_generation"}, {"type", "seat_generation"}),
    "text_draft": ({"type", "turn_seq", "text"}, {"type", "turn_seq", "text", "lang"}),
    "candidate_qa": ({"type", "turn_seq", "question"}, {"type", "turn_seq", "question"}),
}


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _validate_frame(payload: object) -> tuple[bool, str]:
    """Validate inbound frame strictly against ws_voice_frames.schema.json."""
    if not isinstance(payload, dict):
        return False, "frame_must_be_object"
    ftype = payload.get("type")
    if not isinstance(ftype, str) or ftype not in _ALLOWED_FIELDS:
        return False, "unknown_frame_type"
    required, allowed = _ALLOWED_FIELDS[ftype]
    keys = set(payload.keys())
    if not required.issubset(keys):
        return False, "missing_required_field"
    if not keys.issubset(allowed):
        return False, "unexpected_field"

    if ftype == "auth":
        t = payload["ticket"]
        if not isinstance(t, str) or not (20 <= len(t) <= 256):
            return False, "invalid_ticket_format"
        if "lang" in payload and payload["lang"] not in _VALID_LANGS:
            return False, "invalid_lang"
    elif ftype == "audio_chunk":
        if not _is_int(payload["turn_seq"]) or payload["turn_seq"] < 1:
            return False, "invalid_turn_seq"
        if not _is_int(payload["chunk_seq"]) or payload["chunk_seq"] < 0:
            return False, "invalid_chunk_seq"
        if "sample_rate" in payload and payload["sample_rate"] != SAMPLE_RATE:
            return False, "invalid_sample_rate"
        if "channels" in payload and payload["channels"] != 1:
            return False, "invalid_channels"
        b64 = payload["pcm16_b64"]
        if not isinstance(b64, str) or len(b64) > 12000:
            return False, "invalid_pcm16_b64"
        if "rms" in payload:
            rms = payload["rms"]
            if not isinstance(rms, (int, float)) or isinstance(rms, bool) or not (0.0 <= float(rms) <= 1.0):
                return False, "invalid_rms"
    elif ftype == "end_speech":
        if not _is_int(payload["turn_seq"]) or payload["turn_seq"] < 1:
            return False, "invalid_turn_seq"
        if "lang" in payload and payload["lang"] not in _VALID_LANGS:
            return False, "invalid_lang"
        if "cloud_whisper_consent" in payload and not isinstance(payload["cloud_whisper_consent"], bool):
            return False, "invalid_cloud_whisper_consent"
    elif ftype in ("barge_in", "cancel_audio"):
        if not _is_int(payload["turn_seq"]) or payload["turn_seq"] < 1:
            return False, "invalid_turn_seq"
    elif ftype == "heartbeat":
        if not _is_int(payload["seat_generation"]) or payload["seat_generation"] < 1:
            return False, "invalid_seat_generation"
    elif ftype == "text_draft":
        if not _is_int(payload["turn_seq"]) or payload["turn_seq"] < 1:
            return False, "invalid_turn_seq"
        txt = payload["text"]
        if not isinstance(txt, str) or not (1 <= len(txt) <= 8000):
            return False, "invalid_text_draft"
        if "lang" in payload and payload["lang"] not in _VALID_LANGS:
            return False, "invalid_lang"
    elif ftype == "candidate_qa":
        if not _is_int(payload["turn_seq"]) or payload["turn_seq"] < 1:
            return False, "invalid_turn_seq"
        q = payload["question"]
        if not isinstance(q, str) or not (2 <= len(q) <= 1000):
            return False, "invalid_question"
    return True, "ok"


def _parse_bounded_json(raw_text: str) -> tuple[dict | None, str | None]:
    if len(raw_text.encode("utf-8")) > MAX_FRAME_BYTES:
        return None, "frame_too_large"
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return None, "invalid_json"
    ok, err = _validate_frame(parsed)
    if not ok:
        return None, err
    return parsed, None


def _live_access(db, cookie, ticket, frame):
    auth = validate_session(db, cookie)
    if not auth or auth[0].id != ticket.session_id or auth[1].id != ticket.user_id or auth[1].role != "candidate":
        return None
    interview = db.get(Interview, ticket.interview_id, with_for_update=True, populate_existing=True)
    if (not interview or interview.status != "in_progress" or interview.seat_generation != ticket.seat_generation
            or not interview.seat_expires_at or interview.seat_expires_at <= datetime.now(UTC)
            or frame.get("turn_seq", interview.active_turn_seq + 1) != interview.active_turn_seq + 1):
        return None
    kind = {"audio_chunk": "voice", "end_speech": "voice", "text_draft": "text"}.get(frame["type"], interview.mode)
    try:
        app = validate_appointment(db, interview, kind)
    except RuntimeError:
        return None
    if app.candidate_id != ticket.user_id:
        return None
    return interview, app


def _disconnect(db, interview_id, generation):
    interview = db.get(Interview, interview_id, with_for_update=True, populate_existing=True)
    if interview and interview.seat_generation == generation and interview.status == "in_progress":
        ok, _ = can_transition_interview(interview.status, "disconnected", "system")
        if ok:
            interview.status = "disconnected"
            interview.version += 1
            db.commit()


@router.websocket("/v1/interviews/{interview_id}/live")
async def interview_live_ws(websocket: WebSocket, interview_id: uuid.UUID) -> None:
    # Reject query-string tickets/tokens before accepting so secrets never appear in logs.
    if websocket.query_params:
        await websocket.close(code=1008, reason="query_params_disallowed")
        return

    origin = websocket.headers.get("origin")
    if not check_origin_allowed(origin):
        await websocket.close(code=1008, reason="origin_not_allowed")
        return

    await websocket.accept()

    pcm_buffer = bytearray()
    vad = EnergyVAD()
    chunk_timestamps: deque[float] = deque()
    lang_hint = "mixed"
    user_id: uuid.UUID | None = None
    seat_generation = 0
    glossary_terms: list[str] = []
    authenticated = False
    cookie = websocket.cookies.get(get_settings().cookie_name, "")
    next_chunk = 0
    audio_turn = None

    try:
        # Step 1: First-message single-use ticket authentication.
        try:
            first_raw = await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
        except TimeoutError:
            await websocket.send_json({"type": "error", "code": "auth_timeout"})
            await websocket.close(code=1008, reason="auth_timeout")
            return

        auth_frame, err = _parse_bounded_json(first_raw)
        if err or auth_frame is None or auth_frame["type"] != "auth":
            await websocket.send_json({"type": "error", "code": err or "first_frame_must_be_auth"})
            await websocket.close(code=1008, reason="auth_required")
            return

        with SessionLocal() as db:
            ticket = consume_ws_ticket(db, auth_frame["ticket"], interview_id)
            if ticket is None:
                db.rollback()
                await websocket.send_json({"type": "error", "code": "invalid_or_consumed_ticket"})
                await websocket.close(code=1008, reason="invalid_ticket")
                return
            access = _live_access(db, cookie, ticket, auth_frame)
            if not access:
                db.rollback()
                await websocket.send_json({"type": "error", "code": "interview_not_joinable"})
                await websocket.close(code=1008, reason="not_joinable")
                return
            interview, app = access
            user_id = ticket.user_id
            seat_generation = ticket.seat_generation
            lang_hint = auth_frame.get("lang") or interview.preferred_lang or "mixed"
            if app is not None:
                glossary_terms = list(
                    db.scalars(select(JobSkill.label_en).where(JobSkill.job_id == app.job_id)).all()
                )[:20]
            db.commit()
        # DB session closed immediately — zero open transaction across WS lifetime.

        authenticated = True
        await websocket.send_json(
            {
                "type": "auth_ok",
                "interview_id": str(interview_id),
                "seat_generation": seat_generation,
                "lang": lang_hint,
                "max_frame_bytes": MAX_FRAME_BYTES,
                "max_chunks_per_sec": MAX_AUDIO_CHUNKS_PER_SEC,
            }
        )

        # Step 2: Frame loop.
        while True:
            raw_text = await websocket.receive_text()
            frame, err = _parse_bounded_json(raw_text)
            if err or frame is None:
                await websocket.send_json({"type": "error", "code": err or "invalid_frame"})
                if err == "frame_too_large":
                    await websocket.close(code=1009, reason="frame_too_large")
                    return
                continue

            ftype = frame["type"]

            if ftype == "auth":
                await websocket.send_json({"type": "error", "code": "already_authenticated"})
                continue

            with SessionLocal() as db:
                access = _live_access(db, cookie, ticket, frame)
                if not access:
                    await websocket.close(code=1008, reason="authorization_or_turn_expired")
                    return
                cloud_consent = ftype == "end_speech" and has_consent(db, access[1], "cloud_whisper")
                db.commit()

            if ftype in ("audio_chunk", "end_speech"):
                if audio_turn is not None and frame["turn_seq"] != audio_turn:
                    await websocket.close(code=1008, reason="stale_audio")
                    return
                if ftype == "audio_chunk":
                    if frame["chunk_seq"] != next_chunk:
                        await websocket.close(code=1008, reason="invalid_chunk_sequence")
                        return
                    audio_turn = frame["turn_seq"]
                    next_chunk += 1
            if ftype in ("end_speech", "cancel_audio", "barge_in"):
                next_chunk = 0
                audio_turn = None

            if ftype == "heartbeat":
                if frame["seat_generation"] != seat_generation:
                    await websocket.send_json({"type": "error", "code": "stale_seat_generation"})
                    await websocket.close(code=1008, reason="stale_seat")
                    return
                with SessionLocal() as db:
                    ok = renew_seat_heartbeat(db, interview_id, seat_generation)
                await websocket.send_json({"type": "heartbeat_ack", "ok": ok, "seat_generation": seat_generation})
                continue

            if ftype == "audio_chunk":
                now = time.monotonic()
                while chunk_timestamps and now - chunk_timestamps[0] >= 1.0:
                    chunk_timestamps.popleft()
                if len(chunk_timestamps) >= MAX_AUDIO_CHUNKS_PER_SEC:
                    await websocket.send_json({"type": "error", "code": "audio_rate_limit_exceeded"})
                    continue
                chunk_timestamps.append(now)

                try:
                    raw_pcm = base64.b64decode(frame["pcm16_b64"], validate=True)
                except ValueError:
                    await websocket.send_json({"type": "error", "code": "invalid_pcm16_base64"})
                    continue
                if len(raw_pcm) % 2 != 0:
                    await websocket.send_json({"type": "error", "code": "invalid_pcm16_alignment"})
                    continue
                if len(pcm_buffer) + len(raw_pcm) > MAX_AUDIO_BUFFER_BYTES:
                    wipe_pcm_buffer(pcm_buffer)
                    await websocket.send_json({"type": "error", "code": "audio_buffer_limit_exceeded"})
                    continue

                pcm_buffer.extend(raw_pcm)
                rms = float(frame["rms"]) if "rms" in frame else pcm16_rms(raw_pcm)
                vad_state = vad.observe(rms)
                await websocket.send_json(
                    {
                        "type": "vad_status",
                        "turn_seq": frame["turn_seq"],
                        "chunk_seq": frame["chunk_seq"],
                        **vad_state,
                    }
                )
                continue

            if ftype == "end_speech":
                turn_seq = frame["turn_seq"]
                turn_lang = frame.get("lang") or lang_hint
                try:
                    stt = get_stt_provider()
                except RuntimeError:
                    wipe_pcm_buffer(pcm_buffer)
                    await websocket.send_json({"type": "error", "code": "stt_unavailable_use_text"})
                    continue
                segments: list[str] = []
                flags: set[str] = set()
                detected_lang = turn_lang
                model_id = stt.model_id
                try:
                    windows = split_overlapping_windows(bytes(pcm_buffer))
                finally:
                    # Zero primary audio buffer immediately before running STT on windows.
                    wipe_pcm_buffer(pcm_buffer)
                    vad = EnergyVAD()

                for win in windows:
                    win_buf = bytearray(win)
                    try:
                        res = stt.transcribe(
                            win_buf,
                            lang_hint=turn_lang,
                            glossary_terms=glossary_terms,
                            cloud_consent=cloud_consent,
                        )
                        if res.text:
                            segments.append(res.text)
                        detected_lang = res.lang_detected
                        model_id = res.model_id
                        flags.update(res.confidence_flags)
                    except (PermissionError, RuntimeError, ValueError) as exc:
                        flags.add(f"stt_fallback:{type(exc).__name__}")
                    finally:
                        wipe_pcm_buffer(win_buf)

                draft = deduplicate_overlap_text(segments)
                await websocket.send_json(
                    {
                        "type": "transcript_draft",
                        "turn_seq": turn_seq,
                        "text": draft,
                        "lang_detected": detected_lang,
                        "stt_model": model_id,
                        "confidence_flags": sorted(flags),
                        "requires_confirmation": True,
                        "audio_wiped": True,
                    }
                )
                continue

            if ftype in ("barge_in", "cancel_audio"):
                wipe_pcm_buffer(pcm_buffer)
                vad = EnergyVAD()
                await websocket.send_json(
                    {
                        "type": "audio_cancelled",
                        "reason": ftype,
                        "turn_seq": frame["turn_seq"],
                        "audio_wiped": True,
                    }
                )
                continue

            if ftype == "text_draft":
                await websocket.send_json(
                    {
                        "type": "transcript_draft",
                        "turn_seq": frame["turn_seq"],
                        "text": frame["text"].strip(),
                        "lang_detected": frame.get("lang") or lang_hint,
                        "stt_model": "typed_input",
                        "confidence_flags": [],
                        "requires_confirmation": True,
                        "audio_wiped": True,
                    }
                )
                continue

            if ftype == "candidate_qa":
                if user_id is None:
                    await websocket.send_json({"type": "error", "code": "unauthenticated"})
                    continue
                with SessionLocal() as db:
                    access = _live_access(db, cookie, ticket, frame)
                    interview = access[0] if access else None
                    actor = db.get(User, user_id)
                    if interview is None or actor is None:
                        await websocket.send_json({"type": "error", "code": "interview_not_found"})
                        continue
                    try:
                        reply = answer_candidate_side_question(
                            db,
                            interview=interview,
                            actor=actor,
                            question_text=frame["question"],
                        )
                    except ValueError as exc:
                        await websocket.send_json({"type": "error", "code": str(exc)})
                        continue
                await websocket.send_json(
                    {
                        "type": "candidate_qa_reply",
                        "turn_seq": frame["turn_seq"],
                        **reply,
                    }
                )

    except WebSocketDisconnect:
        if authenticated:
            with SessionLocal() as db:
                _disconnect(db, interview_id, seat_generation)
    finally:
        # Unconditional wipe: raw audio NEVER survives connection teardown.
        wipe_pcm_buffer(pcm_buffer)
