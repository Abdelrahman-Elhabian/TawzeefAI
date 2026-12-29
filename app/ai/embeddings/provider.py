"""Embedding providers: intfloat/multilingual-e5-small (ONNX CPU, 384-d) and hashed_bow baseline."""

from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np

from app.config import get_settings

EMBED_DIM = 384
_TOK_RE = re.compile(r"\w+", re.UNICODE)


def l2_normalize(vec: list[float] | np.ndarray) -> list[float]:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return [float(x) for x in arr.tolist()]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    return float(np.dot(va, vb) / denom) if denom > 0.0 else 0.0


class EmbeddingProvider(ABC):
    model_id: str = "base"
    dim: int = EMBED_DIM

    @abstractmethod
    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        raise NotImplementedError


class HashedBowEmbeddingProvider(EmbeddingProvider):
    """Deterministic 384-d hashed bag-of-words baseline ONLY for offline CI and retrieval benchmarking."""

    model_id = "hashed_bow_384"
    dim = EMBED_DIM

    def _encode_one(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        tokens = _TOK_RE.findall((text or "").lower())
        for tok in tokens:
            h = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "big") % self.dim
            sign = 1.0 if (h[4] & 1) == 0 else -1.0
            vec[idx] += sign
        # Also hash character trigrams for light Arabic/English morphological overlap
        joined = " ".join(tokens)
        for i in range(max(0, len(joined) - 2)):
            tri = joined[i : i + 3]
            h = hashlib.blake2b(tri.encode("utf-8"), digest_size=4).digest()
            idx = int.from_bytes(h, "big") % self.dim
            vec[idx] += 0.25
        norm = math.sqrt(float(np.dot(vec, vec)))
        if norm > 0:
            vec /= norm
        return [float(x) for x in vec.tolist()]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._encode_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode_one(text)


class MultilingualE5OnnxProvider(EmbeddingProvider):
    """Local CPU-only intfloat/multilingual-e5-small via ONNX Runtime + tokenizers (384-d, AR+EN).

    Uses `query: ` and `passage: ` prefixes, masked mean pooling, and L2 normalization.
    Lazy-loaded and unloadable to stay within the 11 GB RAM budget on CPU hosts.
    """

    model_id = "intfloat/multilingual-e5-small@onnx"
    dim = EMBED_DIM

    def __init__(self, model_dir: Path | None = None):
        cfg = get_settings()
        self.model_dir = model_dir or cfg.resolve_path(cfg.e5_model_dir)
        self._session = None
        self._tokenizer = None

    @property
    def available(self) -> bool:
        return (self.model_dir / "model.onnx").is_file() and (self.model_dir / "tokenizer.json").is_file()

    def _ensure_loaded(self) -> None:
        if self._session is not None and self._tokenizer is not None:
            return
        if not self.available:
            raise RuntimeError(
                f"multilingual-e5-small ONNX files missing in {self.model_dir} (need model.onnx and tokenizer.json)"
            )
        import onnxruntime as ort
        from tokenizers import Tokenizer

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(self.model_dir / "model.onnx"),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=512)
        self._tokenizer.enable_padding(pad_id=1, pad_token="<pad>")

    def unload(self) -> None:
        self._session = None
        self._tokenizer = None

    def _encode_batch(self, prefixed: list[str]) -> list[list[float]]:
        if not prefixed:
            return []
        self._ensure_loaded()
        assert self._tokenizer is not None and self._session is not None
        encodings = self._tokenizer.encode_batch(prefixed)
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        feed = {"input_ids": input_ids, "attention_mask": attention_mask}
        input_names = {inp.name for inp in self._session.get_inputs()}
        if "token_type_ids" in input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)
        token_embeddings = self._session.run(None, feed)[0]  # (B, T, 384)
        mask_expanded = np.expand_dims(attention_mask, axis=-1).astype(np.float32)
        summed = np.sum(token_embeddings * mask_expanded, axis=1)
        counts = np.clip(np.sum(mask_expanded, axis=1), a_min=1e-9, a_max=None)
        pooled = summed / counts
        return [l2_normalize(row) for row in pooled]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode_batch([f"passage: {t}" for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._encode_batch([f"query: {text}"])[0]


def get_embedding_provider(kind: str | None = None) -> EmbeddingProvider:
    choice = (kind or get_settings().embedding_provider).strip().lower()
    if choice == "e5_onnx":
        e5 = MultilingualE5OnnxProvider()
        if e5.available:
            return e5
        raise RuntimeError("E5 model.onnx and tokenizer.json required")
    if choice == "hashed_bow":
        return HashedBowEmbeddingProvider()
    raise ValueError(f"unsupported embedding provider: {choice}")
