"""Health, readiness, and public metadata endpoints."""

from __future__ import annotations

from typing import Annotated

import httpx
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
        if int(db.scalar(text("SHOW server_version_num"))) // 10000 != 16:
            response.status_code = 503
            return {"ready": False, "reason": "postgresql16_required"}
        has_vector = db.execute(text("SELECT count(*) FROM pg_extension WHERE extname='vector'")).scalar() == 1
        if not has_vector:
            response.status_code = 503
            return {"ready": False, "reason": "pgvector_extension_missing"}
    except Exception:
        response.status_code = 503
        return {"ready": False, "reason": "database_unavailable"}

    cfg = get_settings()
    if cfg.embedding_provider == "e5_onnx":
        directory = cfg.resolve_path(cfg.e5_model_dir)
        if not all((directory / name).is_file() and (directory / name).stat().st_size
                   for name in ("model.onnx", "tokenizer.json")):
            response.status_code = 503
            return {"ready": False, "reason": "e5_assets_missing"}
    if cfg.ai_mode == "local":
        try:
            models = httpx.get(cfg.llama_cpp_url.rstrip("/") + "/models", timeout=2, trust_env=False)
            models.raise_for_status()
            if not any(item["id"] == cfg.llama_cpp_model for item in models.json()["data"]):
                raise ValueError("model missing")
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            response.status_code = 503
            return {"ready": False, "reason": "llama_cpp_model_unavailable"}
    return {"ready": True, "database": "postgresql16", "pgvector": True}
