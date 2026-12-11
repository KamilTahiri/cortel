"""v0.4.2 regressions: the `bug` type alias and embedding the baseline anchors only once."""

import pytest

from second_brain.brain import Brain
from second_brain.database import BASELINE_ANCHORS
from second_brain.embeddings import HashEmbedder
from second_brain.models import normalize_type


def test_bug_alias_saves_as_bugfix(brain):
    res = brain.write_memory("Crash on start", "bug", "p", "Root cause of a crash.", "Body.")
    assert res["status"] == "created" and res["id"].startswith("bug_")
    assert brain.read_memory([res["id"]])[0]["type"] == "bugfix"
    assert brain.write_memory("Other", " Bug ", "p", "Another crash.", "Body.")["status"] == "created"
    assert normalize_type("BUGFIX") == "bugfix" and normalize_type(None) == ""


def test_unknown_type_still_rejected(brain):
    with pytest.raises(ValueError, match="invalid type 'bugs'"):
        brain.write_memory("X", "bugs", "p", "S.", "B.")


class _CountingEmbedder(HashEmbedder):
    """Hash embedder with a (permissive) baseline gate, counting anchor embeddings."""
    def __init__(self):
        super().__init__()
        self.min_similarity = None
        self.min_margin = -1.0  # baselines are computed, but never filter a hit out
        self.anchor_calls = 0

    def embed_query(self, text):
        if text in BASELINE_ANCHORS:
            self.anchor_calls += 1
        return super().embed_query(text)


def test_anchor_embeddings_survive_vector_changes(settings):
    emb = _CountingEmbedder()
    b = Brain(settings, embedder=emb)
    try:
        first = b.write_memory("Alpha gateway", "note", "p", "Alpha gateway timeout.", "Alpha body.")
        assert b.search_index("alpha gateway")
        assert emb.anchor_calls == len(BASELINE_ANCHORS)

        second = b.write_memory("Beta queue", "note", "p", "Beta queue backlog.", "Beta body.")
        assert b.db._baselines is None  # the write still invalidates the baselines ...
        assert any(r["id"] == second["id"] for r in b.search_index("beta queue backlog"))
        assert emb.anchor_calls == len(BASELINE_ANCHORS)  # ... but anchors are not re-embedded
        assert {first["id"], second["id"]} <= set(b.db._baselines)  # recomputed for the new vector
    finally:
        b.close()
