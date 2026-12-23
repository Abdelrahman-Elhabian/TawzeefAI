"""Strictly read-only auditor endpoints: pseudonymized audit_log, chain verification, export, deletion_ledger, status_history, and k-anonymous fairness aggregates."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, require_roles
from app.db.models.applications import Application, CVScore, StatusHistory
from app.db.models.interviews import Interview
from app.db.models.ops import AuditCheckpoint, AuditLog, DeletionLedger
from app.db.session import get_db
from app.security.audit import verify_audit_chain

router = APIRouter(prefix="/v1/auditor", tags=["auditor"])

_MIN_K_ANONYMITY = 5


def _serialize_audit_row(row: AuditLog) -> dict:
    # Pseudonymized strictly: actor_id UUID is NEVER exposed to auditor.
    return {
        "id": row.id,
        "ts": row.ts.isoformat(),
        "actor_pseudonym": row.actor_pseudonym,
        "actor_role": row.actor_role,
        "action": row.action,
        "entity": row.entity,
        "entity_id": row.entity_id,
        "purpose": row.purpose,
        "details": row.details,
        "prev_hash": row.prev_hash,
        "row_hash": row.row_hash,
    }


@router.get("/audit-log")
def list_audit_log(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
    action: str | None = None,
    entity: str | None = None,
    actor_role: str | None = None,
    before_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if entity:
        stmt = stmt.where(AuditLog.entity == entity)
    if actor_role:
        stmt = stmt.where(AuditLog.actor_role == actor_role)
    if before_id is not None:
        stmt = stmt.where(AuditLog.id < before_id)
    rows = db.scalars(stmt).all()
    return {
        "items": [_serialize_audit_row(r) for r in rows],
        "next_before_id": rows[-1].id if len(rows) == limit else None,
    }


@router.get("/audit-log/verify")
def verify_audit_log_chain(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
):
    valid, count_or_bad_id, message = verify_audit_chain(db)
    latest_cp = db.scalar(select(AuditCheckpoint).order_by(AuditCheckpoint.id.desc()).limit(1))
    return {
        "valid": valid,
        "checked_or_bad_id": count_or_bad_id,
        "message": message,
        "latest_checkpoint": (
            {
                "id": latest_cp.id,
                "last_audit_id": latest_cp.last_audit_id,
                "chain_hash": latest_cp.chain_hash,
                "created_at": latest_cp.created_at.isoformat(),
            }
            if latest_cp
            else None
        ),
    }


@router.get("/audit-log/export")
def export_audit_log(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
    fmt: Annotated[str, Query(pattern="^(ndjson|json)$")] = "ndjson",
    limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.asc()).limit(limit)).all()
    payload = [_serialize_audit_row(r) for r in rows]
    if fmt == "json":
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        media_type = "application/json"
        filename = "audit_log_export.json"
    else:
        content = "\n".join(json.dumps(item, ensure_ascii=False) for item in payload)
        media_type = "application/x-ndjson"
        filename = "audit_log_export.ndjson"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/checkpoints")
def list_audit_checkpoints(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    rows = db.scalars(select(AuditCheckpoint).order_by(AuditCheckpoint.id.desc()).limit(limit)).all()
    return [
        {
            "id": cp.id,
            "last_audit_id": cp.last_audit_id,
            "chain_hash": cp.chain_hash,
            "created_at": cp.created_at.isoformat(),
        }
        for cp in rows
    ]


@router.get("/deletion-ledger")
def list_deletion_ledger(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    rows = db.scalars(select(DeletionLedger).order_by(DeletionLedger.deleted_at.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "entity_type": r.entity_type,
            "entity_ref_hash": r.entity_ref_hash,
            "reason": r.reason,
            "deleted_at": r.deleted_at.isoformat(),
        }
        for r in rows
    ]


@router.get("/status-history")
def list_status_history(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
    entity_type: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    stmt = select(StatusHistory).order_by(StatusHistory.created_at.desc()).limit(limit)
    if entity_type:
        stmt = stmt.where(StatusHistory.entity_type == entity_type)
    rows = db.scalars(stmt).all()
    return [
        {
            "id": str(h.id),
            "entity_type": h.entity_type,
            "entity_id": str(h.entity_id),
            "old_status": h.old_status,
            "new_status": h.new_status,
            "actor_role": h.actor_role,
            "note": h.note,
            "created_at": h.created_at.isoformat(),
        }
        for h in rows
    ]


@router.get("/fairness-aggregates")
def fairness_aggregates(
    ctx: Annotated[AuthContext, Depends(require_roles("auditor"))],
    db: Annotated[Session, Depends(get_db)],
):
    """K-anonymous (min cell >= 5) fairness/integrity aggregates with zero PII or individual records."""
    system_terminal_violations = int(
        db.scalar(
            select(func.count(StatusHistory.id)).where(
                StatusHistory.entity_type == "application",
                StatusHistory.actor_role == "system",
                StatusHistory.new_status.in_(("rejected", "offer", "hired")),
            )
        )
        or 0
    )

    def _suppress(raw_map: dict[str, int]) -> dict[str, int | str]:
        return {k: (v if v >= _MIN_K_ANONYMITY else f"<{_MIN_K_ANONYMITY}") for k, v in raw_map.items()}

    app_by_status = {
        str(st): int(cnt)
        for st, cnt in db.execute(
            select(Application.status, func.count(Application.id))
            .where(Application.deleted_at.is_(None))
            .group_by(Application.status)
        ).all()
    }
    int_by_status = {
        str(st): int(cnt)
        for st, cnt in db.execute(select(Interview.status, func.count(Interview.id)).group_by(Interview.status)).all()
    }

    scores = list(db.scalars(select(CVScore.total).where(CVScore.is_current.is_(True))).all())
    buckets = {"0-39": 0, "40-59": 0, "60-79": 0, "80-100": 0}
    for s in scores:
        if s < 40:
            buckets["0-39"] += 1
        elif s < 60:
            buckets["40-59"] += 1
        elif s < 80:
            buckets["60-79"] += 1
        else:
            buckets["80-100"] += 1

    return {
        "k_anonymity_min_cell": _MIN_K_ANONYMITY,
        "system_terminal_decision_violations": system_terminal_violations,
        "applications_by_status": _suppress(app_by_status),
        "interviews_by_status": _suppress(int_by_status),
        "cv_score_distribution": _suppress(buckets),
        "total_scored_applications": len(scores) if len(scores) >= _MIN_K_ANONYMITY else f"<{_MIN_K_ANONYMITY}",
    }
