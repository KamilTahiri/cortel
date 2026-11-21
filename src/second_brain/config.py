"""Runtime configuration, read from environment variables with sane defaults.

Environment variables:
    SECOND_BRAIN_HOME     Base directory (default: the project root).
    SECOND_BRAIN_VAULT    Markdown vault directory (default: $HOME/vault).
    SECOND_BRAIN_DB       SQLite index path (default: $HOME/memory.db).
    SECOND_BRAIN_LIBRARY  Reference library of ingested documents (default: $HOME/library).
    SECOND_BRAIN_MODEL    fastembed model name (default: paraphrase-multilingual-MiniLM-L12-v2).
    SECOND_BRAIN_MODELS   Model cache directory (default: $HOME/.models).
    SECOND_BRAIN_EMBEDDER "fastembed" (default) or "hash" (offline fallback).
    SECOND_BRAIN_MIN_SIMILARITY  Cosine floor for vector-only hits (default: per model).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Multilingual (~50 languages: Dutch, English and mixed NL/EN), 384-dim, 0.22 GB quantized ONNX.
# Chosen over bge-small-en-v1.5 (English only), multilingual-e5-small and potion-multilingual
# by an EN/NL/mixed benchmark; see README "Embedding model".
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


@dataclass(frozen=True)
class Settings:
    vault_dir: Path
    db_path: Path
    model_name: str = DEFAULT_MODEL
    models_dir: Path | None = None
    embedder: str = "fastembed"
    min_similarity: float | None = None
    library_dir: Path | None = None

    @property
    def library_path(self) -> Path:
        """Ingested reference documents (PDF/HTML/text), kept apart from the vault."""
        return self.library_dir or self.vault_dir.parent / "library"

    @classmethod
    def from_env(cls) -> "Settings":
        home = Path(os.environ.get("SECOND_BRAIN_HOME", PROJECT_ROOT)).expanduser()
        vault = Path(os.environ.get("SECOND_BRAIN_VAULT", home / "vault")).expanduser()
        db = Path(os.environ.get("SECOND_BRAIN_DB", home / "memory.db")).expanduser()
        models = Path(os.environ.get("SECOND_BRAIN_MODELS", home / ".models")).expanduser()
        library = Path(os.environ.get("SECOND_BRAIN_LIBRARY", home / "library")).expanduser()
        return cls(
            vault_dir=vault.resolve(),
            db_path=db.resolve(),
            model_name=os.environ.get("SECOND_BRAIN_MODEL", DEFAULT_MODEL),
            models_dir=models.resolve(),
            embedder=os.environ.get("SECOND_BRAIN_EMBEDDER", "fastembed").lower(),
            min_similarity=_float_env("SECOND_BRAIN_MIN_SIMILARITY"),
            library_dir=library.resolve(),
        )


def _float_env(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else None
