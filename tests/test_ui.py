"""Read-only web UI: API payloads, link resolution, host guard, method rejection, isolation."""

import http.client
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cortel.embeddings import HashEmbedder
from cortel.brain import Brain
from cortel.ui import make_server
from cortel.usage import record, usage_path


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
    from cortel.ui import VaultView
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
    from cortel.ui import VaultView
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
    from cortel.ui import make_handler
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
    code = ("import sys, cortel.ui; "
            "print(any(m in sys.modules for m in ('fastembed', 'cortel.embeddings', "
            "'cortel.database', 'cortel.server')))")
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
    css = (Path(__file__).parents[1] / "src" / "cortel" / "ui.html").read_text(encoding="utf-8")
    t = _tokens(css, selector)
    texts = [k for k in ("text", "muted") if k in t]
    surfaces = [k for k in ("bg", "surface", "panel", "raised") if k in t]
    assert texts and surfaces, t
    pairs = [(fg, bg) for fg in texts + ["accent-text"] for bg in surfaces]
    pairs += [("on-accent", "accent-fill"), ("ok-fg", "ok-bg"), ("text", "code-bg")]
    pairs += [(f"st-{s}-fg", f"st-{s}-bg") for s in ("active", "superseded", "archived")]
    for fg, bg in pairs:
        assert _ratio(t[fg], t[bg]) >= 4.5, (selector, fg, bg)
    for bg in surfaces:  # control edges stay visible
        assert _ratio(t["edge"], t[bg]) >= 3, (selector, "edge", bg)


@pytest.mark.parametrize("selector", [":root", ':root[data-theme="dark"]'])
def test_unified_theme_tints_meet_wcag_aa(selector):
    """The Graph tab shares the app palette now: badges, selected rows, hover fills and the rose accent."""
    css = (Path(__file__).parents[1] / "src" / "cortel" / "ui.html").read_text(encoding="utf-8")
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
    page = (Path(__file__).parents[1] / "src" / "cortel" / "ui.html").read_text(encoding="utf-8")
    script = page[page.index("<script>"):]
    for sink in ("innerHTML", "insertAdjacentHTML", "document.write", "DOMParser", "createContextualFragment"):
        assert not re.search(rf"\.{sink}\b\s*=|\.{sink}\s*\(|\b{sink}\b\s*\(", script), sink
    assert "function markdown(" in script and 'markdown(m.body)' in script


def _png(data):
    """Decode an 8-bit non-interlaced PNG with the standard library: (width, height, colour type, rows of RGBA)."""
    import struct
    import zlib

    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    w, h, depth, ctype, _, _, interlace = ihdr
    if ctype != 6 or depth != 8 or interlace:
        return w, h, ctype, None
    raw, bpp, stride, rows, prev = zlib.decompress(idat), 4, w * 4, [], bytearray(w * 4)
    for y in range(h):
        ft, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], prev[i - bpp] if i >= bpp else 0
            if ft == 1: line[i] = (line[i] + a) & 255
            elif ft == 2: line[i] = (line[i] + b) & 255
            elif ft == 3: line[i] = (line[i] + (a + b) // 2) & 255
            elif ft == 4:
                p = a + b - c; pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line); prev = line
    return w, h, ctype, rows


def test_logo_is_a_clean_transparent_pink_mark():
    """src/cortel/assets/brain-mark.png is the RGBA master; the header (1x/2x/3x) and favicons embedded in the page are
    renditions of it: transparent corners and one solid pink everywhere, so no white or grey fringe can show."""
    import base64
    import struct

    root = Path(__file__).parents[1]
    master = (root / "src" / "cortel" / "assets" / "brain-mark.png").read_bytes()
    w, h, ctype, _ = (*struct.unpack(">II", master[16:24]), master[25], None)
    assert (w, h, ctype) == (2048, 2048, 6)
    assert not (root / "src" / "cortel" / "assets" / "brain-mark.svg").exists()

    page = (root / "src" / "cortel" / "ui.html").read_text(encoding="utf-8")
    header = re.search(r"<!-- logo:header -->(.*?)<!-- /logo:header -->", page, re.S).group(1)
    icons = re.search(r"<!-- logo:favicon -->(.*?)<!-- /logo:favicon -->", page, re.S).group(1)
    assert 'id="brandMark"' in header and 'rel="icon"' in icons
    uris = re.findall(r"data:image/png;base64,([A-Za-z0-9+/=]+)", header + icons)
    sizes = []
    for uri in uris:
        w, h, ctype, rows = _png(base64.b64decode(uri))
        sizes.append(w)
        assert w == h and ctype == 6 and rows is not None
        assert rows[0][3] == rows[0][-1] == rows[-1][3] == rows[-1][-1] == 0  # transparent corners
        colours = {bytes(r[i:i + 3]) for r in rows for i in range(0, len(r), 4) if r[i + 3]}
        assert colours == {bytes((238, 150, 174))}, colours
    assert sizes == [84, 56, 28, 32, 64]  # <source> 3x, 2x, <img> 1x, then the favicons


# --------------------------------------------------------------------------- shared colours + project filter

_PAGE = Path(__file__).parents[1] / "src" / "cortel" / "ui.html"


def _run_pure(snippet: str):
    """Run the page's DOM-free block (Colors, projectOptions) in Node and return the snippet's JSON result."""
    import shutil

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    page = _PAGE.read_text(encoding="utf-8")
    block = page[page.index("// pure:begin"):page.index("// pure:end")]
    script = f"{block}\nprocess.stdout.write(JSON.stringify((() => {{ {snippet} }})()));"
    out = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def _hsl(hexcolor: str) -> tuple[float, float, float]:
    import colorsys

    r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h * 360, s, l


def _mix(fg: str, bg: str, pct: float) -> str:
    """CSS color-mix(in srgb, fg pct%, bg)."""
    ch = [round(int(fg[i:i + 2], 16) * pct + int(bg[i:i + 2], 16) * (1 - pct)) for i in (1, 3, 5)]
    return "#" + "".join(f"{c:02x}" for c in ch)


_MANY = [f"project-{i:02d}" for i in range(30)]
_RECORDS = [{"project": p, "type": "note", "status": "active"} for i, p in enumerate(_MANY) for _ in range(30 - i)]


def test_many_projects_never_fall_back_to_grey():
    res = _run_pure(f"""
        const recs = {json.dumps(_RECORDS)};
        const info = Colors.setData(recs);
        const out = {{}};
        for (const t of ["light", "dark"]) out[t] = info.keys.project.map((p) => Colors.color("project", p, t));
        Colors.setData(recs);  // a reload maps every project to the same colour again
        out.again = info.keys.project.map((p) => Colors.color("project", p, "light"));
        out.unknown = Colors.color("project", "not-loaded-yet", "dark");
        out.series = Colors.SERIES;
        return out;""")
    for theme in ("light", "dark"):
        colors = res[theme]
        assert colors[:8] == res["series"][theme]  # curated palette first, biggest project first
        assert len(set(colors)) == len(colors) == 30  # 22 generated colours, all different
        curated_hues = [_hsl(c)[0] for c in res["series"][theme]]
        for c in colors[8:] + ([res["unknown"]] if theme == "dark" else []):
            h, s, l = _hsl(c)
            assert s >= 0.5, (theme, c)  # saturated, never a neutral grey
            assert (0.38 <= l <= 0.52) if theme == "light" else (0.56 <= l <= 0.72), (theme, c)
            assert min(abs((h - ch + 180) % 360 - 180) for ch in curated_hues) >= 9.5, (theme, c)
    assert res["again"] == res["light"]


def test_project_colours_depend_on_the_name_not_on_the_other_projects():
    res = _run_pure(f"""
        const recs = {json.dumps(_RECORDS)};
        Colors.setData(recs); const a = Colors.color("project", "project-25", "light");
        Colors.setData(recs.filter((r) => r.project !== "project-12")); const b = Colors.color("project", "project-25", "light");
        return [a, b];""")
    assert res[0] == res[1]


@pytest.mark.parametrize("selector,pct", [(":root", 0.10), (':root[data-theme="dark"]', 0.15)])
def test_key_badges_stay_readable_on_every_tint(selector, pct):
    """Type/project badges keep --text on a faint tint of the key colour (.b-key in ui.html)."""
    css = _PAGE.read_text(encoding="utf-8")
    assert f"color-mix(in srgb, var(--c) {int(pct * 100)}%, var(--surface))" in css
    t = _tokens(css, selector)
    theme = "dark" if "dark" in selector else "light"
    res = _run_pure(f"""
        Colors.setData({json.dumps(_RECORDS)});
        return {json.dumps(_MANY)}.map((p) => Colors.color("project", p, "{theme}"));""")
    for c in res:
        for surface in ("surface",):
            assert _ratio(t["text"], _mix(c, t[surface], pct)) >= 4.5, (selector, c)


def test_fully_archived_projects_are_listed_only_while_archived_memories_show():
    recs = [{"project": "Live", "status": "active"}, {"project": "Live", "status": "archived"},
            {"project": "Gone", "status": "archived"}, {"project": "Gone", "status": "archived"},
            {"project": "Old", "status": "superseded"}]
    res = _run_pure(f"""
        const recs = {json.dumps(recs)};
        return Object.fromEntries([["active", ""], ["superseded", ""], ["", ""], ["archived", ""], ["active", "Gone"]]
          .map(([st, sel]) => [st + "|" + sel, projectOptions(recs, st, sel)]));""")
    names = {k: [p["name"] for p in v] for k, v in res.items()}
    assert names["active|"] == names["superseded|"] == ["Live", "Old"]
    assert names["|"] == names["archived|"] == ["Gone", "Live", "Old"]
    assert [p for p in res["|"] if p["archivedOnly"]] == [{"name": "Gone", "archivedOnly": True}]
    assert names["active|Gone"] == ["Gone", "Live", "Old"]  # the selected project stays in the dropdown


def test_graph_and_memories_share_one_colour_mapping():
    page = _PAGE.read_text(encoding="utf-8")
    script = page[page.index("<script>"):]
    assert script.count("Colors.setData(") == 2  # Memories load and Graph load feed the same mapping
    assert "Colors.color(G.colorBy" in script and 'keyBadge("type"' in script and 'keyBadge("project"' in script
    assert "series:" not in script and "b-type" not in page  # no second palette and no one-colour type badge left
