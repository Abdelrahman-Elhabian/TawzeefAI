"""Health, readiness, and public metadata endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health():
    cfg = get_settings()
    return {"status": "ok", "version": "1.0.0", "ai_mode": cfg.ai_mode}


@router.get("/ready")
def ready(response: Response, db: Annotated[Session, Depends(get_db)]):
    try:
        db.execute(text("SELECT 1"))
        has_vector = db.execute(text("SELECT count(*) FROM pg_extension WHERE extname='vector'")).scalar() == 1
        if not has_vector:
            response.status_code = 503
            return {"ready": False, "reason": "pgvector_extension_missing"}
        return {"ready": True, "database": "postgresql16", "pgvector": True}
    except Exception:
        response.status_code = 503
        return {"ready": False, "reason": "database_unavailable"}
