"""MCP server (stdio) exposing the progressive-retrieval and memory-write tools."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from second_brain.brain import Brain
from second_brain.config import Settings
from second_brain.usage import logged, query_hash, usage_path
from second_brain.watcher import VaultWatcher

log = logging.getLogger(__name__)

SAVE_CRITERIA = """Save ONLY what the repo itself does not already explain: lasting *why* decisions,
rejected alternatives (and why), non-obvious root causes of bugs, and cross-session
environment/tooling gotchas. Do NOT save routine implementation summaries or "what" facts
already visible in code, comments, README/AGENTS.md or git history. Pass source_ref (file
paths, file:line or commit SHAs) so stale memories are easy to spot later."""

INSTRUCTIONS = f"""Persistent project memory (decisions, architecture, bug fixes, workflows).
Workflow: 1) search_index for compact summaries (project filter is case-insensitive; [] means
nothing relevant was found); 2) traverse_graph to follow links; 3) read_memory only for the
ids you actually need.
{SAVE_CRITERIA}
Search before writing. Lifecycle: decision changed -> supersede_memory (keeps history);
feature/approach removed with no replacement -> archive_memory; typo, metadata, tag, link or
code-pointer fix -> update_memory (edits in place, lists via add_*/remove_*).
search_library searches separately ingested reference documents (PDFs, manuals, web pages)
and is never mixed into search_index. Use it only when a question needs those documents;
distil durable takeaways into a memory with write_memory and the chunk's source as source_ref."""

mcp = _Server("second-brain", instructions=INSTRUCTIONS)

STARTUP_JOIN_S = 15.0

_brain: Brain | None = None
_brain_lock = threading.Lock()


def get_brain() -> Brain:
    global _brain
    with _brain_lock:
        if _brain is None:
            _brain = Brain(Settings.from_env())
        return _brain


def _usage_file():
    return usage_path(get_brain().settings.db_path)


def _search_extras(call: dict, result: str) -> dict:
    """usage.jsonl fields for searches: a short query hash (spot repeats without logging the
    text) and how many results came back (spot empty searches)."""
    data = json.loads(result)
    results = data.get("results", []) if isinstance(data, dict) else data
    return {"query_hash": query_hash(call.get("query", "")), "result_count": len(results)}


def _read_extras(call: dict, result: str) -> dict:
    data = json.loads(result)
    return {"not_found_count": sum(1 for d in data if isinstance(d, dict) and d.get("error") == "not found")}


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _compact(obj):
    """Drop absolute file paths from tool responses: agents work by id, and a Windows path
    costs ~30 tokens per memory. (The Brain API and CLI keep them.)"""
    if isinstance(obj, list):
        return [_compact(o) for o in obj]
    if isinstance(obj, dict):
        return {k: v for k, v in obj.items() if k != "filepath"}
    return obj


@mcp.tool(structured_output=False)
@logged(_usage_file, extras=_search_extras)
def search_index(query: str, project: str | None = None, include_history: bool = False,
                 limit: int = 8) -> str:
    """Hybrid keyword + semantic search over memories. Returns compact summaries only
    (no bodies); [] means nothing relevant. Only active memories unless include_history=true.
    Memories containing every identifier in the query (error code, file path, SHA) rank
    first. Fields that are empty or implied are omitted: status (when active), project (when
    filtered), relates_to, supersedes. project is matched case-insensitively; if it names no
    known project the result is {"results": [], "hint": "..."} listing the available projects."""
    return _json(get_brain().search_index(query, project, include_history, limit))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def traverse_graph(memory_id: str, depth: int = 1, include_history: bool = False) -> str:
    """List memories linked to memory_id (incoming and outgoing, depth 1-2) as compact summaries."""
    return _json(get_brain().traverse_graph(memory_id, depth, include_history))


@mcp.tool(structured_output=False)
@logged(_usage_file, extras=_read_extras)
def read_memory(ids: list[str]) -> str:
    """Full frontmatter + Markdown body for the given memory ids."""
    return _json(_compact(get_brain().read_memory(ids)))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def write_memory(title: str, type: str, project: str, summary: str, body: str,
                 tags: list[str] | None = None, relates_to: list[str] | None = None,
                 source_ref: list[str] | None = None) -> str:
    """Create a new atomic memory (~100-400 words). type: exactly one of decision |
    architecture | bugfix | workflow | note (a bug is "bugfix", not "bug"). summary: one sentence under 30 words. relates_to: ids of related memories.
    Several distinct decisions/root causes -> one memory each, linked via relates_to; never
    bundle unrelated topics or split one topic into "Part 1/2". One indivisible decision over
    ~400 words (after dropping code and git-visible facts) stays one memory: the limit only
    warns. Large raw reference docs/tables -> `ingest` into the library, and save only the
    takeaway here with the library locator in source_ref.
    source_ref: code pointers (file paths, file:line, commit SHAs) the memory is about.
    project reuses an existing spelling case-insensitively (the result says which).
    Search first; if a memory on the topic exists, use supersede_memory or update_memory."""
    return _json(_compact(get_brain().write_memory(title, type, project, summary, body, tags,
                                                   relates_to, source_ref)))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def supersede_memory(old_id: str, title: str, summary: str, body: str,
                     tags: list[str] | None = None, relates_to: list[str] | None = None,
                     source_ref: list[str] | None = None) -> str:
    """Use when the decision/knowledge itself changed: creates a new active memory (same
    project/type) and marks old_id as superseded, so it leaves default searches but stays in
    history. For typos, metadata or code-pointer fixes use update_memory instead."""
    return _json(_compact(get_brain().supersede_memory(old_id, title, summary, body, tags,
                                                       relates_to, source_ref)))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def update_memory(memory_id: str, title: str | None = None, summary: str | None = None,
                  body: str | None = None, old_text: str | None = None, new_text: str | None = None,
                  add_tags: list[str] | None = None, remove_tags: list[str] | None = None,
                  add_relates_to: list[str] | None = None, remove_relates_to: list[str] | None = None,
                  add_source_ref: list[str] | None = None,
                  remove_source_ref: list[str] | None = None) -> str:
    """Minor in-place correction of an existing memory (typo, wording, tags, links, code
    pointers) that keeps its id and history. Omitted fields stay unchanged. Lists change only
    item by item: add_tags/remove_tags, add_relates_to/remove_relates_to,
    add_source_ref/remove_source_ref (to repoint a moved file: remove the old path, add the new
    one). Prefer the body patch old_text -> new_text (old_text must match exactly once) over
    resending the full body. The result lists `previous` values of changed fields. NOT for
    changed decisions: use supersede_memory so the old version stays in history."""
    return _json(_compact(get_brain().update_memory(
        memory_id, title, summary, body, old_text, new_text, add_tags, remove_tags,
        add_relates_to, remove_relates_to, add_source_ref, remove_source_ref)))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def archive_memory(memory_id: str, reason: str) -> str:
    """Retire an active memory that no longer applies and has NO replacement (feature deleted,
    approach abandoned, tool removed). Sets status archived and appends the reason to the
    body; it leaves default searches but stays readable. If something replaces it, use
    supersede_memory instead."""
    return _json(_compact(get_brain().archive_memory(memory_id, reason)))


@mcp.tool(structured_output=False)
@logged(_usage_file, extras=_search_extras)
def search_library(query: str, project: str | None = None, limit: int = 5) -> str:
    """Search the reference library: documents (PDF, HTML/web pages, Markdown, text) that the
    user ingested with `python -m second_brain ingest`. Separate from memories: it never
    returns memories and search_index never returns these. Each result is a ~60-word snippet
    with its source locator (`file.pdf#page=12`, `file.md#heading`, `URL#section`), document
    title and doc id; [] means nothing relevant. project is case-insensitive. Use only when a
    question needs those reference documents; save durable takeaways with write_memory
    (source_ref = the locator)."""
    return _json(get_brain().library.search(query, project, limit))


def run() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    brain = get_brain()
    watcher = VaultWatcher(brain.db).start()

    def initial_sync() -> None:
        # Runs beside mcp.run(): the initialize handshake never waits for the model or the sync.
        try:
            start = time.perf_counter()
            brain.warm_up()  # first, so the session's first search finds the model loaded
            log.info("embedding model ready in %.1f s", time.perf_counter() - start)
        except Exception:
            log.exception("embedding warm-up failed (the first search will load the model)")
        try:
            log.info("initial sync: %s", brain.sync())
            embedded = brain.library.ensure_vectors()  # only after a model switch
            if embedded:
                log.info("library: embedded %d chunks", embedded)
        except Exception:
            log.exception("initial sync failed")
        try:
            brain.warm_search()  # after the sync: a sync that changes vectors resets the cache
        except Exception:
            log.exception("search warm-up failed (the first search will compute the baselines)")

    startup = threading.Thread(target=initial_sync, name="initial-sync", daemon=True)
    startup.start()
    try:
        mcp.run("stdio")
    finally:
        watcher.stop()
        # A client that disconnects right after connecting must not close SQLite under the
        # warm-up/sync thread (native access violation); a stuck thread is abandoned after 15 s.
        startup.join(timeout=STARTUP_JOIN_S)
        if startup.is_alive():
            log.warning("startup thread still running at shutdown; closing anyway")
        brain.close()
