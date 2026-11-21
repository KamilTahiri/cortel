from pathlib import Path

import pytest

from second_brain.parser import read_raw


def _ids(results):
    return [r["id"] for r in results]


def test_superseded_memory_hidden_by_default(brain):
    old = brain.write_memory(
        title="Cache asset metadata in memory",
        type="decision",
        project="polyforge",
        summary="Keep asset metadata in an in-process dict for fast lookups.",
        body="We cache asset metadata in a Python dict keyed by asset path.",
        tags=["caching", "assets"],
    )
    new = brain.supersede_memory(
        old["id"],
        title="Use SQLite FTS5 for asset metadata",
        summary="Switched from in-memory caching to SQLite FTS5 for asset metadata to avoid RAM spikes.",
        body="In-memory caching blew past 2 GB above 10k assets. SQLite FTS5 keeps RAM flat.",
        tags=["sqlite", "caching", "assets"],
    )
    assert new["status"] == "superseded"
    assert new["old_id"] == old["id"]
    new_id = new["new_id"]
    assert new_id.startswith("dec_")

    default = _ids(brain.search_index("asset metadata caching"))
    assert new_id in default
    assert old["id"] not in default

    history = _ids(brain.search_index("asset metadata caching", include_history=True))
    assert old["id"] in history and new_id in history

    # Markdown is the source of truth: the old file's frontmatter was rewritten.
    meta, _ = read_raw(Path(old["filepath"]))
    assert meta["status"] == "superseded"
    assert meta["superseded_by"] == new_id
    new_meta, _ = read_raw(Path(new["filepath"]))
    assert new_meta["supersedes"] == old["id"]
    assert new_meta["project"] == "polyforge" and new_meta["type"] == "decision"

    # read_memory warns and points to the replacement.
    [old_read] = brain.read_memory([old["id"]])
    assert old_read["status"] == "superseded"
    assert new_id in old_read["warning"]
    [new_read] = brain.read_memory([new_id])
    assert "warning" not in new_read
    assert "SQLite FTS5 keeps RAM flat" in new_read["body"]


def test_graph_hides_history_unless_requested(brain):
    old = brain.write_memory("Old auth flow", "architecture", "app", "Session cookies.", "Body.")
    new = brain.supersede_memory(old["id"], "New auth flow", "JWT access tokens.", "Body.")
    assert brain.traverse_graph(new["new_id"]) == []
    linked = brain.traverse_graph(new["new_id"], include_history=True)
    assert [(n["id"], n["relation_type"], n["status"]) for n in linked] == [
        (old["id"], "supersedes", "superseded")
    ]


def test_cannot_supersede_twice(brain):
    old = brain.write_memory("A", "note", "p", "s", "b")
    brain.supersede_memory(old["id"], "B", "s", "b")
    with pytest.raises(ValueError, match="superseded"):
        brain.supersede_memory(old["id"], "C", "s", "b")


def test_write_memory_validates(brain):
    with pytest.raises(ValueError):
        brain.write_memory("T", "not-a-type", "p", "s", "b")
    res = brain.write_memory("T", "note", "p", "s", "b", relates_to=["dec_000000"])
    assert "warnings" in res and "dec_000000" in res["warnings"][0]
    assert brain.read_memory(["nope_123456"]) == [{"id": "nope_123456", "error": "not found"}]


def test_search_index_reports_supersedes_links(brain):
    old = brain.write_memory("Session cookie auth", "architecture", "app",
                             "Authenticate users with server-side session cookies.", "Body.")
    new = brain.supersede_memory(old["id"], "JWT auth", "Authenticate users with JWT access tokens.", "Body.")
    new_id = new["new_id"]

    default = {r["id"]: r for r in brain.search_index("authenticate users")}
    assert default[new_id]["supersedes"] == old["id"]
    assert "superseded_by" not in default[new_id]

    history = {r["id"]: r for r in brain.search_index("authenticate users", include_history=True)}
    assert history[new_id]["supersedes"] == old["id"]
    assert "superseded_by" not in history[new_id]  # unset links are omitted, not null
    assert "supersedes" not in history[old["id"]]
    assert history[old["id"]]["superseded_by"] == new_id
    assert history[old["id"]]["status"] == "superseded" and "status" not in history[new_id]

    plain = brain.write_memory("Unrelated note", "note", "app", "Authenticate users note.", "Body.")
    assert "supersedes" not in {r["id"]: r for r in brain.search_index("authenticate users")}[plain["id"]]


def test_traverse_follows_supersede_edges_both_ways(brain):
    old = brain.write_memory("Old flow", "workflow", "app", "Old way.", "Body.")
    new = brain.supersede_memory(old["id"], "New flow", "New way.", "Body.")
    from_old = brain.traverse_graph(old["id"], include_history=True)
    assert [(n["id"], n["relation_type"], n["direction"]) for n in from_old] == [
        (new["new_id"], "superseded_by", "out")
    ]
    # Following from the superseded memory still reaches its (active) replacement by default.
    assert [n["id"] for n in brain.traverse_graph(old["id"])] == [new["new_id"]]
    # Depth 2 does not loop back through the reverse edge.
    assert [n["id"] for n in brain.traverse_graph(new["new_id"], depth=2, include_history=True)] == [old["id"]]
