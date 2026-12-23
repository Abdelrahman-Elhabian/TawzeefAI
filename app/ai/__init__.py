"""Pluggable AI provider layer."""

from app.ai.embeddings.provider import (
    EMBED_DIM,
    EmbeddingProvider,
    HashedBowEmbeddingProvider,
    MultilingualE5OnnxProvider,
    cosine_similarity,
    get_embedding_provider,
)
from app.ai.llm.provider import LLMCallMeta, LLMError, LLMProvider, LLMRouter, get_llm
from app.ai.stt.provider import (
    GroqWhisperSTTProvider,
    MockSTTProvider,
    STTProvider,
    TranscriptionResult,
    WhisperCppSTTProvider,
    get_stt_provider,
    wipe_pcm_buffer,
)
from app.ai.tts.provider import (
    Supertonic3TTSProvider,
    SynthesisResult,
    TextOnlyFallbackTTSProvider,
    TTSProvider,
    get_tts_provider,
    tts_cache_key,
)

__all__ = [
    "EMBED_DIM",
    "EmbeddingProvider",
    "GroqWhisperSTTProvider",
    "HashedBowEmbeddingProvider",
    "LLMCallMeta",
    "LLMError",
    "LLMProvider",
    "LLMRouter",
    "MockSTTProvider",
    "MultilingualE5OnnxProvider",
    "STTProvider",
    "Supertonic3TTSProvider",
    "SynthesisResult",
    "TTSProvider",
    "TextOnlyFallbackTTSProvider",
    "TranscriptionResult",
    "WhisperCppSTTProvider",
    "cosine_similarity",
    "get_embedding_provider",
    "get_llm",
    "get_stt_provider",
    "get_tts_provider",
    "tts_cache_key",
    "wipe_pcm_buffer",
]
