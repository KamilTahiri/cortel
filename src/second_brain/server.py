"""MCP server (stdio) exposing the five progressive-retrieval tools."""

from __future__ import annotations

import json
import logging
import sys
import threading

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from second_brain.brain import Brain
from second_brain.config import Settings
from second_brain.usage import logged, usage_path
from second_brain.watcher import VaultWatcher

log = logging.getLogger(__name__)

INSTRUCTIONS = """Persistent project memory (decisions, architecture, bug fixes, workflows).
Workflow: 1) search_index for compact summaries; 2) traverse_graph to follow links;
3) read_memory only for the ids you actually need. Record durable knowledge with
write_memory; when a memory becomes outdated, call supersede_memory instead of editing it."""

mcp = _Server("second-brain", instructions=INSTRUCTIONS)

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


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def search_index(query: str, project: str | None = None, include_history: bool = False,
                 limit: int = 8) -> str:
    """Hybrid keyword + semantic search over memories. Returns compact summaries only
    (no bodies). Only active memories unless include_history=true."""
    return _json(get_brain().search_index(query, project, include_history, limit))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def traverse_graph(memory_id: str, depth: int = 1, include_history: bool = False) -> str:
    """List memories linked to memory_id (incoming and outgoing, depth 1-2) as compact summaries."""
    return _json(get_brain().traverse_graph(memory_id, depth, include_history))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def read_memory(ids: list[str]) -> str:
    """Full frontmatter + Markdown body for the given memory ids."""
    return _json(get_brain().read_memory(ids))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def write_memory(title: str, type: str, project: str, summary: str, body: str,
                 tags: list[str] | None = None, relates_to: list[str] | None = None) -> str:
    """Create a new atomic memory (~100-500 words). type: decision | architecture | bugfix |
    workflow | note. summary: one sentence. relates_to: ids of related memories."""
    return _json(get_brain().write_memory(title, type, project, summary, body, tags, relates_to))


@mcp.tool(structured_output=False)
@logged(_usage_file)
def supersede_memory(old_id: str, title: str, summary: str, body: str,
                     tags: list[str] | None = None, relates_to: list[str] | None = None) -> str:
    """Replace an outdated memory: creates a new active memory (same project/type) and marks
    old_id as superseded, so it disappears from default searches."""
    return _json(get_brain().supersede_memory(old_id, title, summary, body, tags, relates_to))


def run() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    brain = get_brain()
    watcher = VaultWatcher(brain.db).start()

    def initial_sync() -> None:
        try:
            log.info("initial sync: %s", brain.sync())
        except Exception:
            log.exception("initial sync failed")

    threading.Thread(target=initial_sync, name="initial-sync", daemon=True).start()
    try:
        mcp.run("stdio")
    finally:
        watcher.stop()
        brain.close()
