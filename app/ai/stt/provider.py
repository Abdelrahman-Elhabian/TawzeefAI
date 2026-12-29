"""Speech-to-Text providers: local whisper.cpp (multilingual, no auto-translate), optional consented Groq Whisper, and mock.

Privacy guarantee: raw PCM16 audio stays in memory only and is zeroed/wiped immediately after transcription or cancel.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import get_settings


def wipe_pcm_buffer(buf: bytearray | None) -> None:
    """Overwrite mutable PCM16 audio buffer with zeros immediately after use."""
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0
    buf.clear()


def pcm16_to_wav_bytes(pcm16: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return out.getvalue()


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    lang_detected: str
    model_id: str
    confidence_flags: list[str] = field(default_factory=list)


class STTProvider(ABC):
    model_id: str = "base"

    @abstractmethod
    def transcribe(
        self,
        pcm16: bytearray,
        *,
        lang_hint: str = "mixed",
        glossary_terms: list[str] | None = None,
        cloud_consent: bool = False,
    ) -> TranscriptionResult:
        raise NotImplementedError


class MockSTTProvider(STTProvider):
    model_id = "mock_stt"

    def transcribe(
        self,
        pcm16: bytearray,
        *,
        lang_hint: str = "mixed",
        glossary_terms: list[str] | None = None,
        cloud_consent: bool = False,
    ) -> TranscriptionResult:
        try:
            byte_len = len(pcm16)
            if byte_len < 320:
                return TranscriptionResult(
                    text="",
                    lang_detected=lang_hint if lang_hint in ("ar", "en") else "mixed",
                    model_id=self.model_id,
                    confidence_flags=["empty_or_too_short_audio"],
                )
            duration_s = round(byte_len / 32000.0, 2)
            sample_term = glossary_terms[0] if glossary_terms else "SQL"
            if lang_hint == "ar":
                txt = f"[نص تجريبي محلي {duration_s}ث] أراجع البيانات باستخدام {sample_term} وأتحقق من التكرار."
            elif lang_hint == "en":
                txt = f"[Mock transcript {duration_s}s] I would validate row counts and check {sample_term} keys before aggregating."
            else:
                txt = f"[Mock AR/EN {duration_s}s] هقارن عدد الصفوف قبل وبعد {sample_term} and check duplicate IDs."
            return TranscriptionResult(
                text=txt,
                lang_detected=lang_hint if lang_hint in ("ar", "en") else "mixed",
                model_id=self.model_id,
                confidence_flags=["mock_stt_verify_text"],
            )
        finally:
            wipe_pcm_buffer(pcm16)


class WhisperCppSTTProvider(STTProvider):
    """Local multilingual whisper.cpp runner (ggml-small.bin default, ggml-base.bin fallback).

    Never uses English-only models and never passes --translate (preserves original AR/EN/code-switched text).
    """

    def __init__(self, bin_path: Path | None = None, model_path: Path | None = None, fallback_model: Path | None = None):
        cfg = get_settings()
        self.bin_path = bin_path or cfg.resolve_path(cfg.whisper_cpp_bin)
        self.model_path = model_path or cfg.resolve_path(cfg.whisper_model_path)
        self.fallback_model = fallback_model or cfg.resolve_path(cfg.whisper_fallback_model_path)
        self.model_id = f"whisper.cpp:{self.model_path.name}"

    @property
    def available(self) -> bool:
        return self.bin_path.is_file() and (self.model_path.is_file() or self.fallback_model.is_file())

    def _pick_model(self) -> Path:
        target = self.model_path if self.model_path.is_file() else self.fallback_model
        if ".en." in target.name or target.name.endswith(".en.bin"):
            raise ValueError("English-only Whisper models are prohibited; use multilingual ggml-small/base.bin")
        return target

    def transcribe(
        self,
        pcm16: bytearray,
        *,
        lang_hint: str = "mixed",
        glossary_terms: list[str] | None = None,
        cloud_consent: bool = False,
    ) -> TranscriptionResult:
        wav_path: str | None = None
        try:
            if not self.available:
                raise RuntimeError("whisper.cpp binary or multilingual model weights are not installed")
            model = self._pick_model()
            wav_bytes = pcm16_to_wav_bytes(bytes(pcm16))
            # Temporary file on tmpfs/restricted mode 0600, always deleted in finally block
            fd, wav_path = tempfile.mkstemp(dir="/dev/shm" if os.name == "posix" else None, prefix="twz_stt_", suffix=".wav")
            os.chmod(wav_path, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(wav_bytes)
            lang_arg = lang_hint if lang_hint in ("ar", "en") else "auto"
            cmd = [
                str(self.bin_path),
                "-m", str(model),
                "-f", wav_path,
                "-l", lang_arg,
                "-t", "2",
                "--no-timestamps",
            ]
            if glossary_terms:
                cmd += ["--prompt", ", ".join(glossary_terms[:20])]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"whisper.cpp failed with exit {proc.returncode}")
            text = proc.stdout.strip()
            flags = ["contains_numbers_verify"] if any(ch.isdigit() for ch in text) else []
            return TranscriptionResult(
                text=text,
                lang_detected=lang_arg,
                model_id=f"whisper.cpp:{model.name}",
                confidence_flags=flags,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("whisper.cpp timed out") from exc
        finally:
            wipe_pcm_buffer(pcm16)
            if wav_path and os.path.exists(wav_path):
                try:
                    os.unlink(wav_path)
                except OSError:
                    pass


class GroqWhisperSTTProvider(STTProvider):
    """Optional cloud_free dev STT adapter (ONLY when AI_MODE=cloud_free AND candidate explicitly consents)."""

    model_id = "groq:whisper-large-v3-turbo"

    def transcribe(
        self,
        pcm16: bytearray,
        *,
        lang_hint: str = "mixed",
        glossary_terms: list[str] | None = None,
        cloud_consent: bool = False,
    ) -> TranscriptionResult:
        try:
            cfg = get_settings()
            if cfg.ai_mode != "cloud_free":
                raise PermissionError("Groq Whisper is only allowed when AI_MODE=cloud_free")
            if not cloud_consent:
                raise PermissionError("Candidate did not consent to cloud speech transcription")
            if not cfg.groq_api_key or cfg.groq_api_key.startswith("your-"):
                raise RuntimeError("GROQ_API_KEY missing")
            wav_bytes = pcm16_to_wav_bytes(bytes(pcm16))
            data: dict[str, str] = {"model": "whisper-large-v3-turbo", "response_format": "json"}
            if lang_hint in ("ar", "en"):
                data["language"] = lang_hint
            if glossary_terms:
                data["prompt"] = ", ".join(glossary_terms[:20])
            with httpx.Client(timeout=30) as client:
                resp = client.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {cfg.groq_api_key}"},
                    data=data,
                    files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                )
            if resp.status_code >= 400:
                raise RuntimeError(f"groq_whisper_http_{resp.status_code}")
            text = (resp.json().get("text") or "").strip()
            flags = ["contains_numbers_verify"] if any(ch.isdigit() for ch in text) else []
            return TranscriptionResult(
                text=text,
                lang_detected=lang_hint if lang_hint in ("ar", "en") else "mixed",
                model_id=self.model_id,
                confidence_flags=flags,
            )
        finally:
            wipe_pcm_buffer(pcm16)


def get_stt_provider() -> STTProvider:
    cfg = get_settings()
    choice = cfg.stt_provider.lower()
    if choice == "whisper_cpp":
        local = WhisperCppSTTProvider()
        if not local.available:
            raise RuntimeError("whisper.cpp executable or model missing")
        return local
    if choice == "groq_whisper" and cfg.ai_mode == "cloud_free" and cfg.groq_api_key:
        return GroqWhisperSTTProvider()
    if choice == "mock" and cfg.ai_mode == "mock":
        return MockSTTProvider()
    raise RuntimeError(f"STT unavailable for {choice} in {cfg.ai_mode} mode")
