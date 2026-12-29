import base64
import os

import pytest
from fastapi import Response
from pydantic import ValidationError

from app.api.v1.health import ready
from app.config import Settings, get_settings


def production(**overrides):
    inputs = dict(app_env="production", cookie_secure=True, require_mfa_for_staff=True,
                  session_pepper=os.urandom(32).hex(), seed_password=os.urandom(16).hex(),
                  vault_master_key=base64.b64encode(os.urandom(32)).decode(), enable_docs=False,
                  ai_mode="local", embedding_provider="e5_onnx", stt_provider="whisper_cpp")
    return Settings(_env_file=None, **(inputs | overrides))


@pytest.mark.parametrize("override", [
    {"ai_mode": "hybrid"}, {"ai_mode": "cloud_free"}, {"ai_mode": "mock"},
    {"llama_cpp_url": "http://localhost.example/v1"}, {"llama_cpp_url": "http://remote@localhost/v1"},
    {"llama_cpp_model": " "}, {"embedding_provider": "hashed_bow"}, {"vault_master_key": "AAAA"},
    {"stt_provider": "groq_whisper"}, {"stt_provider": "mock"},
])
def test_production(override):
    assert production().ai_mode == "local"
    with pytest.raises(ValidationError):
        production(**override)


def test_ready(postgres_session, monkeypatch, tmp_path):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "ai_mode", "mock")
    monkeypatch.setattr(cfg, "embedding_provider", "hashed_bow")
    assert ready(Response(), postgres_session)["ready"]
    monkeypatch.setattr(cfg, "embedding_provider", "e5_onnx")
    monkeypatch.setattr(cfg, "e5_model_dir", str(tmp_path))
    response = Response()
    assert ready(response, postgres_session)["reason"] == "e5_assets_missing"
    assert response.status_code == 503

    import httpx

    monkeypatch.setattr(cfg, "embedding_provider", "hashed_bow")
    monkeypatch.setattr(cfg, "ai_mode", "local")
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(
        200, request=httpx.Request("GET", cfg.llama_cpp_url), json={"data": []}))
    assert ready(Response(), postgres_session)["reason"] == "llama_cpp_model_unavailable"


def test_wrong_pg_version():
    class OlderServer:
        def scalar(self, _query):
            return "150004"

    assert ready(Response(), OlderServer())["reason"] == "postgresql16_required"
