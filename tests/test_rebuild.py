from second_brain.brain import Brain
from second_brain.cli import rebuild


def _snapshot(brain):
    c = brain.db.conn
    nodes = [tuple(r) for r in c.execute(
        "SELECT id, title, type, project, status, summary, tags, filepath, created_at, updated_at, "
        "content_hash FROM nodes ORDER BY id")]
    edges = [tuple(r) for r in c.execute("SELECT * FROM edges ORDER BY 1, 2, 3")]
    queries = ["sqlite caching", "retry uploads", "authentication tokens", "ERR_42"]
    searches = {q: brain.search_index(q, include_history=True) for q in queries}
    searches["default"] = brain.search_index("sqlite caching")
    return nodes, edges, searches


def test_delete_db_and_rebuild_restores_everything(settings, embedder):
    brain = Brain(settings, embedder=embedder)
    a = brain.write_memory("Cache metadata in memory", "decision", "polyforge",
                           "In-process dict cache.", "Body A", tags=["caching"])
    b = brain.write_memory("Retry uploads", "workflow", "polyforge", "Backoff on ERR_42.",
                           "Body B", tags=["s3"], relates_to=[a["id"]])
    brain.supersede_memory(a["id"], "Use SQLite FTS5 for metadata", "SQLite instead of a dict.",
                           "Body C", tags=["sqlite", "caching"], relates_to=[b["id"]])
    brain.write_memory("Auth with tokens", "architecture", "webapp", "JWT authentication tokens.", "Body D")
    before = _snapshot(brain)
    brain.close()

    assert settings.db_path.exists()
    settings.db_path.unlink()
    stats = rebuild(settings, embedder=embedder)
    assert stats["nodes"] == 4
    assert stats["edges"] == len(before[1])

    brain = Brain(settings, embedder=embedder)
    try:
        after = _snapshot(brain)
    finally:
        brain.close()
    assert after[0] == before[0]
    assert after[1] == before[1]
    assert after[2] == before[2]


def test_cli_rebuild_command(settings, embedder, monkeypatch, capsys):
    brain = Brain(settings, embedder=embedder)
    brain.write_memory("Only memory", "note", "p", "s", "b")
    brain.close()
    monkeypatch.setenv("SECOND_BRAIN_EMBEDDER", "hash")
    from second_brain.cli import main

    assert main(["--vault", str(settings.vault_dir), "--db", str(settings.db_path), "rebuild"]) == 0
    assert '"nodes": 1' in capsys.readouterr().out


def test_rebuild_skips_broken_files(settings, embedder):
    settings.vault_dir.mkdir(parents=True)
    (settings.vault_dir / "broken.md").write_text("no frontmatter here", encoding="utf-8")
    (settings.vault_dir / "bad_yaml.md").write_text("---\nid: [unclosed\n---\nbody", encoding="utf-8")
    stats = rebuild(settings, embedder=embedder)
    assert stats["nodes"] == 0 and stats["skipped"] == 2
