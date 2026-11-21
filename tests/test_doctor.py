import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from second_brain import doctor
from second_brain.brain import Brain
from second_brain.cli import main


def _kinds(report):
    return sorted({i["kind"] for i in report["issues"]})


def _issues(report, kind):
    return [i for i in report["issues"] if i["kind"] == kind]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def _cli(settings, *args, capsys):
    code = main(["--vault", str(settings.vault_dir), "--db", str(settings.db_path), "doctor", "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def test_clean_vault_passes(brain, settings, capsys):
    a = brain.write_memory("A", "decision", "p", "s", "b")
    brain.write_memory("B", "note", "p", "s", "b", relates_to=[a["id"]])
    code, report = _cli(settings, capsys=capsys)
    assert code == 0 and report["ok"] and report["issues"] == []


def test_detects_drift_without_touching_anything(brain, settings, capsys):
    a = brain.write_memory("Alpha", "decision", "p", "s", "Body A.")
    old = brain.write_memory("Old way", "note", "p", "s", "b")
    new = brain.supersede_memory(old["id"], "New way", "s", "b")
    gone = brain.write_memory("Gone", "note", "p", "s", "b")
    linker = brain.write_memory("Linker", "note", "p", "s", "b", relates_to=[old["id"], gone["id"]])
    brain.close()  # the server is off from here on: the index can drift

    vault = settings.vault_dir
    Path(gone["filepath"]).unlink()                                    # dangling link + stale row
    pa = Path(a["filepath"])
    pa.write_text(pa.read_text(encoding="utf-8").replace("status: active", "status: Active"),
                  encoding="utf-8")                                    # non-canonical + stale index
    (vault / "p" / "broken.md").write_text("---\nid: [unclosed\n---\n", encoding="utf-8")
    (vault / "p" / "copy.md").write_text(Path(linker["filepath"]).read_text(encoding="utf-8"),
                                         encoding="utf-8")             # duplicate id
    (vault / "p" / "note_cccccc_new.md").write_text(
        "---\nid: note_cccccc\ntitle: Never indexed\ntype: note\nproject: p\nsummary: s\n---\nb\n",
        encoding="utf-8")                                              # unindexed

    db_before = _digest(settings.db_path)
    files_before = {p: _digest(p) for p in vault.rglob("*.md")}
    code, report = _cli(settings, capsys=capsys)
    assert code == 1 and not report["ok"]
    assert _kinds(report) == ["dangling_link", "duplicate_id", "link_to_superseded", "non_canonical",
                              "stale_index", "stale_index_row", "unindexed", "unparseable"]
    assert new["new_id"] in _issues(report, "link_to_superseded")[0]["detail"]
    assert gone["id"] in _issues(report, "dangling_link")[0]["detail"]
    assert "Active" in _issues(report, "non_canonical")[0]["detail"]
    # Read-only: neither the index nor any Markdown file changed.
    assert _digest(settings.db_path) == db_before
    assert {p: _digest(p) for p in vault.rglob("*.md")} == files_before


def test_fix_applies_only_safe_repairs(brain, settings, embedder, capsys):
    a = brain.write_memory("Alpha", "decision", "p", "s", "Body A.")
    brain.close()
    pa = Path(a["filepath"])
    original = pa.read_text(encoding="utf-8")
    pa.write_text(original.replace("status: active", "status: Active  # keep comment")
                  .replace("type: decision", "type: 'Decision'"), encoding="utf-8")
    (settings.vault_dir / "p" / "broken.md").write_text("no frontmatter", encoding="utf-8")

    report = doctor.run(settings, apply_fixes=True, embedder=embedder)
    assert any("lower-cased" in f for f in report["fixed"]) and any("synced" in f for f in report["fixed"])
    text = pa.read_text(encoding="utf-8")
    # Only the two values changed; comment, quoting and every other byte are kept.
    assert text == original.replace("status: active", "status: active  # keep comment") \
                           .replace("type: decision", "type: 'decision'")
    assert _kinds(report) == ["unparseable"]  # not auto-fixable: left for a human
    assert not report["ok"]


def test_row_count_mismatch(brain, settings, capsys):
    brain.write_memory("A", "note", "p", "s", "b")
    brain.db.conn.execute("DELETE FROM nodes_fts")
    code, report = _cli(settings, capsys=capsys)
    assert code == 1 and _kinds(report) == ["row_count_mismatch"]
    assert "nodes_fts" in report["issues"][0]["where"]


def test_source_ref_checked_against_repo(brain, settings, tmp_path, capsys):
    repo = tmp_path / "MyRepo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    sha = None
    if subprocess.run(["git", "--version"], capture_output=True).returncode == 0:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"],
                       check=True)
        sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, check=True).stdout.strip()
    refs = ["src/a.py:10", "src/a.py#L3-L9", "src/gone.py", "deadbee", "https://example.com/x"]
    if sha:
        refs.append(sha)
    brain.write_memory("Uses a.py", "decision", "myrepo", "s", "b", source_ref=refs)  # case-insensitive
    brain.write_memory("Other project", "note", "elsewhere", "s", "b", source_ref=["nope.py"])
    old = brain.write_memory("Old", "note", "myrepo", "s", "b", source_ref=["src/removed.py"])
    brain.supersede_memory(old["id"], "New", "s", "b")  # superseded memories aren't checked

    code, report = _cli(settings, "--repo", str(repo), capsys=capsys)
    assert code == 1
    details = sorted(i["detail"] for i in _issues(report, "missing_source_ref"))
    assert details == ["commit deadbee not found in MyRepo", "src/gone.py does not exist in MyRepo"]

    code, report = _cli(settings, "--repo", str(repo), "--project", "nobody", capsys=capsys)
    assert code == 1 and _kinds(report) == ["bad_repo"]


def test_missing_index_is_reported(settings, capsys):
    settings.vault_dir.mkdir(parents=True)
    code, report = _cli(settings, capsys=capsys)
    assert code == 1 and _kinds(report) == ["no_index"]
    assert not settings.db_path.exists()  # doctor never creates the database


def test_text_report_lists_fixable_issues(brain, settings, capsys):
    a = brain.write_memory("A", "note", "p", "s", "b")
    pa = Path(a["filepath"])
    pa.write_text(pa.read_text(encoding="utf-8").replace("status: active", "status: ACTIVE"), encoding="utf-8")
    brain.sync()
    assert main(["--vault", str(settings.vault_dir), "--db", str(settings.db_path), "doctor"]) == 1
    out = capsys.readouterr().out
    assert "non_canonical (1)" in out and "[--fix]" in out
