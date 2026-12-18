"""`cortel rename-project`: frontmatter-only rewrites, folder moves, merge, refusals and the index."""

import hashlib
import json
from pathlib import Path

import pytest

from cortel import doctor
from cortel.cli import main
from cortel.hooks import build_brief
from cortel.parser import read_raw
from cortel.rename import RenameError, plan_rename, rewrite_project, yaml_scalar


def _cli(settings, *args):
    return main(["--vault", str(settings.vault_dir), "--db", str(settings.db_path), "rename-project", *args])


def _files(settings):
    return sorted(p.relative_to(settings.vault_dir).as_posix() for p in settings.vault_dir.rglob("*.md"))


def _digest(settings):
    return {p: hashlib.sha256((settings.vault_dir / p).read_bytes()).hexdigest() for p in _files(settings)}


@pytest.fixture(autouse=True)
def _cli_uses_the_fixture_embedder(monkeypatch, embedder):
    """The CLI builds its own Brain from the environment: keep it on the embedder the fixtures use."""
    from cortel.embeddings import HashEmbedder

    if isinstance(embedder, HashEmbedder):
        monkeypatch.setenv("CORTEL_EMBEDDER", "hash")


@pytest.fixture
def project(brain):
    """Second Brain: an active hub, a superseded -> active chain, an archived one, links between them."""
    hub = brain.write_memory("Search design", "architecture", "Second Brain", "s", "hub body", tags=["x"])["id"]
    v1 = brain.write_memory("Model v1", "decision", "Second Brain", "s", "first", relates_to=[hub])["id"]
    v2 = brain.supersede_memory(v1, "Model v2", "s", "second", relates_to=[hub])["new_id"]
    gone = brain.write_memory("Old spike", "note", "second brain", "s", "spike")["id"]
    brain.archive_memory(gone, "abandoned")
    other = brain.write_memory("Unrelated", "decision", "Lumen", "s", "b")["id"]
    return {"hub": hub, "v1": v1, "v2": v2, "gone": gone, "other": other}


def test_rename_moves_every_status_and_changes_only_the_project_line(brain, settings, project, capsys):
    before = {}
    for p in settings.vault_dir.rglob("*.md"):
        meta, body = read_raw(p)
        before[meta["id"]] = (meta, body, p.read_text(encoding="utf-8"))
    assert _cli(settings, "second brain", "Cortel") == 0
    out = capsys.readouterr().out
    assert "memories: 4 (active 2, superseded 1, archived 1)" in out and "4 moved" in out
    assert not (settings.vault_dir / "Second Brain").exists()  # emptied folder removed
    moved = [f for f in _files(settings) if f.startswith("Cortel/")]
    assert len(moved) == 4 and any(f.startswith("Lumen/") for f in _files(settings))
    for p in (settings.vault_dir / "Cortel").glob("*.md"):
        meta, body = read_raw(p)
        old_meta, old_body, old_text = before[meta["id"]]
        assert meta["project"] == "Cortel" and body == old_body
        assert {k: v for k, v in meta.items() if k != "project"} == {k: v for k, v in old_meta.items() if k != "project"}
        # byte-identical apart from that one line
        diff = [(a, b) for a, b in zip(old_text.splitlines(), p.read_text(encoding="utf-8").splitlines()) if a != b]
        assert len(diff) == 1 and diff[0][1] == "project: Cortel"
    # the index follows at once: search, links, history, doctor
    res = brain.search_index("Search design", project="cortel")
    assert [r["id"] for r in res] == [project["hub"]]
    gone_name = brain.search_index("Search design", project="Second Brain")
    assert isinstance(gone_name, dict) and gone_name["results"] == [] and "Cortel" in gone_name["hint"]
    old = brain.read_memory([project["v1"]])[0]
    assert old["status"] == "superseded" and old["superseded_by"] == project["v2"] and old["project"] == "Cortel"
    assert brain.read_memory([project["gone"]])[0]["status"] == "archived"
    assert {r["id"] for r in brain.traverse_graph(project["hub"], include_history=True)} >= {project["v1"], project["v2"]}
    assert doctor.run(settings)["ok"]


def test_case_only_rename_keeps_files_in_place(brain, settings, project, capsys):
    assert _cli(settings, "Second Brain", "second brain") == 0
    out = capsys.readouterr().out
    assert "4 rewritten in place" in out or "4 moved" in out  # in place on Windows/macOS, a move on Linux
    names = {read_raw(settings.vault_dir / f)[0]["project"] for f in _files(settings) if not f.startswith("Lumen/")}
    assert names == {"second brain"}
    assert sorted({Path(f).parts[0] for f in _files(settings)}) == ["Lumen", "second brain"]
    assert doctor.run(settings)["ok"]


def test_dry_run_changes_nothing(brain, settings, project, capsys):
    snapshot = _digest(settings)
    db_before = settings.db_path.read_bytes()
    assert _cli(settings, "Second Brain", "Cortel", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Dry run: nothing was changed." in out and "Second Brain -> Cortel (new folder)" in out
    assert project["v1"] in out and "superseded" in out
    assert _digest(settings) == snapshot and settings.db_path.read_bytes() == db_before


def test_refusals(brain, settings, project, capsys):
    snapshot = _digest(settings)
    assert _cli(settings, "Nope", "Cortel") == 2
    assert "no memories in project 'Nope'" in capsys.readouterr().err
    assert _cli(settings, "Lumen", "Lumen") == 2
    assert "nothing to do" in capsys.readouterr().err
    assert _cli(settings, "Second Brain", "lumen") == 2
    err = capsys.readouterr().err
    assert "already has 1 memories" in err and "--merge" in err
    assert _cli(settings, "Second Brain", "   ") == 2
    assert _digest(settings) == snapshot


def test_merge_keeps_the_targets_spelling_and_resolves_name_clashes(brain, settings, project, capsys):
    hub_file = next(f for f in _files(settings) if project["hub"] in f)
    clash = settings.vault_dir / "Lumen" / Path(hub_file).name
    clash.write_text("not a memory, just a file with the same name\n", encoding="utf-8")
    assert _cli(settings, "Second Brain", "lumen", "--merge") == 0
    out = capsys.readouterr().out
    assert "merging into 1 existing" in out and "name clash" in out
    projects = {read_raw(settings.vault_dir / f)[0].get("project") for f in _files(settings)
                if f != f"Lumen/{clash.name}"}
    assert projects == {"Lumen"}  # the existing spelling, not the typed one
    assert (settings.vault_dir / "Lumen" / f"{Path(hub_file).stem}-2.md").exists()
    assert clash.read_text(encoding="utf-8").startswith("not a memory")
    assert not (settings.vault_dir / "Second Brain").exists()


def test_brief_and_ui_follow_the_new_name(brain, settings, project, tmp_path):
    repo = tmp_path / "code" / "Cortel"
    (repo / ".git").mkdir(parents=True)
    assert build_brief(settings.db_path, repo) == ""
    assert _cli(settings, "Second Brain", "Cortel") == 0
    assert build_brief(settings.db_path, repo).startswith('Cortel memory for project "Cortel" (2 active')


@pytest.mark.parametrize("name, dumped", [("Cortel", "Cortel"), ("Second Brain", "Second Brain"),
                                          ("yes", "'yes'"), ("a: b", "'a: b'"), ("#1 app", "'#1 app'"),
                                          ("Ünïcödé", "Ünïcödé")])
def test_project_values_are_quoted_only_when_needed(name, dumped):
    assert yaml_scalar(name) == dumped
    text = f"---\nid: dec_abc123\nproject: Old  # keep me\ntitle: T\n---\n\nbody\n"
    out = rewrite_project(text, name)
    assert read_raw_text(out)["project"] == name and "# keep me" in out


def read_raw_text(text):
    from cortel.parser import split_frontmatter
    return split_frontmatter(text)[0]


def test_unexpected_frontmatter_aborts_before_any_change(brain, settings, project):
    path = settings.vault_dir / next(f for f in _files(settings) if project["hub"] in f)
    path.write_text(path.read_text(encoding="utf-8").replace("project: Second Brain",
                                                             "project: >-\n  Second Brain"), encoding="utf-8")
    snapshot = _digest(settings)
    with pytest.raises(RenameError, match="nothing was changed"):
        plan_rename(settings.vault_dir, "Second Brain", "Cortel")
    assert _digest(settings) == snapshot
