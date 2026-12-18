"""`cortel doctor`: deterministic, read-only health check of vault, library + index.

Opens memory.db read-only and never loads the embedding model. With `fix=True` only strictly
safe repairs are applied: lower-casing `status`/`type` values in the frontmatter text, and an
incremental sync of the derived index. Everything else is reported for a human to decide.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from cortel.config import Settings
from cortel.guard import scan_fields
from cortel.models import Memory, length_warnings, project_key
from cortel.parser import ParseError, content_hash, read_file, read_raw

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_LINE_SUFFIX = re.compile(r"(?:#L\d+(?:-L?\d+)?|:\d+(?:[-:]\d+)?)$")
_CASE_KEYS = ("status", "type")

# Kinds an incremental sync resolves (the index is derived from the vault).
INDEX_KINDS = {"unindexed", "stale_index", "index_path_mismatch", "stale_index_row", "unembedded"}
# Kinds `Library.sync()` resolves (the library index is derived from library/).
LIBRARY_KINDS = {"library_unindexed", "library_stale", "library_stale_row", "library_unembedded"}


@dataclass
class Issue:
    kind: str
    where: str
    detail: str
    fixable: bool = False


@dataclass
class _File:
    rel: str
    path: Path
    mem: Memory | None
    error: str | None
    chash: str | None


def _vault_files(vault: Path) -> list[Path]:
    return sorted(p for p in vault.rglob("*.md")
                  if p.is_file() and not any(part.startswith(".") for part in p.relative_to(vault).parts))


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    except Exception:  # numpy backend or no extension: vec counts may be unavailable
        pass
    return conn


def _scan(vault: Path) -> list[_File]:
    out = []
    for path in _vault_files(vault):
        rel = path.relative_to(vault).as_posix()
        try:
            mem, chash = read_file(path)
            out.append(_File(rel, path, mem, None, chash))
        except (ParseError, UnicodeDecodeError, OSError) as exc:
            out.append(_File(rel, path, None, str(exc) or type(exc).__name__, None))
    return out


def _non_canonical(f: _File) -> list[Issue]:
    try:
        meta, _ = read_raw(f.path)
    except Exception:
        return []
    issues = []
    for key in _CASE_KEYS:
        raw = meta.get(key)
        if isinstance(raw, str) and raw.strip() != raw.strip().lower():
            issues.append(Issue("non_canonical", f.rel, f"{key}: {raw!r} should be {raw.strip().lower()!r}",
                                fixable=True))
    return issues


def _check_links(files: list[_File]) -> list[Issue]:
    mems = {f.mem.id: f for f in files if f.mem}
    issues = []
    for f in files:
        m = f.mem
        if m is None:
            continue
        for target in m.relates_to:
            t = mems.get(target)
            if t is None:
                issues.append(Issue("dangling_link", f.rel, f"relates_to {target} does not exist"))
            elif t.mem.status == "superseded":
                succ = t.mem.superseded_by or "?"
                issues.append(Issue("link_to_superseded", f.rel,
                                    f"relates_to {target} is superseded; link {succ} instead"))
        if m.supersedes:
            old = mems.get(m.supersedes)
            if old is None:
                issues.append(Issue("broken_supersede_chain", f.rel, f"supersedes {m.supersedes} does not exist"))
            elif old.mem.superseded_by != m.id:
                issues.append(Issue("broken_supersede_chain", f.rel,
                                    f"supersedes {m.supersedes}, but that memory's superseded_by is "
                                    f"{old.mem.superseded_by!r}"))
        if m.superseded_by:
            new = mems.get(m.superseded_by)
            if new is None:
                issues.append(Issue("broken_supersede_chain", f.rel,
                                    f"superseded_by {m.superseded_by} does not exist"))
            if m.status != "superseded":
                issues.append(Issue("broken_supersede_chain", f.rel,
                                    f"has superseded_by {m.superseded_by} but status is {m.status!r}"))
        elif m.status == "superseded":
            issues.append(Issue("broken_supersede_chain", f.rel, "status superseded without superseded_by"))
    return issues


def _check_lengths(files: list[_File]) -> list[Issue]:
    """Soft warnings (never failures) for active memories over the summary/body word limits."""
    out = []
    for f in files:
        if f.mem is None or f.mem.status != "active":
            continue
        for w in length_warnings(f.mem.summary, f.mem.body):
            out.append(Issue("long_summary" if w.startswith("summary") else "long_body", f.rel,
                             f"{f.mem.id}: {w}"))
    return out


def _content_findings(files: list[_File]):
    """Guardrail findings for every memory, superseded and archived included (history leaks too)."""
    for f in files:
        if f.mem:
            m = f.mem
            yield f, scan_fields({"title": m.title, "summary": m.summary, "body": m.body, "tags": m.tags,
                                  "source_ref": m.source_ref})


def _check_content(files: list[_File]) -> list[Issue]:
    """Failures: credentials and hidden Unicode that write_memory would refuse (they got in by hand)."""
    return [Issue("hidden_unicode" if x.rule == "hidden_unicode" else "secret", f.rel, x.message())
            for f, found in _content_findings(files) for x in found if x.block]


def _content_warnings(files: list[_File]) -> list[Issue]:
    return [Issue("possible_secret" if x.rule in ("jwt", "generic_secret") else "suspicious_content",
                  f.rel, x.message())
            for f, found in _content_findings(files) for x in found if not x.block]


def _check_index(files: list[_File], conn: sqlite3.Connection | None) -> list[Issue]:
    if conn is None:
        return [Issue("no_index", "memory.db", "index missing: run `cortel rebuild`")]
    issues = []
    nodes = {r["id"]: r for r in conn.execute("SELECT id, filepath, content_hash FROM nodes")}
    by_rel = {f.rel: f for f in files}
    by_id: dict[str, list[_File]] = defaultdict(list)
    for f in files:
        if f.mem is not None:
            by_id[f.mem.id].append(f)
    for mem_id, copies in by_id.items():
        row = nodes.get(mem_id)
        # With duplicates (reported separately) compare against the copy that is indexed.
        f = next((c for c in copies if row is not None and c.rel == row["filepath"]), copies[0])
        if row is None:
            issues.append(Issue("unindexed", f.rel, f"{f.mem.id} is not in the index", fixable=True))
        elif row["filepath"] != f.rel:
            issues.append(Issue("index_path_mismatch", f.rel,
                                f"{f.mem.id} indexed at {row['filepath']}", fixable=True))
        elif row["content_hash"] != f.chash:
            issues.append(Issue("stale_index", f.rel, f"{f.mem.id} changed since it was indexed", fixable=True))
    for node_id, row in nodes.items():
        f = by_rel.get(row["filepath"])
        if f is None or f.mem is None or f.mem.id != node_id:
            reason = "file is gone" if f is None else ("file no longer parses" if f.mem is None else "id changed")
            issues.append(Issue("stale_index_row", row["filepath"], f"{node_id}: {reason}", fixable=True))

    counts = {"nodes": len(nodes)}
    counts["nodes_fts"] = conn.execute("SELECT count(*) FROM nodes_fts").fetchone()[0]
    try:
        counts["nodes_vec"] = conn.execute("SELECT count(*) FROM nodes_vec").fetchone()[0]
    except sqlite3.Error:
        pass  # vec0 table without the extension loaded
    unembedded = conn.execute("SELECT count(*) FROM nodes WHERE embed_hash IS NULL").fetchone()[0]
    if unembedded and counts.get("nodes_vec", 0) < counts["nodes"]:
        # After a model switch the vectors are dropped and recomputed by the next sync.
        issues.append(Issue("unembedded", "nodes_vec",
                            f"{unembedded} memories without vectors (model switch?)", fixable=True))
        counts.pop("nodes_vec", None)
    for table in ("nodes_fts", "nodes_vec"):
        if table in counts and counts[table] != counts["nodes"]:
            issues.append(Issue("row_count_mismatch", table,
                                f"{counts[table]} rows vs {counts['nodes']} nodes: run `cortel rebuild`"))
    orphan_edges = conn.execute(
        "SELECT count(*) FROM edges WHERE source_id NOT IN (SELECT id FROM nodes)").fetchone()[0]
    if orphan_edges:
        issues.append(Issue("row_count_mismatch", "edges",
                            f"{orphan_edges} edges from missing nodes: run `cortel rebuild`"))
    return issues


def _check_source_refs(files: list[_File], repo: Path, project: str | None) -> list[Issue]:
    repo = repo.resolve()
    if not repo.is_dir():
        return [Issue("bad_repo", str(repo), "--repo is not a directory")]
    wanted = project_key(project or repo.name)
    active = [f for f in files if f.mem and f.mem.status == "active" and project_key(f.mem.project) == wanted]
    if not active:
        names = sorted({f.mem.project for f in files if f.mem})
        return [Issue("bad_repo", str(repo), f"no active memories for project {project or repo.name!r} "
                                             f"(pass --project; known: {', '.join(names) or 'none'})")]
    issues = []
    for f in active:
        for ref in f.mem.source_ref:
            if _SHA_RE.match(ref):
                ok = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{ref}^{{commit}}"],
                                    capture_output=True).returncode == 0
                if not ok:
                    issues.append(Issue("missing_source_ref", f.rel, f"commit {ref} not found in {repo.name}"))
                continue
            if "://" in ref:
                continue  # URLs are out of scope
            rel = _LINE_SUFFIX.sub("", ref).strip()
            if rel and not (repo / rel).exists():
                issues.append(Issue("missing_source_ref", f.rel, f"{ref} does not exist in {repo.name}"))
    return issues


def _check_library(settings: Settings, conn: sqlite3.Connection | None) -> list[Issue]:
    """Library folder vs. its index tables. Never touches the memory tables."""
    import hashlib

    from cortel.library import scan_library

    root = settings.library_path
    disk, errors = scan_library(root)
    issues = [Issue("library_unreadable", e["dir"], e["error"]) for e in errors]
    if conn is None:
        return issues
    try:
        rows = {r["id"]: r for r in conn.execute("SELECT id, dir, content_hash FROM docs")}
    except sqlite3.Error:  # index created before the library existed
        rows = {}
        if disk:
            issues.append(Issue("library_unindexed", "library", f"{len(disk)} document(s) not indexed", fixable=True))
        return issues
    for doc_id, d in disk.items():
        rel = d.dir.relative_to(root).as_posix()
        row = rows.get(doc_id)
        if row is None:
            issues.append(Issue("library_unindexed", rel, f"{doc_id} is not in the index", fixable=True))
        elif row["content_hash"] != hashlib.sha256(d.data_path.read_bytes()).hexdigest():
            issues.append(Issue("library_stale", rel, f"{doc_id}: stored file changed since indexing", fixable=True))
    for doc_id, row in rows.items():
        if doc_id not in disk:
            issues.append(Issue("library_stale_row", row["dir"], f"{doc_id}: folder is gone", fixable=True))
    missing = conn.execute("SELECT count(*) FROM docs_chunks WHERE n_vec = 0").fetchone()[0]
    if missing:
        issues.append(Issue("library_unembedded", "docs_chunks",
                            f"{missing} chunk(s) without vectors (model switch?)", fixable=True))
    chunks = conn.execute("SELECT count(*) FROM docs_chunks").fetchone()[0]
    fts = conn.execute("SELECT count(*) FROM docs_fts").fetchone()[0]
    if fts != chunks:
        issues.append(Issue("row_count_mismatch", "docs_fts",
                            f"{fts} rows vs {chunks} chunks: run `cortel rebuild`"))
    try:
        vecs = conn.execute("SELECT count(*) FROM docs_vec").fetchone()[0]
        want = conn.execute("SELECT coalesce(sum(n_vec), 0) FROM docs_chunks").fetchone()[0]
        if vecs != want:
            issues.append(Issue("row_count_mismatch", "docs_vec",
                                f"{vecs} vectors vs {want} expected: run `cortel rebuild`"))
    except sqlite3.Error:
        pass  # vec0 table without the extension loaded
    orphans = conn.execute(
        "SELECT count(*) FROM docs_chunks WHERE doc_id NOT IN (SELECT id FROM docs)").fetchone()[0]
    if orphans:
        issues.append(Issue("row_count_mismatch", "docs_chunks",
                            f"{orphans} chunks of missing documents: run `cortel rebuild`"))
    return issues


def check(settings: Settings, repo: Path | None = None, project: str | None = None) -> list[Issue]:
    vault = settings.vault_dir
    files = _scan(vault) if vault.exists() else []
    issues: list[Issue] = []
    for f in files:
        if f.error:
            issues.append(Issue("unparseable", f.rel, f.error))
        else:
            issues.extend(_non_canonical(f))
    ids: dict[str, list[str]] = defaultdict(list)
    for f in files:
        if f.mem:
            ids[f.mem.id].append(f.rel)
    for mem_id, rels in sorted(ids.items()):
        if len(rels) > 1:
            issues.append(Issue("duplicate_id", rels[1], f"{mem_id} also in {', '.join(r for r in rels if r != rels[1])}"))
    issues.extend(_check_links(files))
    issues.extend(_check_content(files))
    conn = _connect_ro(settings.db_path)
    try:
        issues.extend(_check_index(files, conn))
        issues.extend(_check_library(settings, conn))
    finally:
        if conn is not None:
            conn.close()
    if repo is not None:
        issues.extend(_check_source_refs(files, repo, project))
    return issues


def _lowercase_keys(path: Path) -> bool:
    """Rewrite only the `status:`/`type:` lines of the frontmatter block, keeping every other
    byte of the file (formatting, key order, comments) as is."""
    raw = path.read_bytes().decode("utf-8")
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return False
    changed = False
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            break
        m = re.match(r"^(status|type)(\s*:\s*)(['\"]?)([^'\"\r\n#]+?)(\3)(\s*(?:#.*)?)(\r?\n?)$", lines[i])
        if m and m.group(4) != m.group(4).lower():
            lines[i] = m.group(1) + m.group(2) + m.group(3) + m.group(4).lower() + m.group(5) + m.group(6) + m.group(7)
            changed = True
    if changed:
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".partial", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write("".join(lines).encode("utf-8"))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return changed


def fix(settings: Settings, issues: list[Issue], embedder=None) -> list[str]:
    """Apply the strictly safe fixes. Returns a description of what was done."""
    done = []
    for issue in issues:
        if issue.kind == "non_canonical":
            path = settings.vault_dir / issue.where
            if path.exists() and _lowercase_keys(path):
                done.append(f"lower-cased status/type in {issue.where}")
    need_vault = done or any(i.kind in INDEX_KINDS for i in issues)
    need_library = any(i.kind in LIBRARY_KINDS for i in issues)
    if need_vault or need_library:
        from cortel.brain import Brain

        brain = Brain(settings, embedder=embedder)
        try:
            if need_vault:
                done.append(f"synced index: {brain.sync()}")
            if need_library:
                done.append(f"synced library: {brain.library.sync()}")
        finally:
            brain.close()
    return list(dict.fromkeys(done))


def warnings(settings: Settings) -> list[Issue]:
    """Advisory findings that never make the check fail: over-long memories, possible secrets and
    prompt-injection phrasing."""
    vault = settings.vault_dir
    files = _scan(vault) if vault.exists() else []
    return _check_lengths(files) + _content_warnings(files)


def run(settings: Settings, repo: Path | None = None, project: str | None = None,
        apply_fixes: bool = False, embedder=None) -> dict:
    issues = check(settings, repo, project)
    fixed: list[str] = []
    if apply_fixes and any(i.fixable for i in issues):
        fixed = fix(settings, issues, embedder=embedder)
        issues = check(settings, repo, project)
    return {"ok": not issues, "issues": [asdict(i) for i in issues], "fixed": fixed,
            "warnings": [asdict(w) for w in warnings(settings)],
            "vault": str(settings.vault_dir), "db": str(settings.db_path)}


def _grouped(items: list[dict]) -> list[str]:
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for i in items:
        by_kind[i["kind"]].append(i)
    lines = []
    for kind, group in by_kind.items():
        lines.append(f"\n{kind} ({len(group)})")
        lines += [f"  {i['where']}: {i['detail']}" + ("  [--fix]" if i["fixable"] else "") for i in group]
    return lines


def format_report(report: dict) -> str:
    lines = [f"- fixed: {f}" for f in report["fixed"]]
    if report["ok"]:
        lines.append(f"doctor: no issues ({report['vault']})")
    else:
        lines.append(f"doctor: {len(report['issues'])} issue(s) in {report['vault']}")
        lines += _grouped(report["issues"])
    warns = report.get("warnings") or []
    if warns:
        lines.append(f"\n{len(warns)} warning(s) (advisory, exit code unaffected):")
        lines += _grouped(warns)
    return "\n".join(lines)
