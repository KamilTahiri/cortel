"""Read-only web UI: API payloads, link resolution, host guard, method rejection, isolation."""

import http.client
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from second_brain.embeddings import HashEmbedder
from second_brain.brain import Brain
from second_brain.ui import make_server
from second_brain.usage import record, usage_path


@pytest.fixture
def ui(settings):
    b = Brain(settings, embedder=HashEmbedder())
    old = b.write_memory("Old cache", "decision", "proj", "Old summary.", "Body old.")
    new = b.supersede_memory(old["id"], "New cache", "New summary.", "Body new.")
    hub = b.write_memory("Hub", "architecture", "Proj", "Hub summary.", "See it.",
                         relates_to=[new["new_id"], "note_ffffff"], source_ref=["src/x.py:10"])
    b.close()
    record(usage_path(settings.db_path), "search_index", 12.0, 40, 400)
    record(usage_path(settings.db_path), "search_index", 8.0, 40, 0, error="boom")

    httpd = make_server(settings, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    port = httpd.server_address[1]

    def req(path, method="GET", host=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r, body

    yield req, {"old": old["id"], "new": new["new_id"], "hub": hub["id"]}
    httpd.shutdown()
    httpd.server_close()


def test_page_is_served_with_security_headers(ui):
    req, _ = ui
    r, body = req("/")
    assert r.status == 200 and b"<title>" in body
    assert "default-src 'none'" in r.getheader("Content-Security-Policy")
    assert r.getheader("X-Content-Type-Options") == "nosniff"


def test_memories_list_and_detail(ui):
    req, ids = ui
    r, body = req("/api/memories")
    data = json.loads(body)
    assert r.status == 200 and data["unparseable"] == []
    assert {m["id"] for m in data["memories"]} == set(ids.values())

    r, body = req(f"/api/memory?id={ids['hub']}")
    hub = json.loads(body)
    assert hub["source_ref"] == ["src/x.py:10"] and hub["body"] == "See it."
    assert hub["relates_to"] == [{"id": ids["new"], "title": "New cache", "status": "active"},
                                 {"id": "note_ffffff", "missing": True}]

    old = json.loads(req(f"/api/memory?id={ids['old']}")[1])
    assert old["status"] == "superseded" and old["superseded_by"]["id"] == ids["new"]
    new = json.loads(req(f"/api/memory?id={ids['new']}")[1])
    assert new["supersedes"]["id"] == ids["old"]
    assert new["linked_from"] == [{"id": ids["hub"], "title": "Hub", "status": "active"}]


def test_stats(ui):
    req, _ = ui
    s = json.loads(req("/api/stats")[1])
    assert s["memories"] == 3 and s["by_status"] == {"superseded": 1, "active": 2}
    assert s["usage"]["calls"] == 2 and s["usage"]["tools"]["search_index"]["errors"] == 1


def test_graph_nodes_edges_and_evolution(ui):
    req, ids = ui
    r, body = req("/api/graph")
    g = json.loads(body)
    assert r.status == 200 and g["unparseable"] == 0
    nodes = {n["id"]: n for n in g["nodes"]}
    assert set(nodes) == set(ids.values())
    # chronological order drives the growth replay
    assert [n["created"] for n in g["nodes"]] == sorted(n["created"] for n in g["nodes"])
    hub = nodes[ids["hub"]]
    assert hub["source_ref"] == ["src/x.py:10"] and hub["summary"] == "Hub summary." and hub["project"] == "proj"
    assert {(e["kind"], e["source"], e["target"]) for e in g["edges"]} == {
        ("supersedes", ids["old"], ids["new"]),  # directed old -> new, once although both sides record it
        ("relates", ids["hub"], ids["new"]),
    }
    assert g["dangling"] == 1  # hub -> note_ffffff is counted, not drawn
    assert nodes[ids["new"]]["degree"] == 2 and nodes[ids["old"]]["degree"] == 1 and nodes[ids["hub"]]["degree"] == 1
    assert nodes[ids["old"]]["status"] == "superseded"


def test_graph_dedupes_mutual_links_and_keeps_isolated_nodes(settings):
    from second_brain.ui import VaultView
    b = Brain(settings, embedder=HashEmbedder())
    a = b.write_memory("A", "decision", "p", "A.", "a")["id"]
    c = b.write_memory("C", "note", "p", "C.", "c", relates_to=[a])["id"]
    b.update_memory(a, add_relates_to=[c])
    lone = b.write_memory("Lone", "workflow", "q", "Alone.", "x")["id"]
    b.close()
    g = VaultView(settings.vault_dir).graph()
    assert len(g["edges"]) == 1 and g["edges"][0]["kind"] == "relates"
    assert {n["id"]: n["degree"] for n in g["nodes"]}[lone] == 0


def test_graph_of_an_empty_vault(settings):
    from second_brain.ui import VaultView
    settings.vault_dir.mkdir(parents=True, exist_ok=True)
    assert VaultView(settings.vault_dir).graph() == {"nodes": [], "edges": [], "dangling": 0, "unparseable": 0}


def test_bad_ids_hosts_and_methods_are_rejected(ui):
    req, _ = ui
    assert req("/api/memory?id=../../etc")[0].status == 400
    assert req("/api/memory?id=dec_000000")[0].status == 404
    assert req("/nope")[0].status == 404
    assert req("/api/memories", host="evil.example:80")[0].status == 421  # DNS rebinding
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert req("/api/memories", method=method)[0].status == 405


def test_client_disconnects_are_silent(settings, capsys):
    """A reload that cancels a request must not print tracebacks (handler write or server error hook)."""
    import io
    from second_brain.ui import make_handler
    httpd = make_server(settings, port=0)
    try:
        Handler = make_handler(None, Path("usage.jsonl"), [httpd.server_address[1]])
        h = Handler.__new__(Handler)

        class Gone(io.RawIOBase):
            def write(self, b):
                raise ConnectionAbortedError(10053, "aborted")

        h.wfile, h.command, h.request_version, h.requestline = Gone(), "GET", "HTTP/1.1", "GET / HTTP/1.1"
        h.client_address, h._headers_buffer = ("127.0.0.1", 1), []
        h._send(200, b"x" * 10, "text/plain")  # must not raise
        assert h.close_connection is True
        for exc in (ConnectionAbortedError(), BrokenPipeError(), ConnectionResetError()):
            try:
                raise exc
            except OSError:
                httpd.handle_error(None, ("127.0.0.1", 1))
        assert capsys.readouterr().err == ""
    finally:
        httpd.server_close()


def test_unparseable_files_are_listed_not_fatal(ui, settings):
    req, _ = ui
    (settings.vault_dir / "proj" / "broken.md").write_text("---\nid: [x\n---\n", encoding="utf-8")
    data = json.loads(req("/api/memories")[1])
    assert len(data["memories"]) == 3 and data["unparseable"][0]["file"] == "proj/broken.md"


def test_ui_module_does_not_load_the_embedding_model_or_database():
    code = ("import sys, second_brain.ui; "
            "print(any(m in sys.modules for m in ('fastembed', 'second_brain.embeddings', "
            "'second_brain.database', 'second_brain.server')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


# --------------------------------------------------------------------------- palette contrast


def _tokens(css: str, selector: str) -> dict[str, str]:
    block = re.search(re.escape(selector) + r"\s*\{(.*?)\}", css, re.S).group(1)
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))


def _ratio(a: str, b: str) -> float:
    def lum(h):
        rgb = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("selector", [":root", ':root[data-theme="dark"]'])
def test_palette_text_pairs_meet_wcag_aa(selector):
    css = (Path(__file__).parents[1] / "src" / "second_brain" / "ui.html").read_text(encoding="utf-8")
    t = _tokens(css, selector)
    texts = [k for k in ("text", "muted") if k in t]
    surfaces = [k for k in ("bg", "surface", "panel", "raised") if k in t]
    assert texts and surfaces, t
    pairs = [(fg, bg) for fg in texts + ["accent-text"] for bg in surfaces]
    pairs += [("on-accent", "accent-fill"), ("ok-fg", "ok-bg"), ("type-fg", "type-bg"), ("text", "code-bg")]
    pairs += [(f"st-{s}-fg", f"st-{s}-bg") for s in ("active", "superseded", "archived")]
    for fg, bg in pairs:
        assert _ratio(t[fg], t[bg]) >= 4.5, (selector, fg, bg)
    for bg in surfaces:  # control edges stay visible
        assert _ratio(t["edge"], t[bg]) >= 3, (selector, "edge", bg)


@pytest.mark.parametrize("selector", [":root", ':root[data-theme="dark"]'])
def test_unified_theme_tints_meet_wcag_aa(selector):
    """The Graph tab shares the app palette now: badges, selected rows, hover fills and the rose accent."""
    css = (Path(__file__).parents[1] / "src" / "second_brain" / "ui.html").read_text(encoding="utf-8")
    t = _tokens(css, selector)
    for fg, bg in [("plain-fg", "plain-bg"), ("accent-text", "accent-soft"), ("text", "accent-soft"), ("text", "hover"),
                   ("muted", "hover"), ("on-accent", "accent-fill")]:
        assert _ratio(t[fg], t[bg]) >= 4.5, (selector, fg, bg)
    # soft pink is decorative (fills, slider, underline next to a text change); keyboard focus rings must stay 3:1
    for bg in ("bg", "surface", "panel", "hover"):
        assert _ratio(t["focus"], t[bg]) >= 3, (selector, "focus", bg)
    assert _ratio(t["on-accent"], t["accent"]) >= 4.5  # ink on the pink slider/fill variants
    assert "--g-" not in css  # no second palette for the graph stage


def test_memory_bodies_are_never_parsed_as_html():
    """Markdown is rendered with DOM nodes/textContent only, so a memory can't inject markup or script."""
    page = (Path(__file__).parents[1] / "src" / "second_brain" / "ui.html").read_text(encoding="utf-8")
    script = page[page.index("<script>"):]
    for sink in ("innerHTML", "insertAdjacentHTML", "document.write", "DOMParser", "createContextualFragment"):
        assert not re.search(rf"\.{sink}\b\s*=|\.{sink}\s*\(|\b{sink}\b\s*\(", script), sink
    assert "function markdown(" in script and 'markdown(m.body)' in script


def test_header_mark_matches_the_logo_asset():
    """The header mark (and the favicon cloned from it) is assets/brain-mark.svg with the colour as currentColor."""
    root = Path(__file__).parents[1]
    page = (root / "src" / "second_brain" / "ui.html").read_text(encoding="utf-8")
    asset = (root / "assets" / "brain-mark.svg").read_text(encoding="utf-8")
    inline = page[page.index('id="brandMark"'):]
    inline = inline[:inline.index("</svg>")]
    shapes = lambda src: re.findall(r"<(?:path|circle)\b[^>]*>", src)
    assert shapes(inline) and shapes(inline) == shapes(asset)
    assert "#E882A1" in asset and "#E882A1" not in inline  # the header follows the theme accent
