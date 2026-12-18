"""`cortel rename-project OLD NEW`: rename a vault project in place, safely. CLI only: renaming a project is a
deliberate maintenance step by a human, never something an agent triggers mid-session.

* Every memory of the project changes, whatever its status (active, superseded, archived), so no ghost
  name is left in filters, the Graph or the SessionStart brief.
* Only the `project:` line of each file's frontmatter is rewritten; every other byte stays as it was
  (ids, timestamps, links, body, unknown keys, formatting). Each new text is parsed back and compared with
  the original before anything is written: any surprise aborts the whole run before the first change.
* Files move from the old project folder to the new one, keeping any subfolders. A name that is already
  taken in the target folder gets a `-2`, `-3`, ... suffix. Folders left empty are removed. A case-only
  rename on a case-insensitive file system renames the folder in two steps.
* Refusals: no memory matches OLD; OLD and NEW are the same name already; NEW already has memories (unless
  --merge, which then keeps NEW's existing spelling, as write_memory does).
* Afterwards the index is synced incrementally (no re-embedding: the project is not part of the embedded
  text), so search, doctor, the UI and hook-start see the new name at once.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from cortel.models import project_key, safe_dirname
from cortel.parser import ParseError, read_file, split_frontmatter


class RenameError(ValueError):
    pass


@dataclass
class Move:
    src: Path
    dst: Path
    memory_id: str
    status: str
    text: str  # the rewritten file content


@dataclass
class RenamePlan:
    vault: Path
    old: str
    new: str  # the spelling that will be written
    spellings: list[str]
    moves: list[Move]
    existing: int  # memories already under NEW (merged into)
    folder_renames: list[tuple[Path, Path]] = field(default_factory=list)  # case-only, same directory
    left_behind: list[str] = field(default_factory=list)  # unparseable files in the old folder
    renamed_files: list[tuple[str, str]] = field(default_factory=list)  # (wanted, used) on name clashes

    @property
    def counts(self) -> Counter:
        return Counter(m.status for m in self.moves)


# ------------------------------------------------------------------------------------------- frontmatter
_PROJECT_LINE = re.compile(r"^(project)([ \t]*:[ \t]*)(.*?)([ \t]*(?:#.*)?)(\r?\n?)$")


def yaml_scalar(value: str) -> str:
    """`value` as a one-line YAML scalar, quoted only when it has to be (same dumper as write_file)."""
    out = yaml.safe_dump(value, allow_unicode=True, default_flow_style=True, width=10**6)
    out = out[:-len("\n...\n")] if out.endswith("\n...\n") else out.rstrip("\n")
    if "\n" in out:
        raise RenameError(f"project name {value!r} cannot be written on one line")
    return out


def rewrite_project(text: str, new: str) -> str:
    """`text` with only the frontmatter's `project:` value replaced; verified by parsing both versions."""
    lines = text.splitlines(keepends=True)
    start = 1 if lines and lines[0].lstrip("\ufeff").strip() == "---" else None
    if start is None:
        raise RenameError("no frontmatter block")
    hits = []
    for i in range(start, len(lines)):
        if lines[i].strip() == "---":
            break
        if _PROJECT_LINE.match(lines[i]):
            hits.append(i)
    if len(hits) != 1:
        raise RenameError(f"expected one `project:` line in the frontmatter, found {len(hits)}")
    m = _PROJECT_LINE.match(lines[hits[0]])
    lines[hits[0]] = m.group(1) + m.group(2) + yaml_scalar(new) + m.group(4) + m.group(5)
    out = "".join(lines)
    before_meta, before_body = split_frontmatter(text)
    after_meta, after_body = split_frontmatter(out)
    if after_meta.get("project") != new or after_body != before_body or \
            {k: v for k, v in after_meta.items() if k != "project"} != \
            {k: v for k, v in before_meta.items() if k != "project"}:
        raise RenameError("rewriting the project line would change more than the project (multi-line value?)")
    return out


# ------------------------------------------------------------------------------------------- planning
def _vault_files(vault: Path) -> list[Path]:
    return sorted(p for p in vault.rglob("*.md")
                  if p.is_file() and not any(x.startswith(".") for x in p.relative_to(vault).parts))


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _free_name(path: Path, taken: set[str]) -> Path:
    n = 2
    candidate = path
    while candidate.exists() or os.path.normcase(str(candidate)) in taken:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def plan_rename(vault: Path, old: str, new: str, merge: bool = False) -> RenamePlan:
    new = " ".join((new or "").split())
    if not new:
        raise RenameError("the new project name is empty")
    vault = vault.resolve()
    mems, unparseable = [], []
    for path in _vault_files(vault):
        try:
            mem, _ = read_file(path)
        except (ParseError, UnicodeDecodeError, OSError):
            unparseable.append(path)
            continue
        mems.append((path, mem))

    old_key, new_key = project_key(old), project_key(new)
    ours = [(p, m) for p, m in mems if project_key(m.project) == old_key]
    if not ours:
        known = sorted({m.project for _, m in mems})
        raise RenameError(f"no memories in project {old!r} (known projects: {', '.join(known) or 'none'})")
    spellings = sorted({m.project for _, m in ours})
    existing = [m for _, m in mems if project_key(m.project) == new_key and project_key(m.project) != old_key]
    final = new
    if old_key == new_key:
        if spellings == [new]:
            raise RenameError(f"project {old!r} is already called {new!r}: nothing to do")
    elif existing:
        if not merge:
            raise RenameError(
                f"project {new!r} already has {len(existing)} memories: pass --merge to merge {old!r} into it")
        final = Counter(m.project for m in existing).most_common(1)[0][0]  # keep NEW's existing spelling

    target_dir = vault / safe_dirname(final)
    old_dirs = {project_key(safe_dirname(s)) for s in spellings}
    plan = RenamePlan(vault, old, final, spellings, [], len(existing))
    taken: set[str] = set()
    for path, mem in ours:
        rel = path.relative_to(vault)
        dst = path
        if len(rel.parts) > 1 and project_key(rel.parts[0]) in old_dirs:
            src_root = vault / rel.parts[0]
            if _same(src_root, target_dir) and src_root.name != target_dir.name:
                if (src_root, target_dir) not in plan.folder_renames:  # case-only on a case-insensitive FS
                    plan.folder_renames.append((src_root, target_dir))
            elif not _same(src_root, target_dir):
                dst = target_dir.joinpath(*rel.parts[1:])
                wanted = dst
                dst = _free_name(dst, taken)
                if dst != wanted:
                    plan.renamed_files.append((wanted.relative_to(vault).as_posix(), dst.relative_to(vault).as_posix()))
        taken.add(os.path.normcase(str(dst)))
        try:
            text = rewrite_project(path.read_text(encoding="utf-8"), final)
        except (RenameError, ParseError) as exc:
            raise RenameError(f"{rel.as_posix()}: {exc}; nothing was changed") from exc
        plan.moves.append(Move(path, dst, mem.id, mem.status, text))
    plan.left_behind = [p.relative_to(vault).as_posix() for p in unparseable
                        if len(p.relative_to(vault).parts) > 1
                        and project_key(p.relative_to(vault).parts[0]) in old_dirs]
    return plan


# ------------------------------------------------------------------------------------------- applying
def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".partial", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _prune(folder: Path, vault: Path) -> list[Path]:
    removed = []
    while folder != vault and vault in folder.parents:
        try:
            folder.rmdir()  # only succeeds when empty
        except OSError:
            break
        removed.append(folder)
        folder = folder.parent
    return removed


def apply_rename(plan: RenamePlan) -> dict:
    moved = rewritten = 0
    emptied: set[Path] = set()
    for mv in plan.moves:
        if mv.dst == mv.src:
            _write(mv.src, mv.text)
            rewritten += 1
        else:
            _write(mv.dst, mv.text)
            mv.src.unlink()
            emptied.add(mv.src.parent)
            moved += 1
    removed = []
    for folder in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
        removed += _prune(folder, plan.vault)
    for src, dst in plan.folder_renames:  # case-only: via a temporary name, as Windows/macOS ignore case
        tmp = src.with_name(f".rename-{os.getpid()}-{src.name}")
        os.rename(src, tmp)
        os.rename(tmp, dst)
    return {"moved": moved, "rewritten_in_place": rewritten, "folders_removed": len(removed)}


# ------------------------------------------------------------------------------------------- report
def format_plan(plan: RenamePlan, library_docs: int = 0) -> str:
    c = plan.counts
    by_status = ", ".join(f"{s} {c[s]}" for s in ("active", "superseded", "archived") if c[s])
    lines = [f'rename-project: "{plan.old}" -> "{plan.new}"',
             f"  memories: {len(plan.moves)} ({by_status})",
             f"  spellings matched: {', '.join(repr(s) for s in plan.spellings)}"]
    if plan.existing:
        lines.append(f'  merging into {plan.existing} existing "{plan.new}" memories (its spelling is kept)')
    moving = [m for m in plan.moves if m.dst != m.src]
    if moving:
        froms = sorted({m.src.parent.relative_to(plan.vault).parts[0] for m in moving})
        to = moving[0].dst.relative_to(plan.vault).parts[0]
        state = "existing folder" if (plan.vault / to).exists() else "new folder"
        lines.append(f"  folder: {', '.join(froms)} -> {to} ({state})")
    for src, dst in plan.folder_renames:
        lines.append(f"  folder: {src.name} -> {dst.name} (case-only rename)")
    stay = len(plan.moves) - len(moving)
    lines.append(f"  files: {len(moving)} moved, {stay} rewritten in place")
    for m in plan.moves:
        src, dst = m.src.relative_to(plan.vault).as_posix(), m.dst.relative_to(plan.vault).as_posix()
        lines.append(f"    {m.memory_id:<11} {m.status:<10} {src}" + (f"  ->  {dst}" if dst != src else ""))
    for wanted, used in plan.renamed_files:
        lines.append(f"  name clash: {wanted} is taken, using {used}")
    for rel in plan.left_behind:
        lines.append(f"  left in place (unparseable, fix it by hand): {rel}")
    if library_docs:
        lines.append(f'  note: {library_docs} reference-library document(s) stay under "{plan.old}" '
                     f'(re-ingest them with --project "{plan.new}" if you want them moved)')
    return "\n".join(lines)
