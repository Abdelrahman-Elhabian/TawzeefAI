"""Pluggable LLM provider layer (cloud_free chain, local llama.cpp Qwen3-4B, hybrid, mock).

Guarantees:
- Reads model names from env (`GROQ_MODEL`, `GEMINI_MODEL`, `OPENROUTER_MODEL`, `LLAMA_CPP_MODEL`).
- Strict Pydantic JSON validation + max 1 retry with validation error.
- Call cap (`LLM_MAX_CALLS`) and disk cache for repeatable non-PII eval runs.
- Clear fallback metadata (`used_llm`, `model_id`, `prompt_version`, `fallback_reason`, latency & tokens).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised when no LLM provider succeeds or validation fails after retry."""


@dataclass
class LLMCallMeta:
    used_llm: bool
    model_id: str
    provider: str
    prompt_version: str
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cached: bool = False
    fallback_reason: str | None = None


def _extract_json_block(raw: str) -> str:
    text = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", text, re.DOTALL)
    if m:
        return m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def generate_text(self, system: str, user: str, *, max_tokens: int = 800, json_mode: bool = False) -> tuple[str, str]:
        """Return (text, model_id)."""


class MockLLMProvider(LLMProvider):
    name = "mock"

    def generate_text(self, system: str, user: str, *, max_tokens: int = 800, json_mode: bool = False) -> tuple[str, str]:
        raise LLMError("mock_mode_deterministic_fallback")


class OpenAICompatibleLLMProvider(LLMProvider):
    """Shared client for Groq (groq.com), OpenRouter free tier, and local llama.cpp server."""

    def __init__(self, *, name: str, base_url: str, api_key: str, model: str, timeout: int = 20, extra_headers: dict | None = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.extra_headers = extra_headers or {}

    def generate_text(self, system: str, user: str, *, max_tokens: int = 800, json_mode: bool = False) -> tuple[str, str]:
        if self.name != "llama_cpp" and (not self.api_key or self.api_key.startswith("your-")):
            raise LLMError(f"{self.name}_api_key_missing")
        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key and not self.api_key.startswith("your-"):
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.0,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.name == "llama_cpp":
            # Disable Qwen3 extended thinking on CPU-only host
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        try:
            with httpx.Client(timeout=self.timeout, trust_env=self.name != "llama_cpp") as client:
                resp = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            if resp.status_code >= 400:
                raise LLMError(f"{self.name}_http_{resp.status_code}")
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return text, f"{self.name}:{self.model}"
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"{self.name}_{type(exc).__name__}") from exc


class GeminiRESTLLMProvider(LLMProvider):
    """Google Gemini Flash free-tier REST adapter (no heavy SDK lock-in)."""

    name = "gemini"

    def __init__(self, *, api_key: str, model: str, timeout: int = 20):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def generate_text(self, system: str, user: str, *, max_tokens: int = 800, json_mode: bool = False) -> tuple[str, str]:
        if not self.api_key or self.api_key.startswith("your-"):
            raise LLMError("gemini_api_key_missing")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        gen_cfg: dict = {"temperature": 0.0, "maxOutputTokens": max_tokens}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": gen_cfg,
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, headers={"x-goog-api-key": self.api_key}, json=payload)
            if resp.status_code >= 400:
                raise LLMError(f"gemini_http_{resp.status_code}")
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
            return text, f"gemini:{self.model}"
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"gemini_{type(exc).__name__}") from exc


class LLMRouter:
    """Routes requests across configured providers with call cap, cache, and 1-retry JSON validation."""

    def __init__(
        self,
        providers: list[LLMProvider] | None = None,
        *,
        max_calls: int | None = None,
        cache_dir: Path | None = None,
    ):
        cfg = get_settings()
        self.providers = providers if providers is not None else self._build_providers()
        self.max_calls = cfg.llm_max_calls if max_calls is None else max_calls
        raw_cache = str(cache_dir) if cache_dir else cfg.llm_cache_dir
        self.cache_dir = Path(raw_cache) if raw_cache else None
        self._calls = 0
        self._lock = threading.Lock()

    def _build_providers(self) -> list[LLMProvider]:
        cfg = get_settings()
        mode = cfg.ai_mode
        if mode == "mock":
            return [MockLLMProvider()]

        chain: list[LLMProvider] = []
        if mode in ("local", "hybrid"):
            chain.append(
                OpenAICompatibleLLMProvider(
                    name="llama_cpp",
                    base_url=cfg.llama_cpp_url,
                    api_key="local",
                    model=cfg.llama_cpp_model,
                    timeout=cfg.llm_timeout_seconds,
                )
            )
        if mode in ("cloud_free", "hybrid"):
            for pname in cfg.llm_provider_chain:
                if pname == "groq":
                    chain.append(
                        OpenAICompatibleLLMProvider(
                            name="groq",
                            base_url="https://api.groq.com/openai/v1",
                            api_key=cfg.groq_api_key,
                            model=cfg.groq_model,
                            timeout=cfg.llm_timeout_seconds,
                        )
                    )
                elif pname == "gemini":
                    chain.append(
                        GeminiRESTLLMProvider(
                            api_key=cfg.gemini_api_key,
                            model=cfg.gemini_model,
                            timeout=cfg.llm_timeout_seconds,
                        )
                    )
                elif pname == "openrouter":
                    chain.append(
                        OpenAICompatibleLLMProvider(
                            name="openrouter",
                            base_url="https://openrouter.ai/api/v1",
                            api_key=cfg.openrouter_api_key,
                            model=cfg.openrouter_model,
                            timeout=cfg.llm_timeout_seconds,
                            extra_headers={"X-Title": "TawzeefAI"},
                        )
                    )
        return chain or [MockLLMProvider()]

    def _cache_key(self, system: str, user: str, schema_name: str) -> str:
        return hashlib.sha256(f"{schema_name}|{system}|{user}".encode()).hexdigest()

    def _read_cache(self, key: str) -> dict | None:
        if not self.cache_dir:
            return None
        path = self.cache_dir / f"{key}.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return None

    def _write_cache(self, key: str, data: dict) -> None:
        if not self.cache_dir:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def _consume_budget(self) -> None:
        with self._lock:
            if self.max_calls > 0 and self._calls >= self.max_calls:
                raise LLMError("llm_call_cap_reached")
            self._calls += 1

    def complete_text(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 400,
        json_mode: bool = False,
        cacheable: bool = False,
        prompt_version: str = "v1",
    ) -> tuple[str, LLMCallMeta]:
        t0 = time.monotonic()
        ckey = self._cache_key(system, user, "text") if cacheable else None
        if ckey and (cached := self._read_cache(ckey)):
            return cached["text"], LLMCallMeta(
                used_llm=True,
                model_id=cached["model_id"],
                provider=cached.get("provider", "cache"),
                prompt_version=prompt_version,
                latency_ms=0,
                tokens_in=_estimate_tokens(system + user),
                tokens_out=_estimate_tokens(cached["text"]),
                cached=True,
            )

        last_err = "no_providers"
        for provider in self.providers:
            if isinstance(provider, MockLLMProvider):
                last_err = "mock_mode"
                continue
            try:
                self._consume_budget()
                text, model_id = provider.generate_text(system, user, max_tokens=max_tokens, json_mode=json_mode)
                latency = int((time.monotonic() - t0) * 1000)
                if ckey:
                    self._write_cache(ckey, {"text": text, "model_id": model_id, "provider": provider.name})
                return text, LLMCallMeta(
                    used_llm=True,
                    model_id=model_id,
                    provider=provider.name,
                    prompt_version=prompt_version,
                    latency_ms=latency,
                    tokens_in=_estimate_tokens(system + user),
                    tokens_out=_estimate_tokens(text),
                )
            except LLMError as exc:
                last_err = str(exc)
        raise LLMError(last_err)

    def complete_json(
        self,
        system: str,
        user: str,
        schema: type[T],
        *,
        max_tokens: int = 800,
        cacheable: bool = False,
        prompt_version: str = "v1",
    ) -> tuple[T, LLMCallMeta]:
        """Request strict Pydantic JSON with max 1 retry supplying the validation error."""
        prompt = f"{system}\nRespond ONLY with a single valid JSON object matching this schema: {json.dumps(schema.model_json_schema())}"
        attempt_user = user
        last_error = "unknown"
        for attempt in range(2):
            text, meta = self.complete_text(
                prompt,
                attempt_user,
                max_tokens=max_tokens,
                json_mode=True,
                cacheable=cacheable and attempt == 0,
                prompt_version=prompt_version,
            )
            try:
                raw_json = _extract_json_block(text)
                parsed = schema.model_validate_json(raw_json)
                return parsed, meta
            except (ValidationError, ValueError) as exc:
                last_error = f"json_validation_error:{type(exc).__name__}"
                if attempt == 0:
                    attempt_user = (
                        f"{user}\n\nYour previous output failed schema validation: {str(exc)[:300]}. "
                        "Fix it and output ONLY valid JSON."
                    )
        raise LLMError(last_error)


_default_llm: LLMRouter | None = None


def get_llm() -> LLMRouter:
    global _default_llm
    if _default_llm is None:
        _default_llm = LLMRouter()
    return _default_llm


def reset_llm_cache() -> None:
    global _default_llm
    _default_llm = None
