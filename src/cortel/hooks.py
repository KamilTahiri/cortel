"""Opt-in Claude Code `Stop` hook: one end-of-session nudge to save lasting knowledge.

`cortel hook-stop` reads the hook payload on stdin and, at most once per
session, asks Claude to consider `write_memory` -- but only when the session was substantial
(many tool calls, including file edits) and nothing was saved to cortel yet. Trivial
chats, Q&A and sessions that already saved a memory are never interrupted. No model, no
database, no network: it only scans the transcript JSONL. Any problem means "stay silent".
"""

from __future__ import annotations

import json
import sys
import time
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
