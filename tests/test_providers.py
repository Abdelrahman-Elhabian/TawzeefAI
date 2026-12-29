import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ai.embeddings.provider import get_embedding_provider
from app.ai.stt.provider import get_stt_provider
from app.ai.tts.provider import Supertonic3TTSProvider
from app.config import get_settings


def test_missing_assets_raise(monkeypatch, tmp_path):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "stt_provider", "whisper_cpp")
    monkeypatch.setattr(cfg, "whisper_cpp_bin", str(tmp_path / "missing"))
    monkeypatch.setattr(cfg, "e5_model_dir", str(tmp_path))
    with pytest.raises(RuntimeError, match="whisper"):
        get_stt_provider()
    with pytest.raises(RuntimeError, match="E5"):
        get_embedding_provider("e5_onnx")


def test_offline_cache_contract(monkeypatch, tmp_path):
    class FakeSDK:
        def __init__(self, **kwargs):
            assert kwargs["model"] == "supertonic-3" and kwargs["auto_download"] is False

        def get_voice_style(self, voice):
            return voice

        def synthesize(self, text, voice_style, lang):
            return lang.encode(), None

        def save_audio(self, wav, path):
            Path(path).write_bytes(wav)

    monkeypatch.setitem(sys.modules, "supertonic", SimpleNamespace(TTS=FakeSDK))
    monkeypatch.setattr(get_settings(), "tts_cache_dir", str(tmp_path))
    provider = Supertonic3TTSProvider()
    prompts = [("job", lang, "prompt") for lang in ("en", "ar")]
    assert provider.precache(prompts) == 2
    assert provider.precache(prompts) == 0
    assert provider.synthesize_approved_prompt("prompt", lang="ar", job_id="job").audio_bytes == b"ar"
    assert not provider.synthesize_approved_prompt("prompt", lang="en", job_id="other").available
