import json

import pytest

from second_brain.embeddings import HashEmbedder


@pytest.fixture
def corpus(brain):
    m = {}
    m["auth"] = brain.write_memory(
        "Authenticate API clients with short-lived JWT access tokens", "architecture", "webapp",
        "Users sign in once, receive a 15 minute JWT and a rotating refresh token.",
        "Login issues a signed JWT. Refresh tokens rotate on every use.", tags=["auth", "security"])
    m["oom"] = brain.write_memory(
        "Fix crash ERR_ASSET_0x7F when importing huge textures", "bugfix", "polyforge",
        "Importer crashed with ERR_ASSET_0x7F on textures above 8k; now streams in tiles.",
        "Root cause: the decoder allocated the full image buffer.", tags=["textures", "importer"],
        relates_to=[])
    m["fts"] = brain.write_memory(
        "Use SQLite FTS5 for asset metadata", "decision", "polyforge",
        "Asset metadata lives in SQLite FTS5 instead of an in-memory dict.",
        "Keeps RAM flat above 10k assets.", tags=["sqlite", "performance"],
        relates_to=[m["oom"]["id"]])
    m["deploy"] = brain.write_memory(
        "Release checklist", "workflow", "polyforge",
        "Tag the release, build installers, smoke-test on a clean VM.",
        "Steps...", tags=["release"], relates_to=[m["fts"]["id"]])
    m["cooking"] = brain.write_memory(
        "Team lunch rotation", "note", "office",
        "Every Friday a different person picks the restaurant.", "Pizza is fine.", tags=["social"])
    return m


def test_exact_identifier_match_ranks_first(brain, corpus):
    res = brain.search_index("ERR_ASSET_0x7F")
    assert res[0]["id"] == corpus["oom"]["id"]
    # Trimmed payload: no status (active), no empty relates_to, no null supersedes.
    assert set(res[0]) == {"id", "title", "type", "project", "summary", "updated_at"}
    assert "body" not in json.dumps(res)


def test_semantic_match_without_keyword_overlap(brain, corpus, embedder):
    if isinstance(embedder, HashEmbedder):
        pytest.skip("semantic recall needs the fastembed model")
    res = brain.search_index("how do people log in to the service?")
    assert res[0]["id"] == corpus["auth"]["id"]
    res = brain.search_index("program runs out of RAM loading big images")
    assert corpus["oom"]["id"] in [r["id"] for r in res[:2]]


def test_project_filter_and_limit(brain, corpus):
    res = brain.search_index("asset", project="polyforge", limit=2)
    assert 0 < len(res) <= 2
    polyforge = {corpus[k]["id"] for k in ("oom", "fts", "deploy")}
    assert all(r["id"] in polyforge and "project" not in r for r in res)  # implied by the filter
    res = brain.search_index("restaurant", project="webapp")
    assert corpus["cooking"]["id"] not in [r["id"] for r in res]


def test_relates_to_in_search_results(brain, corpus):
    res = brain.search_index("SQLite FTS5 asset metadata")
    hit = next(r for r in res if r["id"] == corpus["fts"]["id"])
    assert hit["relates_to"] == [corpus["oom"]["id"]]


def test_graph_traversal_depth(brain, corpus):
    fts, oom, deploy = corpus["fts"]["id"], corpus["oom"]["id"], corpus["deploy"]["id"]
    d1 = brain.traverse_graph(deploy, depth=1)
    assert [n["id"] for n in d1] == [fts]
    d2 = brain.traverse_graph(deploy, depth=2)
    assert {n["id"] for n in d2} == {fts, oom}
    via = next(n for n in d2 if n["id"] == oom)
    assert via["via"] == fts
    # depth is capped at 2
    assert brain.traverse_graph(deploy, depth=5) == d2
    # incoming edges are followed too
    assert {n["id"] for n in brain.traverse_graph(fts)} == {oom, deploy}
    with pytest.raises(ValueError):
        brain.traverse_graph("dec_ffffff")


def test_read_memory_returns_full_body(brain, corpus):
    out = brain.read_memory([corpus["fts"]["id"], corpus["auth"]["id"]])
    assert [o["id"] for o in out] == [corpus["fts"]["id"], corpus["auth"]["id"]]
    assert out[0]["body"] == "Keeps RAM flat above 10k assets."
    assert out[0]["relates_to"] == [corpus["oom"]["id"]]
