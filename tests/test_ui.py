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


def test_bad_ids_hosts_and_methods_are_rejected(ui):
    req, _ = ui
    assert req("/api/memory?id=../../etc")[0].status == 400
    assert req("/api/memory?id=dec_000000")[0].status == 404
    assert req("/nope")[0].status == 404
    assert req("/api/memories", host="evil.example:80")[0].status == 421  # DNS rebinding
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert req("/api/memories", method=method)[0].status == 405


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
