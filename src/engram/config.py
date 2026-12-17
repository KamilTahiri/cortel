"""Runtime configuration, read from environment variables with sane defaults.

Environment variables:
    ENGRAM_HOME     Base directory (default: the source checkout when run from one, otherwise
                    %LOCALAPPDATA%\\Engram on Windows and $XDG_DATA_HOME/engram elsewhere).
    ENGRAM_VAULT    Markdown vault directory (default: $HOME/vault).
    ENGRAM_DB       SQLite index path (default: $HOME/memory.db).
    ENGRAM_LIBRARY  Reference library of ingested documents (default: $HOME/library).
    ENGRAM_MODEL    fastembed model name (default: paraphrase-multilingual-MiniLM-L12-v2).
    ENGRAM_MODELS   Model cache directory (default: $HOME/.models).
    ENGRAM_EMBEDDER "fastembed" (default) or "hash" (offline fallback).
    ENGRAM_MIN_SIMILARITY  Cosine floor for vector-only hits (default: per model).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = PACKAGE_DIR / "assets"  # brain-mark.png/.ico, shipped inside the wheel
PROJECT_ROOT = PACKAGE_DIR.parents[1]  # the repository root for a source checkout (src/ layout)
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
        home = Path(env("HOME") or default_home()).expanduser()
        vault = Path(env("VAULT") or home / "vault").expanduser()
        db = Path(env("DB") or home / "memory.db").expanduser()
        models = Path(env("MODELS") or home / ".models").expanduser()
        library = Path(env("LIBRARY") or home / "library").expanduser()
        return cls(
            vault_dir=vault.resolve(),
            db_path=db.resolve(),
            model_name=env("MODEL") or DEFAULT_MODEL,
            models_dir=models.resolve(),
            embedder=(env("EMBEDDER") or "fastembed").lower(),
            min_similarity=_float_env("MIN_SIMILARITY"),
            library_dir=library.resolve(),
        )


def env(name: str) -> str:
    """ENGRAM_<name>, falling back to the pre-1.0 SECOND_BRAIN_<name> so existing MCP configs keep working."""
    return os.environ.get(f"ENGRAM_{name}") or os.environ.get(f"SECOND_BRAIN_{name}") or ""


def is_source_checkout(root: Path = PROJECT_ROOT) -> bool:
    return (root / "pyproject.toml").is_file() and (root / "src" / "engram").is_dir()


def user_data_dir() -> Path:
    """Per-user data folder: %LOCALAPPDATA%\\Engram on Windows, $XDG_DATA_HOME/engram elsewhere."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Engram"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "engram"


def default_home() -> Path:
    """The checkout itself during development; a per-user folder for wheel/uv tool/pipx installs, whose
    package directory lives in a site-packages that must never hold the vault."""
    return PROJECT_ROOT if is_source_checkout() else user_data_dir()


def _float_env(name: str) -> float | None:
    raw = env(name).strip()
    return float(raw) if raw else None
