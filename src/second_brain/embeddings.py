"""Local embedding backends. No network calls except the one-time model download."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from pathlib import Path
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)

_MODEL_DIMS = {
    "BAAI/bge-small-en-v1.5": 384,
    "sentence-transformers/all-MiniLM-L6-v2": 384,
    "BAAI/bge-base-en-v1.5": 768,
}


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


def _normalize(m: np.ndarray) -> np.ndarray:
    m = np.asarray(m, dtype=np.float32)
    norms = np.linalg.norm(m, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return m / norms


class FastEmbedEmbedder:
    """fastembed (ONNX, CPU). The model is loaded lazily on first use."""

    def __init__(self, model_name: str, cache_dir: Path | None = None):
        self.name = model_name
        self._cache_dir = cache_dir
        self._model = None
        self._lock = threading.Lock()
        self._dim = _MODEL_DIMS.get(model_name)

    def _load(self):
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                kwargs = {"model_name": self.name}
                if self._cache_dir is not None:
                    self._cache_dir.mkdir(parents=True, exist_ok=True)
                    kwargs["cache_dir"] = str(self._cache_dir)
                log.info("loading embedding model %s", self.name)
                self._model = TextEmbedding(**kwargs)
        return self._model

    @property
    def dim(self) -> int:
        if self._dim is None:
            self._dim = int(self.embed_query("dimension probe").shape[0])
        return self._dim

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        model = self._load()
        return _normalize(np.stack(list(model.passage_embed(texts))))

    def embed_query(self, text: str) -> np.ndarray:
        model = self._load()
        return _normalize(np.stack(list(model.query_embed([text]))))[0]


class HashEmbedder:
    """Deterministic feature-hashing embedder: an offline fallback with no model download.

    It only captures lexical overlap, so semantic recall is weaker than fastembed.
    """

    def __init__(self, dim: int = 384):
        self.name = f"hash-{dim}"
        self.dim = dim

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        tokens = re.findall(r"\w+", text.lower())
        grams = tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:])]
        for tok in grams:
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "little")
            v[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        return v

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return _normalize(np.stack([self._vec(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return _normalize(self._vec(text)[None, :])[0]


def make_embedder(kind: str, model_name: str, cache_dir: Path | None = None) -> Embedder:
    if kind == "hash":
        return HashEmbedder()
    try:
        import fastembed  # noqa: F401
    except ImportError:
        log.warning("fastembed not installed; falling back to the hash embedder")
        return HashEmbedder()
    return FastEmbedEmbedder(model_name, cache_dir)
