"""Opt-in Claude Code hooks: a SessionStart project brief and one end-of-session nudge to save.

`cortel hook-start` (SessionStart) maps the session's working directory to a vault project and
injects a short brief: the project's hub decisions and recent memories, titles and ids only (~250
tokens at most). Deterministic: a read-only query on memory.db, no model, no network. No matching
project, a resumed session or any problem means no output at all.

`Stop` hook:

`cortel hook-stop` reads the hook payload on stdin and, at most once per
session, asks Claude to consider `write_memory` -- but only when the session was substantial
(many tool calls, including file edits) and nothing was saved to cortel yet. Trivial
chats, Q&A and sessions that already saved a memory are never interrupted. No model, no
database, no network: it only scans the transcript JSONL. Any problem means "stay silent".
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

MIN_TOOL_CALLS = 25
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SAVE_TOOLS = ("write_memory", "supersede_memory", "update_memory", "archive_memory")
_STATE_TTL = 7 * 24 * 3600

REASON = (
    "Cortel memory check (once per session): if this session produced a lasting *why* -- a "
    "decision and the alternatives rejected, a non-obvious root cause, or an environment/tooling "
    "gotcha that the repo itself does not record -- search_index first, then save it with "
    "write_memory/supersede_memory (with source_ref). If nothing qualifies, do not save anything "
    "and end your turn without comment."
)


def scan_transcript(path: Path) -> tuple[int, bool, bool]:
    """(tool calls, any file edit, any cortel save) for a Claude Code transcript."""
    calls, edited, saved = 0, False, False
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"tool_use"' not in line:
                continue
            try:
                content = json.loads(line).get("message", {}).get("content", [])
            except ValueError:
                continue
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name = str(block.get("name", ""))
                calls += 1
                edited = edited or name in EDIT_TOOLS
                # any MCP server key the user registered Cortel under (mcp__<key>__write_memory, ...)
                saved = saved or (name.startswith("mcp__") and name.rsplit("__", 1)[-1] in SAVE_TOOLS)
    return calls, edited, saved


def decide(payload: dict, state_dir: Path) -> dict | None:
    """The hook's JSON answer, or None to let Claude stop normally."""
    if payload.get("stop_hook_active"):
        return None  # we are already inside a continuation: never loop
    session = "".join(c for c in str(payload.get("session_id", "")) if c.isalnum() or c in "-_")[:80]
    transcript = Path(str(payload.get("transcript_path", "")))
    if not session or not transcript.is_file():
        return None
    marker = state_dir / f"{session}.nudged"
    if marker.exists():
        return None
    calls, edited, saved = scan_transcript(transcript)
    if saved or not edited or calls < MIN_TOOL_CALLS:
        return None
    state_dir.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(int(time.time())), encoding="utf-8")
    now = time.time()
    for old in state_dir.glob("*.nudged"):  # keep the state folder tiny
        try:
            if now - old.stat().st_mtime > _STATE_TTL:
                old.unlink()
        except OSError:
            pass
    return {"decision": "block", "reason": REASON}


def run_stop_hook(state_dir: Path, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        answer = decide(json.loads(stdin.read() or "{}"), state_dir)
    except Exception:  # a hook must never break or nag the session
        return 0
    if answer:
        stdout.write(json.dumps(answer))
    return 0


# ------------------------------------------------------------------------------------------ SessionStart
PROJECT_FILE = ".cortel-project"  # optional, in the repository root: the vault project's name
BRIEF_TOKENS = 250
HUBS, RECENT, RECENT_DAYS, TITLE_CHARS = 4, 3, 30, 72


def repo_root(cwd: Path) -> tuple[Path | None, Path | None]:
    """(checkout top, main repository folder) for the git checkout containing `cwd`, found by walking
    up to `.git` (no git process). A worktree's `.git` is a file whose gitdir points into the main
    repository's `.git/worktrees/<name>`, so its project is still named after the main repository."""
    for top in (cwd, *cwd.parents):
        marker = top / ".git"
        if marker.is_dir():
            return top, top
        if marker.is_file():
            try:
                line = marker.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return top, top
            gitdir = Path(line.split(":", 1)[1].strip()) if line.startswith("gitdir:") else None
            if gitdir is not None:
                gitdir = gitdir if gitdir.is_absolute() else (top / gitdir)
                if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    return top, gitdir.parent.parent.parent
            return top, top
    return None, None


def project_candidates(cwd: Path) -> list[str]:
    """Names to try, best first: `.cortel-project` in the checkout, the repository folder, the cwd."""
    top, main = repo_root(cwd)
    names = []
    if top is not None:
        try:
            pinned = (top / PROJECT_FILE).read_text(encoding="utf-8").strip().splitlines()
            names += pinned[:1]
        except OSError:
            pass
        names.append(main.name)
    names.append(cwd.name)
    return [n for n in dict.fromkeys(n.strip() for n in names) if n]


def _key(name: str) -> str:
    return " ".join((name or "").split()).casefold()  # same rule as models.project_key


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def _short(title: str) -> str:
    title = " ".join(title.split())
    return title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 1].rstrip() + "…"


def build_brief(db_path: Path, cwd: Path, max_tokens: int = BRIEF_TOKENS, now: datetime | None = None) -> str:
    """The project brief for `cwd`, or "" when no vault project matches."""
    from cortel.guard import is_suspicious

    conn = _connect_ro(db_path)
    if conn is None:
        return ""
    try:
        projects = {_key(r[0]): r[0] for r in conn.execute("SELECT DISTINCT project FROM nodes")}
        project = next((projects[_key(n)] for n in project_candidates(cwd) if _key(n) in projects), None)
        if project is None:
            return ""
        rows = conn.execute(
            """SELECT n.id, n.title, n.type, n.summary, n.updated_at, coalesce(f.body, '') AS body,
                      (SELECT count(*) FROM edges e WHERE e.source_id = n.id OR e.target_id = n.id) AS degree
               FROM nodes n LEFT JOIN nodes_fts f ON f.id = n.id
               WHERE n.project = ? AND n.status = 'active'""", (project,)).fetchall()
    finally:
        conn.close()
    if not rows:
        return ""
    safe = [r for r in rows if not is_suspicious(r["title"], r["summary"], r["body"])]
    hubs = sorted((r for r in safe if r["type"] in ("decision", "architecture")),
                  key=lambda r: (-r["degree"], _neg(r["updated_at"]), r["id"]))[:HUBS]
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%d")
    taken = {r["id"] for r in hubs}
    recent = sorted((r for r in safe if r["id"] not in taken and r["updated_at"][:10] >= cutoff),
                    key=lambda r: (_neg(r["updated_at"]), r["id"]))[:RECENT]
    if not hubs and not recent:
        return ""

    def render(h: list, rc: list) -> str:
        lines = [f'Cortel memory for project "{project}" ({len(rows)} active memories). Before changing an '
                 f'approach here, search_index(project="{project}"); read_memory(<id>) gives the full why.']
        if h:
            lines += ["Key decisions:"] + [f"- {r['id']} {_short(r['title'])}" for r in h]
        if rc:
            lines += ["Recent:"] + [f"- {r['id']} {_short(r['title'])} ({r['updated_at'][:10]})" for r in rc]
        return "\n".join(lines)

    budget = max_tokens * 4
    text = render(hubs, recent)
    while len(text) > budget and (hubs or recent):  # drop the least important line first
        if len(recent) >= len(hubs) and recent:
            recent = recent[:-1]
        else:
            hubs = hubs[:-1]
        text = render(hubs, recent)
    return text if (hubs or recent) and len(text) <= budget else ""


def _neg(stamp: str) -> str:
    """Sort key for newest-first on ISO timestamps, combined with ascending ids."""
    return "".join(chr(0x10FFFF - ord(c)) for c in stamp)


def run_start_hook(db_path: Path, stdin=None, stdout=None, max_tokens: int = BRIEF_TOKENS) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    start = time.perf_counter()
    try:
        payload = json.loads(stdin.read() or "{}")
        if payload.get("source") == "resume":  # the brief is already in the resumed transcript
            return 0
        cwd = Path(str(payload.get("cwd") or Path.cwd()))
        brief = build_brief(db_path, cwd, max_tokens)
    except Exception:  # a hook must never break the session
        return 0
    if brief:
        stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                        "additionalContext": brief}}, ensure_ascii=False))
        try:
            from cortel.usage import record, usage_path

            record(usage_path(db_path), "hook-start", (time.perf_counter() - start) * 1000, 0, len(brief))
        except Exception:
            pass
    return 0
