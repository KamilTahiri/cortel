"""Runtime configuration, read from environment variables with sane defaults.

Environment variables:
    CORTEL_HOME     Base directory (default: the source checkout when run from one, otherwise
                    %LOCALAPPDATA%\\Cortel on Windows, ~/Library/Application Support/Cortel on macOS
                    and $XDG_DATA_HOME/cortel elsewhere).
    Every variable is also read under its pre-1.0 names, ENGRAM_* and SECOND_BRAIN_*, as a fallback.
    CORTEL_VAULT    Markdown vault directory (default: $HOME/vault).
    CORTEL_DB       SQLite index path (default: $HOME/memory.db).
    CORTEL_LIBRARY  Reference library of ingested documents (default: $HOME/library).
    CORTEL_MODEL    fastembed model name (default: paraphrase-multilingual-MiniLM-L12-v2).
    CORTEL_MODELS   Model cache directory (default: $HOME/.models).
    CORTEL_EMBEDDER "fastembed" (default) or "hash" (offline fallback).
    CORTEL_MIN_SIMILARITY  Cosine floor for vector-only hits (default: per model).
"""

from __future__ import annotations

import os
import sys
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


LEGACY_ENV_PREFIXES = ("ENGRAM", "SECOND_BRAIN")  # names used before the renames to Engram (0.9) and Cortel


def env(name: str) -> str:
    """CORTEL_<name>, falling back to the pre-1.0 ENGRAM_<name> and SECOND_BRAIN_<name> so existing MCP
    configs keep working."""
    for prefix in ("CORTEL", *LEGACY_ENV_PREFIXES):
        if value := os.environ.get(f"{prefix}_{name}"):
            return value
    return ""


def is_source_checkout(root: Path = PROJECT_ROOT) -> bool:
    return (root / "pyproject.toml").is_file() and (root / "src" / "cortel").is_dir()


def user_data_dir() -> Path:
    """Per-user data folder: %LOCALAPPDATA%\\Cortel on Windows, ~/Library/Application Support/Cortel on
    macOS, $XDG_DATA_HOME/cortel elsewhere. An install of 0.9 kept its data in %LOCALAPPDATA%\\Engram: that
    folder is used as long as no Cortel folder exists, so a vault is never left behind (or moved) silently."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        new, legacy = base / "Cortel", base / "Engram"
        return legacy if not new.exists() and (legacy / "vault").is_dir() else new
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Cortel"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "cortel"


def default_home() -> Path:
    """The checkout itself during development; a per-user folder for wheel/uv tool/pipx installs, whose
    package directory lives in a site-packages that must never hold the vault."""
    return PROJECT_ROOT if is_source_checkout() else user_data_dir()


def _float_env(name: str) -> float | None:
    raw = env(name).strip()
    return float(raw) if raw else None
