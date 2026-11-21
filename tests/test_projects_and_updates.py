from pathlib import Path

import pytest

from second_brain.parser import read_raw


def _ids(results):
    return [r["id"] for r in results]


# --------------------------------------------------------------------------- project matching


@pytest.fixture
def polyforge(brain):
    a = brain.write_memory("Stream textures in tiles", "bugfix", "Polyforge",
                           "Importer streams 8k textures in tiles to avoid OOM.", "Root cause: full buffer.")
    b = brain.write_memory("Use SQLite FTS5 for asset metadata", "decision", "Polyforge",
                           "Asset metadata lives in SQLite FTS5.", "Keeps RAM flat.")
    other = brain.write_memory("Texture budget", "note", "webapp", "Textures capped at 2k.", "Body.")
    return a, b, other


@pytest.mark.parametrize("spelling", ["Polyforge", "polyforge", "POLYFORGE", "  polyForge  "])
def test_project_filter_is_case_insensitive(brain, polyforge, spelling):
    a, b, other = polyforge
    res = brain.search_index("textures asset metadata", project=spelling)
    assert isinstance(res, list)
    assert set(_ids(res)) == {a["id"], b["id"]}
    assert other["id"] not in _ids(res)


def test_project_filter_matches_all_existing_spellings(brain):
    # A vault that already split one project into two spellings is searched as one project.
    x = brain.write_memory("Alpha", "note", "Polyforge", "Shared keyword zebra.", "Body.")
    path = brain.vault_dir / "polyforge_legacy" / "note_abc123_beta.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: note_abc123\ntitle: Beta\ntype: note\nproject: polyforge\n"
                    "summary: Shared keyword zebra.\n---\n\nBody.\n", encoding="utf-8")
    brain.sync()
    assert set(_ids(brain.search_index("zebra", project="POLYFORGE"))) == {x["id"], "note_abc123"}


def test_write_reuses_existing_project_spelling(brain, polyforge):
    res = brain.write_memory("Gotcha", "workflow", "polyforge", "Run tests with the venv python.", "Body.")
    assert res["project"] == "Polyforge"
    meta, _ = read_raw(Path(res["filepath"]))
    assert meta["project"] == "Polyforge"
    assert Path(res["filepath"]).parent.name == "Polyforge"
    assert brain.db.project_counts() == {"Polyforge": 3, "webapp": 1}
    # Exact spelling: no "project" echo in the result.
    assert "project" not in brain.write_memory("G2", "note", "Polyforge", "s", "b")


def test_new_project_keeps_its_spelling(brain):
    res = brain.write_memory("First", "note", "NewThing", "s", "b")
    assert "project" not in res
    assert brain.db.project_counts() == {"NewThing": 1}


def test_unknown_project_returns_hint_instead_of_empty_list(brain, polyforge):
    res = brain.search_index("textures", project="polyforg")
    assert res["results"] == []
    assert "No project named 'polyforg' found." in res["hint"]
    assert "Did you mean 'Polyforge'?" in res["hint"]
    assert "Available projects: Polyforge, webapp." in res["hint"]

    res = brain.search_index("textures", project="zzz")
    assert res["results"] == [] and "Did you mean" not in res["hint"]
    assert "Available projects: Polyforge, webapp." in res["hint"]


def test_unknown_project_hint_on_empty_store(brain):
    res = brain.search_index("anything", project="Polyforge")
    assert res == {"results": [], "hint": "No project named 'Polyforge' found: the memory store is empty."}


def test_known_project_without_hits_is_still_a_plain_list(brain, polyforge):
    assert isinstance(brain.search_index("qwertyuiop", project="WEBAPP"), list)
    # Superseded-only projects still count as known (history may be requested).
    old = brain.write_memory("Old", "note", "Legacy", "Old way.", "Body.")
    brain.supersede_memory(old["id"], "New", "New way.", "Body.")
    assert isinstance(brain.search_index("way", project="legacy"), list)


# --------------------------------------------------------------------------- in-place updates


@pytest.fixture
def note(brain):
    return brain.write_memory(
        "Retry uploads with backof", "decision", "app", "Uploads retry with exponentail backoff.",
        "We retry failed uploads three times.\nSee uploader.py for details.\n",
        tags=["uploads"], source_ref=["src/uploader.py"])


def test_update_fixes_typos_in_place(brain, note):
    before, _ = read_raw(Path(note["filepath"]))
    res = brain.update_memory(note["id"], title="Retry uploads with backoff",
                              summary="Uploads retry with exponential backoff.")
    assert res["status"] == "updated" and res["changed"] == ["title", "summary"]
    assert res["previous"] == {"title": "Retry uploads with backof",
                               "summary": "Uploads retry with exponentail backoff."}
    assert res["id"] == note["id"] and res["filepath"] == note["filepath"]  # same id, same file
    assert "warnings" not in res

    meta, body = read_raw(Path(note["filepath"]))
    assert meta["title"] == "Retry uploads with backoff"
    assert meta["summary"] == "Uploads retry with exponential backoff."
    assert meta["status"] == "active" and meta["created"] == before["created"]
    assert meta["supersedes"] is None and meta["superseded_by"] is None
    assert "three times" in body
    # The index follows: new wording is searchable, nothing was superseded or duplicated.
    hits = brain.search_index("exponential backoff")
    assert hits[0]["id"] == note["id"] and hits[0]["title"] == "Retry uploads with backoff"
    assert len(list(brain.vault_dir.rglob("*.md"))) == 1


def test_update_body_patch(brain, note):
    res = brain.update_memory(note["id"], old_text="uploader.py", new_text="src/upload/retry.py")
    assert res["changed"] == ["body"] and "warnings" not in res
    [read] = brain.read_memory([note["id"]])
    assert "See src/upload/retry.py for details." in read["body"]

    with pytest.raises(ValueError, match="found 0 matches"):
        brain.update_memory(note["id"], old_text="does not exist", new_text="x")
    with pytest.raises(ValueError, match="found 2 matches"):
        brain.update_memory(note["id"], old_text="upload", new_text="Upload")
    with pytest.raises(ValueError, match="together"):
        brain.update_memory(note["id"], old_text="three")
    with pytest.raises(ValueError, match="not both"):
        brain.update_memory(note["id"], body="new", old_text="three", new_text="four")


def test_update_lists_item_by_item(brain, note):
    other = brain.write_memory("Upload limits", "note", "app", "Max 50 MB.", "Body.")
    res = brain.update_memory(note["id"], add_source_ref=["src/upload/retry.py:42", "a1b2c3d"],
                              remove_source_ref=["src/uploader.py"], add_tags=["reliability"],
                              add_relates_to=[other["id"], note["id"]])
    assert res["changed"] == ["tags", "relates_to", "source_ref"]
    assert res["previous"] == {"tags": ["uploads"], "relates_to": [], "source_ref": ["src/uploader.py"]}
    [read] = brain.read_memory([note["id"]])
    assert read["tags"] == ["uploads", "reliability"]  # adding a tag kept the existing one
    assert read["source_ref"] == ["src/upload/retry.py:42", "a1b2c3d"]
    assert read["relates_to"] == [other["id"]]  # self-links dropped
    assert [n["id"] for n in brain.traverse_graph(note["id"])] == [other["id"]]
    # Code pointers are keyword-searchable, so stale memories are easy to find by file or SHA.
    assert brain.search_index("a1b2c3d")[0]["id"] == note["id"]

    # Tags match case-insensitively; duplicates are not added twice.
    res = brain.update_memory(note["id"], add_tags=["UPLOADS"], remove_tags=["Reliability"])
    assert res["changed"] == ["tags"] and res["previous"]["tags"] == ["uploads", "reliability"]
    assert brain.read_memory([note["id"]])[0]["tags"] == ["uploads"]

    res = brain.update_memory(note["id"], remove_source_ref=["src/upload/retry.py:42", "a1b2c3d"],
                              remove_relates_to=[other["id"]])
    assert res["changed"] == ["relates_to", "source_ref"]
    out = brain.read_memory([note["id"]])[0]
    assert "source_ref" not in out and "relates_to" not in out


def test_update_warns_on_missing_removals_unknown_links_and_big_rewrites(brain, note):
    res = brain.update_memory(note["id"], remove_tags=["nope"])
    assert res["status"] == "unchanged" and "remove_tags: not present ['nope']" in res["warnings"]
    res = brain.update_memory(note["id"], add_relates_to=["dec_000000"])
    assert any("dec_000000" in w for w in res["warnings"])
    res = brain.update_memory(note["id"], body="Completely different approach: queue jobs in Redis.")
    assert any("supersede_memory" in w for w in res["warnings"])
    assert "body" not in res.get("previous", {})  # bodies are never echoed back


def test_update_noop_and_unknown_id(brain, note):
    meta_before, _ = read_raw(Path(note["filepath"]))
    res = brain.update_memory(note["id"], title="Retry uploads with backof", add_tags=["uploads"])
    assert res["status"] == "unchanged"
    meta_after, _ = read_raw(Path(note["filepath"]))
    assert meta_after["updated"] == meta_before["updated"]
    with pytest.raises(ValueError, match="unknown memory id"):
        brain.update_memory("dec_ffffff", title="x")
    with pytest.raises(ValueError, match="title must not be empty"):
        brain.update_memory(note["id"], title="   ")


def test_write_and_supersede_store_source_ref(brain):
    old = brain.write_memory("A", "decision", "p", "s", "b", source_ref=["src/a.py", "src/a.py", " "])
    meta, _ = read_raw(Path(old["filepath"]))
    assert meta["source_ref"] == ["src/a.py"]
    new = brain.supersede_memory(old["id"], "B", "s2", "b2", source_ref=["abc1234"])
    meta, _ = read_raw(Path(new["filepath"]))
    assert meta["source_ref"] == ["abc1234"]
