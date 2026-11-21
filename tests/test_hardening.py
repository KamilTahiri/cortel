"""Frontmatter preservation, YAML normalisation, stale rows, in-place rebuild, archive,
link resolution in search and compact MCP payloads."""

import json
from pathlib import Path

import pytest

from second_brain.brain import Brain
from second_brain.cli import rebuild
from second_brain.parser import read_raw


def _ids(results):
    return [r["id"] for r in results]


def _add_frontmatter(path: Path, block: str) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("summary:", block + "summary:", 1), encoding="utf-8")


# --------------------------------------------------------------------------- unknown keys


def test_unknown_frontmatter_keys_survive_every_rewrite(brain):
    a = brain.write_memory("Keep custom keys", "decision", "p", "s", "Body.")
    pa = Path(a["filepath"])
    _add_frontmatter(pa, "aliases:\n- keepme\nreviewed: 2026-01-02\ncssclass: wide\n")
    brain.sync()

    brain.update_memory(a["id"], summary="typo fixed")
    meta, _ = read_raw(pa)
    assert meta["aliases"] == ["keepme"] and meta["cssclass"] == "wide"
    assert str(meta["reviewed"]) == "2026-01-02"
    assert brain.read_memory([a["id"]])[0]["aliases"] == ["keepme"]

    new = brain.supersede_memory(a["id"], "New decision", "s2", "b2")
    meta, _ = read_raw(pa)  # the old file was rewritten (status/superseded_by)
    assert meta["status"] == "superseded" and meta["aliases"] == ["keepme"]

    brain.archive_memory(new["new_id"], "feature removed")  # archive rewrites too
    b = brain.write_memory("Second", "note", "p", "s", "Body.")
    pb = Path(b["filepath"])
    _add_frontmatter(pb, "source: obsidian\n")
    brain.sync()
    brain.archive_memory(b["id"], "obsolete")
    assert read_raw(pb)[0]["source"] == "obsidian"


# --------------------------------------------------------------------------- YAML


def _write_raw(brain, name: str, frontmatter: str) -> Path:
    path = brain.vault_dir / "p" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{frontmatter}---\n\nBody text.\n", encoding="utf-8")
    return path


def test_yaml_case_and_scalars_are_normalised(brain):
    _write_raw(brain, "dec_aaaaaa_x.md", "id: dec_aaaaaa\ntitle: No\ntype: Decision\nproject: p\n"
                                        "status: Active\ntags: [on, off, yes, 'n']\nsummary: Off\n")
    _write_raw(brain, "note_bbbbbb_y.md", "id: note_bbbbbb\ntitle: true\ntype: NOTE\nproject: p\n"
                                         "status: ARCHIVED\nsummary: 0\n")
    counts = brain.sync()
    assert counts["indexed"] == 2 and counts["unparseable"] == 0
    [a, b] = brain.read_memory(["dec_aaaaaa", "note_bbbbbb"])
    assert (a["title"], a["type"], a["status"], a["summary"]) == ("No", "decision", "active", "Off")
    assert a["tags"] == ["on", "off", "yes", "n"]
    assert (b["title"], b["type"], b["status"], b["summary"]) == ("true", "note", "archived", "0")
    assert _ids(brain.search_index("No Off")) == ["dec_aaaaaa"]  # archived one is hidden

    # Rewriting keeps them strings for any YAML 1.1 reader (quoted on output).
    brain.update_memory("dec_aaaaaa", add_tags=["x"])
    text = (brain.vault_dir / "p" / "dec_aaaaaa_x.md").read_text(encoding="utf-8")
    assert "title: 'No'" in text and "- 'on'" in text and "status: active" in text


def test_file_that_stops_parsing_leaves_search_and_is_recorded(brain):
    m = brain.write_memory("Original summary marker", "note", "p", "Original summary marker", "Body.")
    path = Path(m["filepath"])
    good = path.read_text(encoding="utf-8")
    assert _ids(brain.search_index("Original summary marker")) == [m["id"]]

    path.write_text(good.replace("id: ", "id: [unclosed ", 1), encoding="utf-8")
    counts = brain.sync()
    assert counts["unparseable"] == 1
    assert brain.search_index("Original summary marker") == []  # no stale last-good version
    [err] = brain.db.parse_errors()
    assert err["filepath"].endswith(path.name) and "YAML" in err["error"]

    path.write_text(good, encoding="utf-8")
    brain.sync()
    assert _ids(brain.search_index("Original summary marker")) == [m["id"]]
    assert brain.db.parse_errors() == []

    path.unlink()
    path.write_text("not a memory", encoding="utf-8")
    brain.sync()
    path.unlink()
    brain.sync()
    assert brain.db.parse_errors() == []  # vanished files are forgotten


# --------------------------------------------------------------------------- rebuild


def test_rebuild_in_place_while_another_instance_has_the_db_open(settings, embedder):
    server = Brain(settings, embedder=embedder)  # e.g. a running MCP server
    try:
        a = server.write_memory("Cache metadata", "decision", "p", "In-process dict cache.", "Body A",
                                tags=["caching"])
        server.write_memory("Retry uploads", "workflow", "p", "Backoff on ERR_42.", "Body B",
                            relates_to=[a["id"]])
        before = server.search_index("ERR_42 cache", include_history=True)
        # Drift the index on purpose: a row for a file that no longer exists.
        server.db.conn.execute("INSERT INTO nodes_fts(id, title, summary, tags, body) VALUES "
                               "('ghost_000000', 'ghost', '', '', '')")

        stats = rebuild(settings, embedder=embedder)  # used to fail with WinError 32
        assert stats["nodes"] == 2 and stats["indexed"] == 2 and stats["edges"] == 1

        assert server.search_index("ERR_42 cache", include_history=True) == before
        c = server.db.conn
        assert c.execute("SELECT count(*) FROM nodes_fts").fetchone()[0] == 2
        assert c.execute("SELECT count(*) FROM nodes_vec").fetchone()[0] == 2
    finally:
        server.close()


@pytest.mark.parametrize("how", ["startup_sync", "rebuild"])
def test_switching_models_reembeds_everything(settings, how):
    from second_brain.embeddings import HashEmbedder

    old = Brain(settings, embedder=HashEmbedder(dim=384))
    ids = [old.write_memory(f"Memory {i}", "note", "p", f"Summary number {i}.", "b")["id"] for i in range(3)]
    old.close()

    new_model = HashEmbedder(dim=256)  # different name + dimension, like switching fastembed models
    if how == "rebuild":
        assert rebuild(settings, embedder=new_model)["nodes"] == 3
    b = Brain(settings, embedder=new_model)
    try:
        if how == "startup_sync":
            assert b.sync()["indexed"] == 3  # what the MCP server's initial sync does
        c = b.db.conn
        meta = dict(c.execute("SELECT key, value FROM meta").fetchall())
        assert meta["embed_model"] == "hash-256" and meta["embed_dim"] == "256"
        assert c.execute("SELECT count(*) FROM nodes_vec").fetchone()[0] == 3
        assert b.search_index("Summary number 1")[0]["id"] == ids[1]
    finally:
        b.close()


def test_rebuild_recreates_a_corrupt_index(settings, embedder):
    b = Brain(settings, embedder=embedder)
    b.write_memory("Only", "note", "p", "s", "b")
    b.close()
    for suffix in ("-wal", "-shm"):
        Path(str(settings.db_path) + suffix).unlink(missing_ok=True)
    settings.db_path.write_bytes(b"this is not a sqlite database" * 100)
    assert rebuild(settings, embedder=embedder)["nodes"] == 1


# --------------------------------------------------------------------------- archive


def test_archive_memory(brain):
    m = brain.write_memory("Gemini backend notes", "decision", "p", "How the Gemini backend works.",
                           "Body.")
    res = brain.archive_memory(m["id"], "  Gemini backend deleted;\n no replacement. ")
    assert res == {"id": m["id"], "filepath": m["filepath"], "status": "archived"}
    meta, body = read_raw(Path(m["filepath"]))
    assert meta["status"] == "archived" and meta["superseded_by"] is None
    assert body.rstrip().endswith("Gemini backend deleted; no replacement.")
    assert "**Archived " in body

    assert brain.search_index("Gemini backend") == []
    assert _ids(brain.search_index("Gemini backend", include_history=True)) == [m["id"]]
    assert brain.read_memory([m["id"]])[0]["warning"].startswith("ARCHIVED")

    with pytest.raises(ValueError, match="only active"):
        brain.archive_memory(m["id"], "again")
    other = brain.write_memory("Other", "note", "p", "s", "b")
    with pytest.raises(ValueError, match="reason"):
        brain.archive_memory(other["id"], "   ")
    with pytest.raises(ValueError, match="unknown memory id"):
        brain.archive_memory("dec_ffffff", "x")


# --------------------------------------------------------------------------- links in search


def test_search_resolves_and_filters_links(brain):
    old = brain.write_memory("Old upload limit", "decision", "p", "Max 10 MB.", "Body.")
    gone = brain.write_memory("Temporary note", "note", "p", "Will be deleted.", "Body.")
    hub = brain.write_memory("Upload pipeline overview", "architecture", "p", "Uploads go through S3.",
                             "Body.", relates_to=[old["id"], gone["id"]])
    new = brain.supersede_memory(old["id"], "New upload limit", "Max 50 MB.", "Body.")
    Path(gone["filepath"]).unlink()
    brain.sync()

    [hit] = [r for r in brain.search_index("upload pipeline overview") if r["id"] == hub["id"]]
    assert hit["relates_to"] == [new["new_id"]]  # superseded -> successor, dangling dropped

    [hist] = [r for r in brain.search_index("upload pipeline overview", include_history=True)
              if r["id"] == hub["id"]]
    assert hist["relates_to"] == [old["id"]]  # history mode shows the raw link

    # The Markdown is untouched: links are resolved only in the search payload.
    assert read_raw(Path(hub["filepath"]))[0]["relates_to"] == [old["id"], gone["id"]]


# --------------------------------------------------------------------------- MCP payloads


def test_mcp_responses_omit_absolute_filepaths(brain, monkeypatch):
    from second_brain import server

    monkeypatch.setattr(server, "_brain", brain)
    created = json.loads(server.write_memory("Compact", "note", "p", "Compact payloads.", "Body."))
    assert set(created) == {"id", "status"}
    assert "filepath" not in json.loads(server.read_memory([created["id"]]))[0]
    updated = json.loads(server.update_memory(created["id"], add_tags=["x"]))
    assert "filepath" not in updated and updated["previous"] == {"tags": []}
    sup = json.loads(server.supersede_memory(created["id"], "Compact 2", "s", "b"))
    assert set(sup) == {"old_id", "new_id", "status"}
    arch = json.loads(server.archive_memory(sup["new_id"], "gone"))
    assert arch == {"id": sup["new_id"], "status": "archived"}
