from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests.pilot_helpers import PILOT_JOB_IDS


def test_dev_seed_email_domain_is_accepted_only_in_dev(monkeypatch):
    from app.api.v1 import auth
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(auth, "get_settings", lambda: settings.model_copy(update={"app_env": "dev"}))
    assert auth.LoginIn(email="candidate@tawzeef.local", password="dev-password").email == "candidate@tawzeef.local"
    assert auth.RegisterIn(
        email="candidate@tawzeef.local",
        password="CandidatePass123!",
        full_name="Synthetic Candidate",
    ).email == "candidate@tawzeef.local"
    with pytest.raises(ValidationError):
        auth.LoginIn(email="candidate@@tawzeef.local", password="dev-password")

    monkeypatch.setattr(auth, "get_settings", lambda: settings.model_copy(update={"app_env": "test"}))
    with pytest.raises(ValidationError):
        auth.LoginIn(email="candidate@tawzeef.local", password="dev-password")
    assert auth.LoginIn(email="candidate@example.com", password="dev-password").email == "candidate@example.com"


def _login(client, email: str, password: str) -> dict:
    response = client.post("/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def test_asvs5_auth_cookie_csrf_role_boundaries_and_auditor_redaction(postgres_client, postgres_session):
    rejected_origin = postgres_client.post(
        "/v1/auth/register",
        headers={"Origin": "https://untrusted.example"},
        json={
            "email": "blocked@example.com",
            "password": "CandidatePass123!",
            "full_name": "Synthetic Candidate",
        },
    )
    assert rejected_origin.status_code == 403
    assert rejected_origin.json()["detail"] == "origin_not_allowed"

    response = postgres_client.post(
        "/v1/auth/register",
        json={
            "email": "candidate@example.com",
            "password": "CandidatePass123!",
            "full_name": "Synthetic Candidate",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["user"]["role"] == "candidate"
    assert body["csrf_token"]
    assert "session_token" not in body
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    session_cookie = postgres_client.cookies.get("tawzeef_session")
    assert session_cookie and session_cookie not in response.text
    assert postgres_client.get("/v1/auth/me").status_code == 200

    missing_csrf = postgres_client.post("/v1/rag/policy", json={"question": "Leave policy?"})
    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["detail"] == "csrf_token_invalid"
    forbidden_policy = postgres_client.post(
        "/v1/rag/policy",
        headers={"X-CSRF-Token": body["csrf_token"]},
        json={"question": "Leave policy?"},
    )
    assert forbidden_policy.status_code == 403
    assert forbidden_policy.json()["detail"] == "forbidden_role"
    assert postgres_client.get("/v1/admin/users").json()["detail"] == "forbidden_role"

    logout = postgres_client.post(
        "/v1/auth/logout",
        headers={"X-CSRF-Token": body["csrf_token"]},
    )
    assert logout.status_code == 200
    assert postgres_client.get("/v1/auth/me").status_code == 401

    from app.db.models.identity import User
    from app.security.passwords import hash_password

    auditor = User(
        email="auditor@example.com",
        full_name="Synthetic Auditor",
        hashed_password=hash_password("AuditorPass123!"),
        role="auditor",
    )
    postgres_session.add(auditor)
    postgres_session.flush()
    _login(postgres_client, auditor.email, "AuditorPass123!")
    audit_response = postgres_client.get("/v1/auditor/audit-log?limit=20")
    assert audit_response.status_code == 200
    audit_items = audit_response.json()["items"]
    assert audit_items
    assert all("actor_id" not in item for item in audit_items)
    assert all(item["actor_pseudonym"] for item in audit_items)


def test_asvs5_three_pilot_job_candidate_flows_and_job_bank_activation(postgres_client, postgres_session):
    from app.db.models.applications import StatusHistory
    from tests.pilot_helpers import seed_pilot_jobs

    hr_user = seed_pilot_jobs(postgres_session)
    hr_session = _login(postgres_client, hr_user.email, "PilotHrPass123!")
    csrf_token = hr_session["csrf_token"]

    assert postgres_client.get("/v1/jobs").json() == []
    for job_id in PILOT_JOB_IDS:
        activation = postgres_client.patch(
            f"/v1/jobs/{job_id}/status",
            headers={"X-CSRF-Token": csrf_token},
            json={"status": "active"},
        )
        assert activation.status_code == 200, activation.text
        coverage = postgres_client.get(f"/v1/bank/{job_id}/coverage")
        assert coverage.status_code == 200
        assert coverage.json()["ready_to_activate"]

    bank_items = postgres_client.get("/v1/bank/data_analyst")
    assert bank_items.status_code == 200
    primary = next(item for item in bank_items.json() if item["kind"] == "primary")
    created_question = postgres_client.post(
        "/v1/bank",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "code": "TEST-ALT-1",
            "job_id": "data_analyst",
            "skill_key": primary["skill_key"],
            "difficulty": "medium",
            "kind": "alternative",
            "parent_question_id": primary["id"],
            "text_en": "A synthetic alternative question.",
            "text_ar": "سؤال بديل اصطناعي للتكامل.",
        },
    )
    assert created_question.status_code == 201, created_question.text
    for lifecycle in ("review", "published"):
        transition = postgres_client.patch(
            f"/v1/bank/{created_question.json()['id']}/lifecycle",
            headers={"X-CSRF-Token": csrf_token},
            json={"lifecycle": lifecycle},
        )
        assert transition.status_code == 200, transition.text

    listings = postgres_client.get("/v1/jobs")
    assert listings.status_code == 200
    assert {job["job_id"] for job in listings.json()} == set(PILOT_JOB_IDS)
    for job_id in PILOT_JOB_IDS:
        detail = postgres_client.get(f"/v1/jobs/{job_id}")
        assert detail.status_code == 200
        assert detail.json()["public_faq"]
        assert detail.json()["interview_skills"]
        assert "rubric_anchors" not in detail.text

    registration = postgres_client.post(
        "/v1/auth/register",
        json={
            "email": "e2e-candidate@example.com",
            "password": "CandidatePass123!",
            "full_name": "Synthetic E2E Candidate",
        },
    )
    assert registration.status_code == 201, registration.text
    csrf_token = registration.json()["csrf_token"]
    application_ids = []
    for index, job_id in enumerate(PILOT_JOB_IDS):
        headers = {"X-CSRF-Token": csrf_token}
        if index == 0:
            headers["Idempotency-Key"] = "pilot-application-data-analyst"
        body = {"job_id": job_id, "consent_cv_processing": True, "notice_version": "test-v1"}
        created = postgres_client.post("/v1/applications", headers=headers, json=body)
        assert created.status_code == 201, created.text
        application_id = created.json()["id"]
        application_ids.append(application_id)
        if index == 0:
            repeated = postgres_client.post("/v1/applications", headers=headers, json=body)
            assert repeated.status_code == 201
            assert repeated.json()["id"] == application_id
            conflict = postgres_client.post(
                "/v1/applications",
                headers=headers,
                json={**body, "notice_version": "test-v2"},
            )
            assert conflict.status_code == 409

        manual_entry = postgres_client.post(
            f"/v1/applications/{application_id}/cv/manual",
            headers={"X-CSRF-Token": csrf_token},
            json={
                "skills": ["SQL", "reporting", "testing"],
                "experience_years": 3,
                "job_title": "Synthetic role",
                "summary": "Built reliable projects and documented measurable results for a product team.",
                "projects": ["Synthetic dashboard and API project"],
            },
        )
        assert manual_entry.status_code == 202, manual_entry.text
        assert manual_entry.json()["status"] == "parsed"
        postgres_session.add(
            StatusHistory(
                entity_type="application",
                entity_id=uuid.UUID(application_id),
                old_status="parsed",
                new_status="parsed",
                actor_role="hr",
                note="synthetic confidential HR note",
            )
        )
        postgres_session.flush()
        timeline = postgres_client.get(f"/v1/applications/{application_id}/status")
        assert timeline.status_code == 200
        assert all(not row["note"] for row in timeline.json()["history"])
        assert "synthetic confidential HR note" not in timeline.text

    assert len(application_ids) == 3
    other_registration = postgres_client.post(
        "/v1/auth/register",
        json={
            "email": "other-candidate@example.com",
            "password": "CandidatePass123!",
            "full_name": "Another Synthetic Candidate",
        },
    )
    assert other_registration.status_code == 201
    idor = postgres_client.get(f"/v1/applications/{application_ids[0]}")
    assert idor.status_code == 404
    assert idor.json()["detail"] == "application_not_found"


def test_completed_interview_enqueues_report_build(postgres_session, postgres_client, monkeypatch):
    from app.db.models.applications import Application
    from app.db.models.identity import User
    from app.db.models.jobs import QuestionBankItem
    from app.db.models.ops import JobQueueItem
    from app.interview.service import confirm_candidate_turn
    from app.security.passwords import hash_password
    from tests.pilot_helpers import seed_pilot_jobs

    hr = seed_pilot_jobs(postgres_session)
    candidate = User(
        email="report-queue-candidate@example.com",
        full_name="Synthetic Report Queue Candidate",
        hashed_password=hash_password("CandidatePass123!"),
        role="candidate",
    )
    postgres_session.add(candidate)
    postgres_session.flush()

    application = Application(
        candidate_id=candidate.id,
        job_id="data_analyst",
        status="interview",
    )
    postgres_session.add(application)
    postgres_session.flush()

    primary = postgres_session.scalar(
        select(QuestionBankItem)
        .where(QuestionBankItem.job_id == "data_analyst", QuestionBankItem.kind == "primary")
        .order_by(QuestionBankItem.code)
        .limit(1)
    )
    assert primary is not None
    answer = " ".join(
        keyword
        for anchor in primary.rubric_anchors_json
        for keyword in anchor["keywords"]
    )
    assert answer

    from app.db.models.identity import ConsentRecord
    from app.db.models.interviews import InterviewSlot
    from app.interview.service import acquire_seat_and_start, build_and_publish_report
    from app.scheduling.slots import SlotConflictError, book_slot_atomically

    now = datetime.now(UTC)
    slot = InterviewSlot(job_id=application.job_id, start_at=now + timedelta(minutes=5),
                         end_at=now + timedelta(hours=1))
    postgres_session.add(slot)
    postgres_session.flush()
    _, interview = book_slot_atomically(
        postgres_session, slot_id=slot.id, application_id=application.id, actor=candidate, mode="text"
    )
    assert 0 <= interview.plan_seed < 2**31
    with pytest.raises(SlotConflictError, match="already has"):
        book_slot_atomically(postgres_session, slot_id=slot.id, application_id=application.id, actor=candidate)
    with pytest.raises(RuntimeError, match="appointment"):
        acquire_seat_and_start(postgres_session, interview, owner_label="test")
    slot.start_at = now - timedelta(minutes=5)
    with pytest.raises(RuntimeError, match="consent"):
        acquire_seat_and_start(postgres_session, interview, owner_label="test")
    postgres_session.add(ConsentRecord(user_id=candidate.id, application_id=application.id,
                                       consent_type="interview_text", granted=True))
    postgres_session.flush()
    acquire_seat_and_start(postgres_session, interview, owner_label="test")
    from app.api.v1.ws_live import _disconnect, _live_access
    from app.interview.tickets import consume_ws_ticket, issue_ws_ticket
    from app.security.sessions import create_session

    session = create_session(postgres_session, candidate)
    other = create_session(postgres_session, candidate)
    generation = interview.seat_generation
    raw = issue_ws_ticket(postgres_session, interview_id=interview.id, user_id=candidate.id,
                          session_id=session.record.id, seat_generation=generation)
    ticket = consume_ws_ticket(postgres_session, raw, interview.id)
    assert not consume_ws_ticket(postgres_session, raw, interview.id)
    assert not _live_access(postgres_session, other.raw_session_token, ticket, {"type": "auth"})
    assert _live_access(postgres_session, session.raw_session_token, ticket, {"type": "auth"})
    acquire_seat_and_start(postgres_session, interview, owner_label="new")
    _disconnect(postgres_session, interview.id, generation)
    assert interview.status == "in_progress"
    assert not _live_access(postgres_session, session.raw_session_token, ticket, {"type": "auth"})

    from contextlib import nullcontext

    from app.api.v1 import ws_live
    from app.config import get_settings

    # Use the fixture transaction for sequential TestClient frames.
    monkeypatch.setattr(ws_live, "SessionLocal", lambda: nullcontext(postgres_session))
    cfg = get_settings()
    postgres_client.cookies.set(cfg.cookie_name, session.raw_session_token)
    headers = {"x-csrf-token": session.raw_csrf_token, "origin": cfg.allowed_origins_list[0]}
    path = f"/v1/interviews/{interview.id}"
    first = postgres_client.post(path + "/ws-ticket", headers=headers).json()
    with postgres_client.websocket_connect(first["ws_path"], headers=headers) as socket:
        socket.send_json({"type": "auth", "ticket": first["ticket"]})
        assert socket.receive_json()["type"] == "auth_ok"
        socket.send_json({"type": "text_draft", "turn_seq": 1, "text": "synthetic"})
        assert socket.receive_json()["type"] == "transcript_draft"
        second = postgres_client.post(path + "/ws-ticket", headers=headers).json()
        assert second["seat_generation"] > first["seat_generation"]
    postgres_session.refresh(interview)
    assert interview.status == "in_progress"

    for status, seq in [("paused", 1), ("in_progress", 2)]:
        interview.status = status
        with pytest.raises(RuntimeError):
            confirm_candidate_turn(postgres_session, interview=interview, actor=candidate,
                                   turn_seq=seq, confirmed_text=answer)
    interview.question_plan_json = [{"primary_id": str(primary.id), "skill_key": primary.skill_key}]
    postgres_session.flush()

    command = path + "/turns/confirm"
    payload = {"turn_seq": 1, "confirmed_text": answer, "modality": "text", "lang_detected": "en"}
    headers["Idempotency-Key"] = "completed-interview-report-queue"
    response = postgres_client.post(command, json=payload, headers=headers)
    assert response.status_code == 200
    result = response.json()
    replay = postgres_client.post(command, json=payload, headers=headers)
    assert replay.status_code == 200 and replay.json() == result
    payload["confirmed_text"] = "conflict"
    assert postgres_client.post(command, json=payload, headers=headers).status_code == 409
    assert postgres_client.post(path + "/start", headers=headers).status_code == 409
    assert result["completed"] is True
    assert interview.status == "completed"
    assert application.status == "interviewed"
    report_job = postgres_session.scalar(
        select(JobQueueItem).where(
            JobQueueItem.job_type == "build_report",
            JobQueueItem.payload["interview_id"].as_string() == str(interview.id),
        )
    )
    assert report_job is not None
    assert report_job.status == "queued"
    assert report_job.payload["reason"] == "interview_completed"
    from fastapi import HTTPException

    from app.api.v1.deps import AuthContext
    from app.api.v1.hr import HRDecisionIn, record_hr_decision

    decision = HRDecisionIn(action="accept", reason="synthetic evidence", expected_application_version=application.version,
                            expected_report_version=1)
    context = AuthContext(hr, create_session(postgres_session, hr).record)
    with pytest.raises(HTTPException) as denied:
        record_hr_decision(application.id, decision, context, postgres_session)
    assert denied.value.detail == "complete_current_report_required"
    report = build_and_publish_report(postgres_session, interview.id)
    assert not report.coverage_complete
    with pytest.raises(HTTPException) as incomplete:
        record_hr_decision(application.id, decision, context, postgres_session)
    assert incomplete.value.detail == "complete_current_report_required"
    assert build_and_publish_report(postgres_session, interview.id).id == report.id
    original = uuid.UUID(result["turn_id"])
    confirm_candidate_turn(postgres_session, interview=interview, actor=candidate, turn_seq=1,
                           confirmed_text="revision", replaces_turn_id=original)
    assert not report.is_current
    with pytest.raises(RuntimeError, match="stale"):
        confirm_candidate_turn(postgres_session, interview=interview, actor=candidate, turn_seq=1,
                               confirmed_text="stale", replaces_turn_id=original)

    # Synthetic complete replacement to isolate the decision gate from scoring.
    revised = build_and_publish_report(postgres_session, interview.id)
    revised.status = "complete"
    revised.coverage_complete = True
    revised.total_score = 0.0
    postgres_session.flush()
    with pytest.raises(HTTPException) as stale:
        record_hr_decision(application.id, decision, context, postgres_session)
    assert stale.value.detail["code"] == "stale_report_revision"
    decision.expected_report_version = revised.report_version
    assert record_hr_decision(application.id, decision, context, postgres_session)["new_status"] == "offer"


def test_asvs5_postgres_append_only_and_system_decision_triggers(postgres_session):
    from app.db.models.applications import StatusHistory
    from app.db.models.ops import AuditLog, DeletionLedger
    from app.security.audit import log_event

    audit_row = log_event(
        postgres_session,
        action="synthetic_trigger_test",
        entity="test",
        actor_role="system",
        actor_pseudonym="worker_synthetic",
        commit=True,
    )
    with pytest.raises(DBAPIError):
        postgres_session.execute(
            text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"),
            {"id": audit_row.id},
        )
    postgres_session.rollback()
    with pytest.raises(DBAPIError):
        postgres_session.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": audit_row.id})
    postgres_session.rollback()
    with pytest.raises(DBAPIError):
        postgres_session.execute(text("TRUNCATE TABLE audit_log"))
    postgres_session.rollback()
    assert postgres_session.get(AuditLog, audit_row.id).action == "synthetic_trigger_test"

    ledger_row = DeletionLedger(
        entity_type="synthetic_test",
        entity_ref_hash="synthetic-ref-hash",
        reason="test-only",
    )
    postgres_session.add(ledger_row)
    postgres_session.flush()
    with pytest.raises(DBAPIError):
        postgres_session.execute(
            text("DELETE FROM deletion_ledger WHERE id = :id"),
            {"id": ledger_row.id},
        )
    postgres_session.rollback()
    with pytest.raises(DBAPIError):
        postgres_session.execute(text("TRUNCATE TABLE deletion_ledger"))
    postgres_session.rollback()

    postgres_session.add(
        StatusHistory(
            entity_type="application",
            entity_id=uuid.uuid4(),
            old_status="interviewed",
            new_status="rejected",
            actor_role="system",
            note="must be rejected by trigger",
        )
    )
    with pytest.raises(DBAPIError):
        postgres_session.flush()
    postgres_session.rollback()
    assert postgres_session.scalar(select(AuditLog.id).where(AuditLog.id == audit_row.id)) == audit_row.id


def test_asvs5_worker_lease_fencing_and_constraint_safe_failures(postgres_session):
    from app.db.models.ops import JobQueueItem
    from app.worker.queue import (
        claim_next_job,
        complete_job,
        enqueue_job,
        fail_job,
        heartbeat_job,
    )

    final_attempt = enqueue_job(
        postgres_session,
        "rag_index",
        {"source": "synthetic"},
        max_attempts=1,
    )
    claimed = claim_next_job(postgres_session, "worker-test", allowed_types=("rag_index",))
    assert claimed is not None and claimed.id == final_attempt.id
    assert claimed.status == "leased"
    assert not complete_job(postgres_session, claimed.id, "stale-worker", claimed.generation_token)
    assert not heartbeat_job(
        postgres_session,
        claimed.id,
        "worker-test",
        claimed.generation_token + 1,
    )
    assert heartbeat_job(
        postgres_session,
        claimed.id,
        "worker-test",
        claimed.generation_token,
    )
    status = fail_job(
        postgres_session,
        claimed.id,
        "worker-test",
        claimed.generation_token,
        "synthetic permanent failure",
    )
    assert status == "dead_letter"
    assert postgres_session.scalar(
        select(JobQueueItem.status).where(JobQueueItem.id == claimed.id)
    ) == "dead_letter"

    retryable = enqueue_job(
        postgres_session,
        "cleanup",
        {"source": "synthetic"},
        max_attempts=2,
    )
    retry_claim = claim_next_job(postgres_session, "worker-test", allowed_types=("cleanup",))
    assert retry_claim is not None and retry_claim.id == retryable.id
    retry_status = fail_job(
        postgres_session,
        retry_claim.id,
        "worker-test",
        retry_claim.generation_token,
        "synthetic transient failure",
    )
    assert retry_status == "queued"


@pytest.mark.parametrize("job_id", ("data_analyst", "backend_developer", "marketing_specialist"))
def test_pilot_seed_imports_published_bank_idempotently_and_checks_coverage(postgres_session, job_id):
    from app.db.models.identity import User
    from app.db.models.jobs import Job, JobSkill, QuestionBankItem
    from manage import _seed_pilot_question_bank
    from tests.pilot_helpers import load_pilot_job

    spec, bank, faq = load_pilot_job(job_id)
    hr_user = User(
        email=f"seed-{job_id}@example.invalid",
        full_name="Synthetic Seed HR",
        hashed_password="unused-test-hash",
        role="hr",
    )
    job = Job(
        job_id=job_id,
        title=spec["title"],
        title_ar=spec["title_ar"],
        tier="pilot",
        status="draft",
        version=spec.get("version", 1),
        min_skill_coverage=spec["min_skill_coverage"],
        spec=spec,
        public_faq=faq,
    )
    postgres_session.add_all([hr_user, job])
    postgres_session.flush()
    for order, skill in enumerate(spec["interview_skills"]):
        postgres_session.add(
            JobSkill(
                job_id=job_id,
                skill_key=skill["skill_key"],
                label_en=skill["label_en"],
                label_ar=skill["label_ar"],
                weight=skill["weight"],
                sort_order=order,
            )
        )
    postgres_session.flush()

    added, covered, errors = _seed_pilot_question_bank(postgres_session, job_id, bank, hr_user.id)
    assert added == len(bank["questions"])
    assert covered, errors

    added_again, covered_again, errors_again = _seed_pilot_question_bank(
        postgres_session,
        job_id,
        bank,
        hr_user.id,
    )
    assert added_again == 0
    assert covered_again, errors_again
    seeded_items = postgres_session.scalars(
        select(QuestionBankItem).where(QuestionBankItem.job_id == job_id)
    ).all()
    assert len(seeded_items) == len(bank["questions"])
    assert all(item.approved_by == hr_user.id and item.effective_from is not None for item in seeded_items)


def test_dev_interview_slot_seed_is_future_audited_and_idempotent(postgres_session):
    from app.db.models.identity import User
    from app.db.models.interviews import InterviewSlot
    from app.db.models.jobs import Job
    from app.db.models.ops import AuditLog
    from manage import _seed_dev_interview_slots

    job_id = "slot_seed_test"
    hr_user = User(
        email="slot-seed-hr@example.invalid",
        full_name="Synthetic Slot HR",
        hashed_password="unused-test-hash",
        role="hr",
    )
    job = Job(
        job_id=job_id,
        title="Synthetic Pilot",
        title_ar="وظيفة تجريبية",
        tier="pilot",
        status="active",
        version=1,
        min_skill_coverage=1,
        spec={},
        public_faq=[],
    )
    postgres_session.add_all([hr_user, job])
    postgres_session.flush()
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

    assert _seed_dev_interview_slots(postgres_session, [job_id], hr_user, now=now) == {job_id: 3}
    slots = postgres_session.scalars(
        select(InterviewSlot).where(InterviewSlot.job_id == job_id).order_by(InterviewSlot.start_at)
    ).all()
    assert len(slots) == 3
    assert all(slot.start_at > now and slot.start_at.utcoffset().total_seconds() == 0 for slot in slots)
    assert all(slot.booked_application_id is None for slot in slots)
    assert _seed_dev_interview_slots(postgres_session, [job_id], hr_user, now=now) == {job_id: 0}

    audit_rows = postgres_session.scalars(
        select(AuditLog).where(
            AuditLog.entity == "interview_slot",
            AuditLog.entity_id.in_([str(slot.id) for slot in slots]),
        )
    ).all()
    assert len(audit_rows) == 3
    assert all(row.actor_id == hr_user.id and row.actor_role == "hr" for row in audit_rows)


def test_seed_near_slots_command_is_dev_only(monkeypatch):
    from app import config
    from manage import _cmd_seed_near_slots

    settings = config.get_settings()
    monkeypatch.setattr(config, "get_settings", lambda: settings.model_copy(update={"app_env": "test"}))
    with pytest.raises(RuntimeError, match="only when APP_ENV=dev"):
        _cmd_seed_near_slots(None)


def test_near_interview_slot_seed_is_minute_aligned_audited_and_idempotent(postgres_session):
    from app.db.models.identity import User
    from app.db.models.interviews import InterviewSlot
    from app.db.models.jobs import Job
    from app.db.models.ops import AuditLog
    from manage import _seed_dev_near_interview_slots

    job_id = "near_slot_seed_test"
    hr_user = User(
        email="near-slot-seed-hr@example.invalid",
        full_name="Synthetic Near Slot HR",
        hashed_password="unused-test-hash",
        role="hr",
    )
    job = Job(
        job_id=job_id,
        title="Synthetic Pilot",
        title_ar="وظيفة تجريبية",
        tier="pilot",
        status="active",
        version=1,
        min_skill_coverage=1,
        spec={},
        public_faq=[],
    )
    now = datetime(2026, 12, 23, 12, 0, 37, tzinfo=UTC)
    existing_slot = InterviewSlot(
        job_id=job_id,
        start_at=datetime(2026, 12, 23, 12, 10, tzinfo=UTC),
        end_at=datetime(2026, 12, 23, 12, 55, tzinfo=UTC),
        interviewer_label="TawzeefAI + HR Panel",
    )
    postgres_session.add_all([hr_user, job])
    postgres_session.flush()
    postgres_session.add(existing_slot)
    postgres_session.flush()

    seeded = _seed_dev_near_interview_slots(postgres_session, [job_id], hr_user, now=now)
    entries = seeded[job_id]
    assert len(entries) == 4
    assert all(entry["created"] for entry in entries)
    assert [entry["start_at_utc"] for entry in entries] == [
        "2026-12-23T12:16:00+00:00",
        "2026-12-23T12:31:00+00:00",
        "2026-12-23T13:01:00+00:00",
        "2026-12-23T14:01:00+00:00",
    ]
    assert all(entry["start_at_egypt_utc_plus_2"].endswith("+02:00") for entry in entries)
    assert all(
        datetime.fromisoformat(entry["end_at_utc"]) - datetime.fromisoformat(entry["start_at_utc"])
        == timedelta(minutes=45)
        for entry in entries
    )
    assert postgres_session.get(InterviewSlot, existing_slot.id) is not None

    repeated = _seed_dev_near_interview_slots(postgres_session, [job_id], hr_user, now=now)[job_id]
    assert len(repeated) == 4
    assert all(not entry["created"] for entry in repeated)
    assert postgres_session.scalar(
        select(InterviewSlot.id).where(
            InterviewSlot.job_id == job_id,
            InterviewSlot.interviewer_label == "TawzeefAI Dev Near-Term Test Slot",
        )
    )

    audit_rows = postgres_session.scalars(
        select(AuditLog).where(
            AuditLog.entity == "interview_slot",
            AuditLog.entity_id.in_([entry["id"] for entry in entries]),
        )
    ).all()
    assert len(audit_rows) == 4
    assert all(row.actor_id == hr_user.id and row.actor_role == "hr" for row in audit_rows)
