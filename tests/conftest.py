import logging
import os
import time
from pathlib import Path

import pytest

from second_brain.brain import Brain
from second_brain.config import DEFAULT_MODEL, Settings
from second_brain.embeddings import FastEmbedEmbedder, HashEmbedder

logging.basicConfig(level=logging.INFO)


@pytest.fixture(scope="session")
def embedder():
    """Real local model when available; deterministic hash fallback otherwise
    (set SECOND_BRAIN_TEST_EMBEDDER=hash to force it)."""
    if os.environ.get("SECOND_BRAIN_TEST_EMBEDDER", "").lower() == "hash":
        return HashEmbedder()
    try:
        emb = FastEmbedEmbedder(DEFAULT_MODEL, Settings.from_env().models_dir)
        emb.embed_query("warm up")
        return emb
    except Exception as exc:  # no disk / no network for the first download
        logging.warning("fastembed unavailable (%s); tests use the hash embedder", exc)
        return HashEmbedder()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(vault_dir=(tmp_path / "vault").resolve(), db_path=(tmp_path / "memory.db").resolve())


@pytest.fixture
def brain(settings, embedder):
    b = Brain(settings, embedder=embedder)
    yield b
    b.close()


def wait_for(predicate, timeout: float = 10.0, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError("condition not met within timeout")
