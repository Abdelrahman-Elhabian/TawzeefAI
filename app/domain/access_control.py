"""Pure domain RBAC matrix, separation of duties, job-assignment guards, and IDOR policy."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from app.domain.status_machine import Role

Permission = Literal[
    "applications:create",
    "applications:read_own",
    "applications:read_assigned",
    "applications:decide",
    "applications:pii_read",
    "jobs:read_public",
    "jobs:manage",
    "bank:read_full",
    "bank:manage",
    "bank:publish",
    "interviews:participate",
    "interviews:schedule",
    "reports:read_assigned",
    "reports:override",
    "rag:candidate_public",
    "rag:hr_internal",
    "rag:reindex",
    "admin:users",
    "admin:assignments",
    "admin:ops",
    "audit:read_hr",
    "audit:read_pseudonymized",
]

# Strict separation of duties:
# - admin manages accounts, assignments, indexes, and ops — does NOT inherit HR decisions, PII read, or candidate reports!
# - hr accesses ONLY assigned jobs, evidence, reports, PII (purpose-logged), and hiring decisions.
# - auditor sees pseudonymized audit events ONLY (no CVs, no transcripts, no decisions).
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    Role.candidate.value: frozenset({
        "applications:create",
        "applications:read_own",
        "jobs:read_public",
        "interviews:participate",
        "rag:candidate_public",
    }),
    Role.employee.value: frozenset({
        "jobs:read_public",
        "rag:candidate_public",
        "rag:hr_internal",
    }),
    Role.hr.value: frozenset({
        "jobs:read_public",
        "jobs:manage",
        "applications:read_assigned",
        "applications:decide",
        "applications:pii_read",
        "bank:read_full",
        "bank:manage",
        "bank:publish",
        "interviews:schedule",
        "reports:read_assigned",
        "reports:override",
        "rag:candidate_public",
        "rag:hr_internal",
        "audit:read_hr",
    }),
    Role.admin.value: frozenset({
        "jobs:read_public",
        "rag:reindex",
        "admin:users",
        "admin:assignments",
        "admin:ops",
        "audit:read_pseudonymized",
    }),
    Role.auditor.value: frozenset({
        "audit:read_pseudonymized",
    }),
}


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    status_code: int  # 200 | 403 | 404 (use 404 to prevent IDOR enumeration!)
    reason: str


def has_permission(role: str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def check_application_access(
    *,
    actor_role: str,
    actor_id: str,
    owner_candidate_id: str,
    job_id: str,
    assigned_job_ids: Iterable[str] = (),
) -> AccessDecision:
    """Enforce ownership for candidates (404 on mismatch to block enumeration) and assignment for HR."""
    if actor_role == Role.candidate.value:
        if str(actor_id) == str(owner_candidate_id):
            return AccessDecision(True, 200, "owner")
        return AccessDecision(False, 404, "not_owner")
    if actor_role == Role.hr.value:
        if job_id in set(assigned_job_ids):
            return AccessDecision(True, 200, "assigned_hr")
        return AccessDecision(False, 404, "not_assigned_job")
    return AccessDecision(False, 403, "forbidden_role")


def check_job_assignment(actor_role: str, job_id: str, assigned_job_ids: Iterable[str]) -> AccessDecision:
    if actor_role == Role.hr.value:
        if job_id in set(assigned_job_ids):
            return AccessDecision(True, 200, "assigned_hr")
        return AccessDecision(False, 403, "job_not_assigned")
    return AccessDecision(False, 403, "forbidden_role")
