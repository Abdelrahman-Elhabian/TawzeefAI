"""Application settings via Pydantic v2 Settings with strict production safety guards."""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_DEV_DEFAULT_PEPPER = "dev-only-session-pepper-change-in-production-32bytes"
_DEV_DEFAULT_VAULT_KEY = base64.b64encode(b"dev-only-32-byte-vault-key-00000").decode("ascii")
_DEV_DEFAULT_SEED_PW = "ChangeMe123!"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core runtime
    app_env: Literal["dev", "test", "production"] = "dev"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"
    trust_proxy_headers: bool = False
    cookie_secure: bool = False
    enable_docs: bool = True

    # Database (PostgreSQL 16 + pgvector ONLY — no SQLite, no Supabase)
    database_url: str = "postgresql+psycopg://tawzeef:dev_local_pg_pass@localhost:5432/tawzeefai"
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Security & Vault
    session_pepper: str = _DEV_DEFAULT_PEPPER
    vault_master_key: str = _DEV_DEFAULT_VAULT_KEY
    vault_key_id: str = "v1"
    vault_dir: str = "./vault_data"
    tts_cache_dir: str = "./tts_cache"
    seed_password: str = _DEV_DEFAULT_SEED_PW
    require_mfa_for_staff: bool = False

    # Session lifetimes & login throttle
    candidate_session_ttl_hours: int = Field(default=24, ge=1, le=168)
    staff_idle_timeout_minutes: int = Field(default=15, ge=1, le=240)
    staff_max_session_hours: int = Field(default=8, ge=1, le=24)
    login_rate_limit_attempts: int = Field(default=5, ge=1, le=50)
    login_rate_limit_window_seconds: int = Field(default=300, ge=10, le=3600)

    # Upload & isolated extraction guards
    max_upload_mb: int = Field(default=5, ge=1, le=25)
    extract_timeout_seconds: int = Field(default=15, ge=2, le=60)
    extract_max_memory_mb: int = Field(default=512, ge=128, le=2048)
    docx_max_uncompressed_mb: int = Field(default=25, ge=1, le=100)
    docx_max_entries: int = Field(default=500, ge=10, le=5000)

    # AI Provider settings
    ai_mode: Literal["mock", "cloud_free", "local", "hybrid"] = "mock"
    llm_providers: str = "groq,gemini"
    llm_max_calls: int = Field(default=200, ge=0, le=100000)
    llm_cache_dir: str = ""
    llm_timeout_seconds: int = Field(default=20, ge=2, le=180)

    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    openrouter_api_key: str = ""
    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct:free"

    llama_cpp_url: str = "http://127.0.0.1:8081/v1"
    llama_cpp_model: str = "qwen3-4b-q4_k_m"
    local_ram_soft_limit_gb: float = 11.0
    local_ram_hard_limit_gb: float = 12.0

    # Embeddings: e5_onnx | hashed_bow (baseline benchmark only)
    embedding_provider: Literal["hashed_bow", "e5_onnx"] = "hashed_bow"
    e5_model_dir: str = "./models/multilingual-e5-small"

    # Speech-to-Text
    stt_provider: Literal["mock", "whisper_cpp", "groq_whisper"] = "mock"
    whisper_cpp_bin: str = "./bin/whisper-cli"
    whisper_model_path: str = "./models/ggml-small.bin"
    whisper_fallback_model_path: str = "./models/ggml-base.bin"

    # Text-to-Speech
    tts_provider: Literal["mock", "supertonic3"] = "mock"
    supertonic_model_dir: str = "./models/supertonic-3"
    supertonic_voice: str = "F1"
    supertonic_model_version: str = "3cadd1e"

    # Optional SMTP (disabled by default; zero PII ever included in emails)
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@tawzeef.example.com"

    # Worker settings
    worker_heartbeat_seconds: int = Field(default=15, ge=1, le=120)
    worker_lease_seconds: int = Field(default=60, ge=5, le=600)
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.05, le=30.0)

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def llm_provider_chain(self) -> list[str]:
        return [p.strip().lower() for p in self.llm_providers.split(",") if p.strip()]

    @property
    def cookie_name(self) -> str:
        # __Host- prefix requires Secure=true + Path=/ + no Domain; use host-only fallback in local HTTP dev/test.
        return "__Host-session" if self.cookie_secure or self.app_env == "production" else "tawzeef_session"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def resolve_path(self, raw: str) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @model_validator(mode="after")
    def validate_database_and_production(self) -> Settings:
        url_lower = self.database_url.lower()
        if url_lower.startswith("sqlite"):
            raise ValueError("SQLite is prohibited in TawzeefAI v1.0. Use PostgreSQL 16 + pgvector.")
        if not url_lower.startswith(("postgresql://", "postgresql+psycopg://", "postgresql+pg8000://")):
            raise ValueError(f"Unsupported database dialect in DATABASE_URL: {self.database_url.split(':', 1)[0]}")

        if self.app_env == "production":
            if self.session_pepper == _DEV_DEFAULT_PEPPER or len(self.session_pepper) < 32:
                raise ValueError("Production requires a strong SESSION_PEPPER (min 32 chars).")
            if self.vault_master_key == _DEV_DEFAULT_VAULT_KEY:
                raise ValueError("Production requires a unique base64 32-byte VAULT_MASTER_KEY.")
            if self.seed_password == _DEV_DEFAULT_SEED_PW:
                raise ValueError("Production refuses to start with the default SEED_PASSWORD.")
            if not self.cookie_secure:
                raise ValueError("Production requires COOKIE_SECURE=true for __Host-session cookies.")
            if not self.require_mfa_for_staff:
                raise ValueError("Production requires REQUIRE_MFA_FOR_STAFF=true.")
            if len(base64.b64decode(self.vault_master_key, validate=True)) != 32:
                raise ValueError("VAULT_MASTER_KEY must encode exactly 32 bytes")
            if self.ai_mode != "local":
                raise ValueError("Production requires AI_MODE=local")
            url = urlsplit(self.llama_cpp_url)
            if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "::1", "localhost"}
                    or url.username is not None or url.password is not None or url.query or url.fragment
                    or url.port == 0 or url.path.rstrip("/") != "/v1" or not self.llama_cpp_model.strip()):
                raise ValueError("Production requires a loopback llama.cpp /v1 endpoint and model")
            if self.embedding_provider != "e5_onnx":
                raise ValueError("Production requires EMBEDDING_PROVIDER=e5_onnx")
            if self.stt_provider != "whisper_cpp":
                raise ValueError("Production requires STT_PROVIDER=whisper_cpp")
            if self.enable_docs:
                raise ValueError("Production should disable public /docs (ENABLE_DOCS=false).")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
