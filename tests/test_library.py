"""Reference library: PDF/HTML/Markdown/text ingestion, locators, chunk retrieval, URL
ingestion, lifecycle (re-ingest, remove, rebuild, model switch, doctor) and the hard
boundary with search_index."""

import functools
import http.server
import json
import threading
from pathlib import Path

import pytest

from second_brain.brain import Brain
from second_brain.cli import main as cli_main, rebuild
from second_brain.config import DEFAULT_MODEL
from second_brain.doctor import run as run_doctor
from second_brain.embeddings import FastEmbedEmbedder, HashEmbedder
from second_brain.extract import chunk_segments, extract_html, extract_markdown, windows


def make_pdf(pages: list[str]) -> bytes:
    """A minimal, valid multi-page PDF with one line of Helvetica text per line of input."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        lines = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in text.split("\n")]
        ops = "BT /F1 11 Tf 14 TL 40 800 Td " + " ".join(f"({ln}) Tj T*" for ln in lines) + " ET"
        objs.append(f"<< /Length {len(ops.encode('latin-1'))} >>\nstream\n{ops}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


MANUAL = [
    "Installation guide\nUnpack the archive and run setup.exe as administrator.\nThe installer needs 2 GB of free disk space.",
    "Network configuration\nThe gateway listens on port 8443 with TLS.\nSet GATEWAY_TIMEOUT=30 to change the request timeout.",
    "Troubleshooting\nError E-4012 means the license file is missing.\nCopy license.key to the config folder and restart.",
]


@pytest.fixture
def hbrain(settings):
    b = Brain(settings, embedder=HashEmbedder())
    yield b
    b.close()


@pytest.fixture
def docs_dir(tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    (d / "manual.pdf").write_bytes(make_pdf(MANUAL))
    (d / "guide.md").write_text(
        "# Deploy guide\n\nIntro text.\n\n## Rolling back\n\nRun `deploy rollback --to previous` to restore "
        "the last release.\n\n```\n# not a heading\n```\n", encoding="utf-8")
    (d / "notes.txt").write_text("first paragraph about invoices\n\n\nsecond paragraph about quarterly VAT returns\n",
                                 encoding="utf-8")
    (d / "page.html").write_text(
        "<html><head><title>Cache docs</title><style>.x{}</style></head><body><nav>Home Menu Login</nav>"
        "<h1 id='top'>Cache</h1><p>Entries expire after ten minutes.</p><h2>Eviction policy</h2>"
        "<p>Least recently used entries are evicted first.</p><script>var tracking=1;</script>"
        "<footer>Copyright footer</footer></body></html>", encoding="utf-8")
    return d


def _sources(results):
    return [r["source"] for r in results]


# --------------------------------------------------------------------------- extraction units


def test_chunking_overlaps_and_keeps_the_first_words_anchor():
    segs = [("page=1", " ".join(f"a{i}" for i in range(200))), ("page=2", " ".join(f"b{i}" for i in range(500)))]
    chunks = chunk_segments(segs, size=300, overlap=50)
    assert [len(t.split()) for _, t in chunks] == [300, 300, 200]
    assert [a for a, _ in chunks] == ["page=1", "page=2", "page=2"]
    assert chunks[1][1].split()[0] == "b50"  # starts 250 words in: 50 words overlap
    assert chunks[0][1].split()[-50:] == chunks[1][1].split()[:50]
    assert [len(w.split()) for w in windows(" ".join(["x"] * 300))] == [80, 80, 80, 60]
    assert [len(w.split()) for w in windows(" ".join(["x"] * 170))] == [80, 90]  # tiny tail merged


def test_html_and_markdown_extraction():
    html = extract_html(b"<title>T</title><nav>menu</nav><h2 id='x'>Sec A</h2><p>body a</p>"
                        b"<h3>Sec &amp; B</h3><p>body&nbsp;b</p><script>evil()</script>")
    assert html.title == "T"
    assert [a for a, _ in html.segments] == ["x", "sec-b"]
    assert "menu" not in str(html.segments) and "evil" not in str(html.segments)
    md = extract_markdown("# Title\n\ntext\n\n```\n# code comment\n```\n## Next step\nmore")
    assert md.title == "Title" and [a for a, _ in md.segments] == ["title", "next-step"]


# --------------------------------------------------------------------------- ingestion + search


def test_pdf_ingest_keeps_page_locators(hbrain, docs_dir, settings):
    res = hbrain.library.ingest(str(docs_dir / "manual.pdf"), "Acme")
    assert res["kind"] == "pdf" and res["chunks"] == 1 and res["id"].startswith("doc_")
    stored = settings.library_path / "Acme" / res["id"]
    assert (stored / "manual.pdf").is_file() and json.loads((stored / "meta.json").read_text())["kind"] == "pdf"

    hits = hbrain.library.search("license file missing E-4012", project="acme")
    assert hits and hits[0]["source"].startswith("manual.pdf#page=") and "E-4012" in hits[0]["snippet"]
    assert "project" not in hits[0]  # implied by the filter


def test_long_pdf_chunks_point_at_the_right_page(hbrain, tmp_path):
    filler = "\n".join(" ".join(f"lorem{i}{j}" for j in range(12)) for i in range(30))  # ~360 words a page
    pages = [f"Chapter {n}\n{filler}" for n in range(1, 5)]
    pages[2] = pages[2].replace("lorem50", "flux-capacitor calibration needs 1.21 gigawatts lorem50", 1)
    pdf = tmp_path / "big.pdf"
    pdf.write_bytes(make_pdf(pages))
    res = hbrain.library.ingest(str(pdf), "Acme")
    assert res["chunks"] >= 4
    [top, *_] = hbrain.library.search("flux-capacitor gigawatts")
    assert top["source"] == "big.pdf#page=3" and "gigawatts" in top["snippet"]
    assert len(top["snippet"].split()) <= 62


def test_markdown_text_and_html_locators(hbrain, docs_dir):
    for name in ("guide.md", "notes.txt", "page.html"):
        hbrain.library.ingest(str(docs_dir / name), "Acme")
    assert _sources(hbrain.library.search("deploy rollback previous"))[0] == "guide.md#deploy-guide"
    assert _sources(hbrain.library.search("quarterly VAT returns"))[0] == "notes.txt#L4"  # the matching paragraph, not the chunk start
    [hit, *_] = hbrain.library.search("least recently used eviction")
    assert hit["source"] == "page.html#eviction-policy" and hit["title"] == "Cache docs"
    assert hbrain.library.search("tracking Copyright Login") == []  # script/footer/nav are not indexed


def test_url_ingest(hbrain, docs_dir):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(docs_dir))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/page.html#ignored"
        res = hbrain.library.ingest(url, "Web")
        assert res["kind"] == "html" and res["source"] == url.split("#")[0]
        [hit] = hbrain.library.search("eviction least recently used", project="web", limit=1)
        assert hit["source"].startswith(url.split("#")[0] + "#")
        pdf = hbrain.library.ingest(f"http://127.0.0.1:{srv.server_address[1]}/manual.pdf", "Web")
        assert pdf["kind"] == "pdf"
    finally:
        srv.shutdown()
        srv.server_close()


def test_unsupported_and_empty_inputs_are_rejected(hbrain, tmp_path):
    (tmp_path / "a.exe").write_bytes(b"MZ")
    with pytest.raises(ValueError, match="unsupported file type"):
        hbrain.library.ingest(str(tmp_path / "a.exe"), "p")
    (tmp_path / "scan.pdf").write_bytes(make_pdf([""]))
    with pytest.raises(ValueError, match="no extractable text"):
        hbrain.library.ingest(str(tmp_path / "scan.pdf"), "p")
    with pytest.raises(ValueError, match="not a file"):
        hbrain.library.ingest(str(tmp_path / "missing.pdf"), "p")
    assert not (hbrain.settings.library_path / "p").exists() or not any((hbrain.settings.library_path / "p").iterdir())
    res = hbrain.library.search("anything", project="nope")
    assert res["results"] == [] and "Library projects" in res["hint"]


# --------------------------------------------------------------------------- the hard boundary


def test_search_index_and_search_library_never_mix(hbrain, docs_dir):
    mem = hbrain.write_memory("Gateway port decision", "decision", "Acme",
                              "The gateway listens on port 8443 with TLS.", "Chosen for GATEWAY_TIMEOUT tests.")
    doc = hbrain.library.ingest(str(docs_dir / "manual.pdf"), "Acme")
    for q in ("gateway port 8443 TLS", "GATEWAY_TIMEOUT", "license E-4012", "installer disk space"):
        mems = hbrain.search_index(q)
        assert all(r["id"].split("_")[0] != "doc" for r in mems), q
        assert all("source" not in r for r in mems), q
        lib = hbrain.library.search(q)
        assert all(r["doc"] == doc["id"] for r in lib), q
    assert [r["id"] for r in hbrain.search_index("gateway port 8443")] == [mem["id"]]
    assert hbrain.search_index("license E-4012 config folder") == []
    # The library never shows up in the memory index tables either.
    c = hbrain.db.conn
    assert c.execute("SELECT count(*) FROM nodes WHERE id LIKE 'doc_%'").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM nodes_fts WHERE id LIKE 'doc_%'").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM nodes_vec").fetchone()[0] == 1
    assert hbrain.sync()["indexed"] == 0  # vault sync ignores library/


def test_mcp_tool(hbrain, docs_dir, monkeypatch):
    from second_brain import server

    monkeypatch.setattr(server, "_brain", hbrain)
    hbrain.library.ingest(str(docs_dir / "guide.md"), "Acme")
    [hit] = json.loads(server.search_library("rollback previous release", limit=1))
    assert set(hit) == {"source", "title", "doc", "project", "snippet"}
    assert "search_library" in server.INSTRUCTIONS


# --------------------------------------------------------------------------- lifecycle


def test_reingest_replaces_and_remove_deletes(hbrain, docs_dir, settings):
    md = docs_dir / "guide.md"
    first = hbrain.library.ingest(str(md), "Acme")
    md.write_text("# Deploy guide\n\nNow uses blue-green switchover.\n", encoding="utf-8")
    again = hbrain.library.ingest(str(md), "ACME")  # same project, other spelling
    assert again["id"] == first["id"] and again["project"] == "Acme"
    assert len(hbrain.library.list()) == 1
    assert hbrain.library.search("rollback previous") == []
    assert hbrain.library.search("blue-green switchover")
    other = hbrain.library.ingest(str(md), "Other")
    assert other["id"] != first["id"]

    hbrain.library.remove(first["id"])
    assert not (settings.library_path / "Acme").exists()
    assert [d["id"] for d in hbrain.library.list()] == [other["id"]]
    c = hbrain.db.conn
    assert c.execute("SELECT count(*) FROM docs_chunks WHERE doc_id = ?", (first["id"],)).fetchone()[0] == 0
    with pytest.raises(ValueError, match="unknown library document"):
        hbrain.library.remove(first["id"])


def test_rebuild_doctor_and_model_switch(settings, docs_dir):
    b = Brain(settings, embedder=HashEmbedder(dim=384))
    b.write_memory("A memory", "note", "Acme", "Something durable.", "Body.")
    ids = [b.library.ingest(str(docs_dir / n), "Acme")["id"] for n in ("manual.pdf", "guide.md")]
    b.db.conn.execute("DELETE FROM docs_fts")  # drift the index
    b.close()
    report = run_doctor(settings)
    assert {i["kind"] for i in report["issues"]} == {"row_count_mismatch"}

    stats = rebuild(settings, embedder=HashEmbedder(dim=384))
    assert stats["nodes"] == 1 and stats["library"] == {"docs": 2, "chunks": 2, "failed": 0}
    assert run_doctor(settings)["ok"]

    # A model switch drops the library vectors; doctor flags it, --fix re-embeds.
    b = Brain(settings, embedder=HashEmbedder(dim=256))
    b.close()
    report = run_doctor(settings)
    assert "library_unembedded" in {i["kind"] for i in report["issues"]}
    fixed = run_doctor(settings, apply_fixes=True, embedder=HashEmbedder(dim=256))
    assert fixed["ok"], fixed

    # A document folder deleted by hand, and one copied in by hand (e.g. from another machine).
    import shutil
    shutil.copytree(settings.library_path / "Acme" / ids[1], settings.library_path.parent / "keep")
    shutil.rmtree(settings.library_path / "Acme" / ids[0])
    kinds = {i["kind"] for i in run_doctor(settings)["issues"]}
    assert kinds == {"library_stale_row"}
    b = Brain(settings, embedder=HashEmbedder(dim=256))
    try:
        assert b.library.sync()["removed"] == 1
        assert [d["id"] for d in b.library.list()] == [ids[1]]
    finally:
        b.close()
    assert run_doctor(settings)["ok"]


def test_cli_ingest_list_remove(settings, docs_dir, capsys, monkeypatch):
    monkeypatch.setenv("SECOND_BRAIN_EMBEDDER", "hash")
    monkeypatch.setenv("SECOND_BRAIN_LIBRARY", str(settings.library_path))
    base = ["--vault", str(settings.vault_dir), "--db", str(settings.db_path)]
    assert cli_main(base + ["ingest", str(docs_dir), "--project", "Acme"]) == 0
    lines = [json.loads(ln) for ln in capsys.readouterr().out.splitlines()]
    assert sorted(r["kind"] for r in lines) == ["html", "markdown", "pdf", "text"]
    assert cli_main(base + ["ingest-list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 4
    assert cli_main(base + ["search", "--library", "rollback previous", "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["source"].startswith("guide.md#")
    assert cli_main(base + ["ingest-remove", listed[0]["id"], "doc_00000000"]) == 1
    assert cli_main(base + ["ingest", str(docs_dir / "x.exe"), "--project", "Acme"]) == 1


# --------------------------------------------------------------------------- real model


@pytest.fixture
def real_brain(settings, embedder):
    if not (isinstance(embedder, FastEmbedEmbedder) and embedder.name == DEFAULT_MODEL):
        pytest.skip("needs the real embedding model")
    b = Brain(settings, embedder=embedder)
    yield b
    b.close()


def test_semantic_and_cross_lingual_library_search(real_brain, docs_dir):
    for name in ("manual.pdf", "page.html", "guide.md"):
        real_brain.library.ingest(str(docs_dir / name), "Acme")
    assert _sources(real_brain.library.search("how much free storage does the setup require"))[0].startswith("manual.pdf")
    assert _sources(real_brain.library.search("hoe lang blijven items in de cache"))[0].startswith("page.html")
    for nonsense in ("recept voor erwtensoep", "blorp snarf wibble", "world cup final score", "lorem ipsum dolor"):
        assert real_brain.library.search(nonsense) == [], nonsense
