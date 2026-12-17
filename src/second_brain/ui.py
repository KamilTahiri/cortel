"""`python -m second_brain ui`: local, read-only dashboard over the vault.

Standard library only (http.server), bound to 127.0.0.1. It reads the Markdown vault (the
source of truth) and usage.jsonl directly: no embedding model, no SQLite writes, nothing on
the MCP server's code path. Every request is a GET; anything else is rejected.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
import webbrowser
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from second_brain.config import Settings
from second_brain.models import Memory
from second_brain.parser import ParseError, read_file
from second_brain.usage import summarize, usage_path

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765
# The browser went away mid-response (reload, closed tab, cancelled fetch): nothing to report.
_DISCONNECTS = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)
_SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                                "frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class VaultView:
    """Parsed view of the vault, re-reading only files whose mtime/size changed."""

    def __init__(self, vault_dir: Path):
        self.vault_dir = Path(vault_dir)
        self._cache: dict[Path, tuple[tuple[int, int], Memory | None, str | None]] = {}
        self._lock = threading.Lock()

    def _scan(self) -> tuple[list[tuple[str, Memory]], list[dict]]:
        files = sorted(p for p in self.vault_dir.rglob("*.md")
                       if p.is_file() and not any(x.startswith(".") for x in p.relative_to(self.vault_dir).parts))
        mems, errors = [], []
        with self._lock:
            seen = set()
            for path in files:
                seen.add(path)
                st = path.stat()
                key = (st.st_mtime_ns, st.st_size)
                cached = self._cache.get(path)
                if cached is None or cached[0] != key:
                    try:
                        mem, _ = read_file(path)
                        cached = (key, mem, None)
                    except (ParseError, UnicodeDecodeError, OSError) as exc:
                        cached = (key, None, str(exc))
                    self._cache[path] = cached
                rel = path.relative_to(self.vault_dir).as_posix()
                if cached[1] is not None:
                    mems.append((rel, cached[1]))
                else:
                    errors.append({"file": rel, "error": cached[2]})
            for gone in set(self._cache) - seen:
                del self._cache[gone]
        return mems, errors

    def memories(self) -> dict:
        mems, errors = self._scan()
        items = [{
            "id": m.id, "title": m.title, "type": m.type, "project": m.project, "status": m.status,
            "summary": m.summary, "tags": m.tags, "updated": m.updated,
        } for _, m in mems]
        items.sort(key=lambda i: i["updated"], reverse=True)
        return {"memories": items, "unparseable": errors}

    def memory(self, memory_id: str) -> dict | None:
        mems, _ = self._scan()
        by_id = {m.id: (rel, m) for rel, m in mems}
        if memory_id not in by_id:
            return None
        rel, m = by_id[memory_id]

        def ref(target: str) -> dict:
            hit = by_id.get(target)
            if hit is None:
                return {"id": target, "missing": True}
            return {"id": target, "title": hit[1].title, "status": hit[1].status}

        incoming = sorted(
            ({"id": o.id, "title": o.title, "status": o.status} for _, o in mems
             if o.id != m.id and m.id in o.relates_to), key=lambda r: r["id"])
        meta = {k: v for k, v in m.frontmatter().items() if v not in (None, [], "")}
        extra = {k: v for k, v in m.extra.items()}
        return {
            "id": m.id, "title": m.title, "type": m.type, "project": m.project, "status": m.status,
            "created": m.created, "updated": m.updated, "summary": m.summary, "tags": m.tags,
            "source_ref": m.source_ref, "body": m.body.strip(), "file": rel,
            "relates_to": [ref(t) for t in m.relates_to],
            "supersedes": ref(m.supersedes) if m.supersedes else None,
            "superseded_by": ref(m.superseded_by) if m.superseded_by else None,
            "linked_from": incoming,
            "extra": json.loads(json.dumps(extra, default=str)),
            "frontmatter_keys": list(meta),
        }

    def graph(self) -> dict:
        """Nodes and edges for the Graph tab.

        Edges only join memories that exist. `relates_to` is undirected and deduplicated (A->B and B->A
        are one edge); evolution edges are directed old -> new and taken from either side of the pair
        (`supersedes` on the new memory or `superseded_by` on the old one), so a half-written pair
        still shows. Links to ids that do not exist are counted in `dangling`, not drawn.
        """
        mems, errors = self._scan()
        by_id = {m.id: m for _, m in mems}
        edges: list[dict] = []
        seen: set[tuple] = set()
        dangling = 0

        def add(kind: str, a: str, b: str) -> None:
            nonlocal dangling
            if a == b:
                return
            if a not in by_id or b not in by_id:
                dangling += 1
                return
            key = (kind, a, b) if kind == "supersedes" else (kind, *sorted((a, b)))
            if key in seen:
                return
            seen.add(key)
            edges.append({"source": a, "target": b, "kind": kind})

        for _, m in mems:
            if m.superseded_by:
                add("supersedes", m.id, m.superseded_by)
            if m.supersedes:
                add("supersedes", m.supersedes, m.id)
        evolution = {tuple(sorted((e["source"], e["target"]))) for e in edges}
        for _, m in mems:
            for t in m.relates_to:
                if tuple(sorted((m.id, t))) not in evolution:  # the evolution arrow already says more
                    add("relates", m.id, t)

        degree = Counter()
        for e in edges:
            degree[e["source"]] += 1
            degree[e["target"]] += 1
        nodes = [{
            "id": m.id, "title": m.title, "type": m.type, "project": m.project, "status": m.status,
            "created": m.created, "updated": m.updated, "summary": m.summary, "tags": m.tags,
            "source_ref": m.source_ref, "degree": degree[m.id],
        } for _, m in mems]
        nodes.sort(key=lambda n: (n["created"], n["id"]))
        return {"nodes": nodes, "edges": edges, "dangling": dangling, "unparseable": len(errors)}

    def stats(self, usage_file: Path) -> dict:
        mems, errors = self._scan()
        usage = summarize(usage_file)
        return {
            "usage": usage,
            "memories": len(mems),
            "unparseable": len(errors),
            "by_status": dict(Counter(m.status for _, m in mems)),
            "by_project": dict(Counter(m.project for _, m in mems)),
            "by_type": dict(Counter(m.type for _, m in mems)),
        }


def _page() -> bytes:
    return resources.files("second_brain").joinpath("ui.html").read_bytes()


def make_handler(view: VaultView, usage_file: Path, port_ref: list[int]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "second-brain-ui"
        sys_version = ""

        def log_message(self, fmt, *args):  # keep the terminal quiet
            log.debug("ui: " + fmt, *args)

        def _host_ok(self) -> bool:
            # DNS-rebinding guard: only answer requests addressed to the loopback name we bound.
            host = (self.headers.get("Host") or "").strip().lower()
            return host in {f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}"}

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in _SECURITY_HEADERS.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except _DISCONNECTS:
                self.close_connection = True

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(HTTPStatus.MISDIRECTED_REQUEST, b"wrong host", "text/plain; charset=utf-8")
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            try:
                if url.path == "/":
                    return self._send(200, _page(), "text/html; charset=utf-8")
                if url.path == "/api/memories":
                    return self._json(view.memories())
                if url.path == "/api/memory":
                    mem_id = (q.get("id") or [""])[0]
                    if not re.fullmatch(r"[a-z]+_[0-9a-f]{6}", mem_id):
                        return self._json({"error": "invalid id"}, 400)
                    found = view.memory(mem_id)
                    return self._json(found or {"error": "not found"}, 200 if found else 404)
                if url.path == "/api/graph":
                    return self._json(view.graph())
                if url.path == "/api/stats":
                    return self._json(view.stats(usage_file))
                return self._json({"error": "not found"}, 404)
            except _DISCONNECTS:
                self.close_connection = True
            except Exception as exc:  # never kill the server thread
                log.exception("ui request failed")
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        do_HEAD = do_GET

        def _reject(self):
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"read-only", "text/plain; charset=utf-8")

        do_POST = do_PUT = do_DELETE = do_PATCH = _reject

    return Handler


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):  # noqa: D401
        """Drop the traceback socketserver prints when a client disconnects; keep it for real errors."""
        if isinstance(sys.exc_info()[1], _DISCONNECTS):
            return
        super().handle_error(request, client_address)


def make_server(settings: Settings, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Bind 127.0.0.1:port, falling back to a free port when it is taken."""
    view = VaultView(settings.vault_dir)
    port_ref = [port]
    handler = make_handler(view, usage_path(settings.db_path), port_ref)
    try:
        httpd = _QuietServer(("127.0.0.1", port), handler)
    except OSError:
        httpd = _QuietServer(("127.0.0.1", 0), handler)
    port_ref[0] = httpd.server_address[1]
    httpd.daemon_threads = True
    return httpd


def serve(settings: Settings, port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    httpd = make_server(settings, port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Second Brain UI (read-only): {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
