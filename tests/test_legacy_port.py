from app.domain.access_control import check_application_access, has_permission
from app.domain.status_machine import can_transition, can_transition_interview, is_absence_rejection_allowed


def test_human_only_application_decisions_and_rejection_reason():
    assert can_transition("interviewed", "offer", "hr")[0]
    assert not can_transition("interviewed", "offer", "system")[0]
    assert not can_transition("hr_review", "rejected", "admin")[0]
    assert not can_transition("hr_review", "rejected", "hr")[0]
    assert can_transition("hr_review", "rejected", "hr", "Role requirements were not met.")[0]


def test_absence_and_interview_disconnect_never_auto_reject():
    assert not is_absence_rejection_allowed()
    assert can_transition_interview("in_progress", "disconnected", "system")[0]
    assert not can_transition("interview", "rejected", "system")[0]


def test_separation_of_duties_and_pseudonymized_auditor_permissions():
    assert not has_permission("admin", "applications:decide")
    assert not has_permission("admin", "applications:pii_read")
    assert not has_permission("auditor", "reports:read_assigned")
    assert has_permission("auditor", "audit:read_pseudonymized")
    assert has_permission("hr", "applications:decide")


def test_application_access_is_owner_or_assigned_hr_only():
    own = check_application_access(
        actor_role="candidate",
        actor_id="candidate-a",
        owner_candidate_id="candidate-a",
        job_id="data_analyst",
    )
    foreign = check_application_access(
        actor_role="candidate",
        actor_id="candidate-a",
        owner_candidate_id="candidate-b",
        job_id="data_analyst",
    )
    assigned = check_application_access(
        actor_role="hr",
        actor_id="hr-a",
        owner_candidate_id="candidate-b",
        job_id="data_analyst",
        assigned_job_ids=["data_analyst"],
    )
    unassigned = check_application_access(
        actor_role="hr",
        actor_id="hr-a",
        owner_candidate_id="candidate-b",
        job_id="data_analyst",
        assigned_job_ids=[],
    )
    assert own.allowed
    assert not foreign.allowed and foreign.status_code == 404
    assert assigned.allowed
    assert not unassigned.allowed and unassigned.status_code == 404
