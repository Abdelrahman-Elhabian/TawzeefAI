"""Independent state machines for Applications and Interviews.

Hard guarantee: neither the `system` actor nor any worker/model can transition an application to
`rejected`, `offer`, or `hired`. Technical interview failures NEVER overwrite `application.status`.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    candidate = "candidate"
    employee = "employee"
    hr = "hr"
    admin = "admin"
    auditor = "auditor"
    system = "system"  # Internal orchestrator/worker actor; never a login role


HR_DECISION_ROLES = frozenset({Role.hr.value})
# Note: admin does NOT inherit HR decision permissions (separation of duties!).


class ApplicationStatus(StrEnum):
    applied = "applied"
    uploading = "uploading"
    cv_rejected = "cv_rejected"
    parsed = "parsed"
    parse_failed = "parse_failed"
    screened = "screened"
    hr_review = "hr_review"
    shortlisted = "shortlisted"
    interview_invited = "interview_invited"
    interview = "interview"
    interviewed = "interviewed"
    clarification = "clarification"
    offer = "offer"
    hired = "hired"
    rejected = "rejected"
    withdrawn = "withdrawn"


class InterviewStatus(StrEnum):
    scheduled = "scheduled"
    ready = "ready"
    in_progress = "in_progress"
    paused = "paused"
    disconnected = "disconnected"
    interrupted = "interrupted"
    completed = "completed"
    cancelled = "cancelled"
    withdrawn = "withdrawn"
    needs_reschedule = "needs_reschedule"


APPLICATION_TRANSITIONS: dict[str, frozenset[str]] = {
    "applied": frozenset({"uploading", "parsed", "parse_failed", "cv_rejected", "withdrawn"}),
    "uploading": frozenset({"parsed", "parse_failed", "cv_rejected", "applied", "withdrawn"}),
    "cv_rejected": frozenset({"applied", "uploading", "withdrawn"}),
    "parse_failed": frozenset({"applied", "uploading", "withdrawn"}),
    "parsed": frozenset({"screened", "withdrawn"}),
    "screened": frozenset({"shortlisted", "hr_review", "withdrawn"}),
    "hr_review": frozenset({"shortlisted", "clarification", "rejected", "withdrawn"}),
    "shortlisted": frozenset({"interview_invited", "interview", "clarification", "rejected", "withdrawn"}),
    "interview_invited": frozenset({"interview", "clarification", "rejected", "withdrawn"}),
    "interview": frozenset({"interviewed", "clarification", "rejected", "withdrawn"}),
    "interviewed": frozenset({"clarification", "offer", "hired", "rejected", "withdrawn"}),
    "clarification": frozenset({"hr_review", "shortlisted", "interview_invited", "interviewed", "offer", "rejected", "withdrawn"}),
    "offer": frozenset({"hired", "rejected", "withdrawn"}),
    "hired": frozenset(),
    "rejected": frozenset(),
    "withdrawn": frozenset(),
}

INTERVIEW_TRANSITIONS: dict[str, frozenset[str]] = {
    "scheduled": frozenset({"ready", "in_progress", "cancelled", "withdrawn", "needs_reschedule"}),
    "ready": frozenset({"in_progress", "cancelled", "withdrawn", "needs_reschedule"}),
    "in_progress": frozenset({"paused", "disconnected", "interrupted", "completed", "withdrawn", "needs_reschedule"}),
    "paused": frozenset({"in_progress", "disconnected", "interrupted", "needs_reschedule", "withdrawn", "cancelled"}),
    "disconnected": frozenset({"in_progress", "interrupted", "needs_reschedule", "withdrawn", "cancelled"}),
    "interrupted": frozenset({"in_progress", "needs_reschedule", "completed", "withdrawn", "cancelled"}),
    "needs_reschedule": frozenset({"scheduled", "cancelled", "withdrawn"}),
    "completed": frozenset(),
    "cancelled": frozenset({"needs_reschedule"}),
    "withdrawn": frozenset(),
}

HUMAN_ONLY_APP_TARGETS = frozenset({"rejected", "offer", "hired"})


def can_transition(
    old: str,
    new: str,
    actor_role: str,
    reason: str | None = None,
) -> tuple[bool, str]:
    """Validate an application status edge, actor authorization, and mandatory rejection reason."""
    allowed_targets = APPLICATION_TRANSITIONS.get(old, frozenset())
    if new not in allowed_targets:
        return False, f"application transition {old} -> {new} is not allowed"

    if new in HUMAN_ONLY_APP_TARGETS and actor_role not in HR_DECISION_ROLES:
        return False, f"only assigned HR can move an application to '{new}'"

    if new == "rejected" and not (reason and reason.strip()):
        return False, "a rejection requires a written reason"

    if old == "hr_review" and new in ("shortlisted", "clarification") and actor_role not in HR_DECISION_ROLES:
        return False, "only assigned HR can move an application out of hr_review"

    if new == "withdrawn" and actor_role not in (Role.candidate.value, Role.hr.value):
        return False, "only the candidate or HR can withdraw an application"

    return True, "ok"


def can_transition_interview(
    old: str,
    new: str,
    actor_role: str,
    reason: str | None = None,
) -> tuple[bool, str]:
    """Validate an independent interview session transition. Never mutates application.status."""
    allowed_targets = INTERVIEW_TRANSITIONS.get(old, frozenset())
    if new not in allowed_targets:
        return False, f"interview transition {old} -> {new} is not allowed"

    if actor_role == Role.auditor.value:
        return False, "auditor role is read-only"

    if new == "cancelled" and actor_role not in (Role.hr.value, Role.candidate.value, Role.system.value):
        return False, "role cannot cancel interview"

    if new == "withdrawn" and actor_role not in (Role.candidate.value, Role.hr.value):
        return False, "only the candidate or HR can withdraw an interview"

    return True, "ok"


def is_absence_rejection_allowed() -> bool:
    """Explicit policy constant: technical drops or no-shows NEVER auto-reject."""
    return False
