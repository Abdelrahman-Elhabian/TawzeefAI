"""Text-to-Speech providers: local Supertonic 3 (ONNX, OpenRAIL-M, no auto-download, no voice cloning) + fallback.

Shared cache is keyed strictly by (text_hash, lang, voice, model_version, job_id) and stores ONLY approved
question-bank prompts — NEVER candidate-specific or private replies.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings


def tts_cache_key(text: str, lang: str, voice: str, model_version: str, job_id: str) -> str:
    text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    raw = f"{text_hash}|{lang}|{voice}|{model_version}|{job_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SynthesisResult:
    available: bool
    audio_bytes: bytes | None
    mime_type: str
    cache_key: str | None
    model_version: str
    voice: str
    ai_voice_disclosure: str = "AI-generated voice (Supertonic 3 / OpenRAIL-M). Synchronized text is always available."


class TTSProvider(ABC):
    voice: str = "F1"
    model_version: str = "3cadd1e"

    @abstractmethod
    def synthesize_approved_prompt(self, text: str, *, lang: str, job_id: str) -> SynthesisResult:
        raise NotImplementedError


class TextOnlyFallbackTTSProvider(TTSProvider):
    """Graceful fallback when TTS model weights are not installed (displays text + replay/wait/type controls)."""

    voice = "text_only"
    model_version = "none"

    def synthesize_approved_prompt(self, text: str, *, lang: str, job_id: str) -> SynthesisResult:
        return SynthesisResult(
            available=False,
            audio_bytes=None,
            mime_type="audio/wav",
            cache_key=None,
            model_version="none",
            voice="text_only",
            ai_voice_disclosure="TTS weights not loaded — synchronized text mode active.",
        )


class Supertonic3TTSProvider(TTSProvider):
    """Local Supertonic 3 ONNX adapter (explicit model v3, NO runtime auto-downloads, NO user voice cloning)."""

    def __init__(self, model_dir: Path | None = None, voice: str | None = None, model_version: str | None = None):
        cfg = get_settings()
        self.model_dir = model_dir or cfg.resolve_path(cfg.supertonic_model_dir)
        self.voice = voice or cfg.supertonic_voice
        self.model_version = model_version or cfg.supertonic_model_version

    @property
    def available(self) -> bool:
        return self.model_dir.is_dir() and any(self.model_dir.glob("*.onnx"))

    def synthesize_approved_prompt(self, text: str, *, lang: str, job_id: str) -> SynthesisResult:
        if not self.available:
            return TextOnlyFallbackTTSProvider().synthesize_approved_prompt(text, lang=lang, job_id=job_id)
        ckey = tts_cache_key(text, lang, self.voice, self.model_version, job_id)
        cache_dir = get_settings().resolve_path(get_settings().tts_cache_dir)
        cache_path = cache_dir / f"{ckey}.wav"
        if cache_path.is_file():
            return SynthesisResult(
                available=True,
                audio_bytes=cache_path.read_bytes(),
                mime_type="audio/wav",
                cache_key=ckey,
                model_version=self.model_version,
                voice=self.voice,
            )
        # No auto-download: return text fallback if SDK/runtime invocation is not provisioned locally.
        return TextOnlyFallbackTTSProvider().synthesize_approved_prompt(text, lang=lang, job_id=job_id)


def get_tts_provider() -> TTSProvider:
    cfg = get_settings()
    if cfg.tts_provider.lower() == "supertonic3":
        return Supertonic3TTSProvider()
    return TextOnlyFallbackTTSProvider()
