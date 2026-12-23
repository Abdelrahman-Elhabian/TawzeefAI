"""TawzeefAI v1.0 FastAPI application factory, security middleware, error handlers, and router wiring."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1 import admin, applications, auditor, auth, bank, health, hr, interviews, jobs, rag, scheduling, ws_live
from app.config import get_settings

logger = logging.getLogger("tawzeefai")

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "media-src 'self' blob:; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    cfg = get_settings()
    docs_enabled = bool(cfg.enable_docs and cfg.app_env != "production")

    app = FastAPI(
        title="TawzeefAI API",
        version="1.0.0",
        description="Privacy-first recruitment & AI-assisted structured interview platform.",
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    # Strict CORS lock — allowlisted origins only (no wildcard with credentials).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-CSRF-Token",
            "Idempotency-Key",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        req_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        response.headers["Content-Security-Policy"] = _CSP_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if cfg.cookie_secure or cfg.app_env == "production":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"
        elif (
            request.url.path == "/"
            or request.url.path == "/favicon.ico"
            or request.url.path == "/favicon.svg"
            or request.url.path.startswith(("/js/", "/css/"))
        ):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        sanitized = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "invalid value")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={"detail": "validation_error", "errors": sanitized},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        req_id = getattr(request.state, "request_id", "unknown")
        logger.exception("Unhandled error [request_id=%s path=%s]", req_id, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "internal_server_error", "request_id": req_id},
        )

    # Health & readiness endpoints at root and under /v1.
    app.include_router(health.router)
    app.include_router(health.router, prefix="/v1")

    # Core v1 routers (each router declares its own /v1/... prefix).
    app.include_router(auth.router)
    app.include_router(jobs.router)
    app.include_router(applications.router)
    app.include_router(bank.router)
    app.include_router(scheduling.router)
    app.include_router(interviews.router)
    app.include_router(ws_live.router)
    app.include_router(rag.router)
    app.include_router(hr.router)
    app.include_router(admin.router)
    app.include_router(auditor.router)

    # Safe static UI mount (falls back cleanly when ui/ is absent).
    ui_dir: Path = Path(__file__).resolve().parent.parent / "ui"
    if ui_dir.is_dir():
        @app.get("/favicon.ico", include_in_schema=False)
        def favicon():
            return RedirectResponse("/favicon.svg", status_code=307)

        app.mount("/", StaticFiles(directory=str(ui_dir), html=True), name="ui")
    else:

        @app.get("/", include_in_schema=False)
        def root_placeholder():
            return {
                "service": "TawzeefAI",
                "version": "1.0.0",
                "status": "ok",
                "ui": "not_mounted",
            }

    return app


app = create_app()
