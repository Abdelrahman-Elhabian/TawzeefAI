from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests.pilot_helpers import PILOT_JOB_IDS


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
