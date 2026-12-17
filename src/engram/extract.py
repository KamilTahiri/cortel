"""Text extraction for the reference library: PDF (pypdf), HTML (stdlib), Markdown and text.

Every extractor returns segments of `(anchor, text)`, where the anchor becomes the locator
suffix of a chunk: `page=12` for PDFs, a heading id/slug for HTML and Markdown, `L40` for
plain text. No network, no model, no external binaries.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

KINDS = {
    ".pdf": "pdf",
    ".html": "html", ".htm": "html", ".xhtml": "html",
    ".md": "markdown", ".markdown": "markdown",
    ".txt": "text", ".text": "text", ".rst": "text", ".log": "text", ".adoc": "text",
}
CONTENT_TYPES = {
    "application/pdf": "pdf",
    "text/html": "html", "application/xhtml+xml": "html",
    "text/markdown": "markdown", "text/x-markdown": "markdown",
    "text/plain": "text",
}


class ExtractionError(ValueError):
    pass


@dataclass
class Extracted:
    title: str
    segments: list[tuple[str, str]] = field(default_factory=list)


def slug(text: str) -> str:
    """GitHub-style heading anchor."""
    s = re.sub(r"[^\w\- ]", "", text.strip().lower(), flags=re.UNICODE)
    return re.sub(r"\s+", "-", s).strip("-")[:80]


def decode(data: bytes, charset: str | None = None) -> str:
    for enc in (charset, "utf-8-sig"):
        if enc:
            try:
                return data.decode(enc)
            except (LookupError, UnicodeDecodeError):
                pass
    return data.decode("cp1252", errors="replace")


# --------------------------------------------------------------------------- PDF


def extract_pdf(data: bytes) -> Extracted:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:  # pragma: no cover - declared dependency
        raise ExtractionError("PDF support needs `pip install pypdf`") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionError("the PDF is password-protected")
        title = ""
        try:
            title = str((reader.metadata or {}).get("/Title") or "").strip()
        except Exception:
            pass
        segments = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:  # one broken page must not lose the whole document
                text = ""
            if text.strip():
                segments.append((f"page={i}", text))
    except PdfReadError as exc:
        raise ExtractionError(f"unreadable PDF: {exc}") from exc
    if not segments:
        raise ExtractionError("the PDF has no extractable text (scanned images need OCR, which is not supported)")
    return Extracted(title, segments)


# --------------------------------------------------------------------------- HTML

_SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "nav", "footer", "aside", "form"}
_HEADINGS = {"h1", "h2", "h3", "h4"}
_BLOCKS = {"p", "div", "li", "ul", "ol", "br", "tr", "td", "th", "table", "section", "article", "main",
           "pre", "blockquote", "dd", "dt", "header", "figcaption", "hr"} | _HEADINGS


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_title = False
        self.title = ""
        self.heading: list[str] | None = None
        self.heading_id = ""
        self.segments: list[tuple[str, list[str]]] = [("", [])]

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in _HEADINGS and not self.skip:
            self.heading, self.heading_id = [], dict(attrs).get("id") or ""
        if tag in _BLOCKS:
            self.segments[-1][1].append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        elif tag in _HEADINGS and self.heading is not None:
            text = " ".join("".join(self.heading).split())
            self.heading = None
            if text:
                self.segments.append((self.heading_id or slug(text), [text, "\n"]))
        if tag in _BLOCKS:
            self.segments[-1][1].append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            if self.heading is not None:
                self.heading.append(data)
            else:
                self.segments[-1][1].append(data)


def extract_html(data: bytes, charset: str | None = None) -> Extracted:
    raw = data[:4096].decode("ascii", errors="ignore")
    m = re.search(r"""<meta[^>]+charset=["']?([\w-]+)""", raw, re.I)
    parser = _HTMLText()
    parser.feed(decode(data, charset or (m.group(1) if m else None)))
    parser.close()
    segments = [(a, "".join(parts)) for a, parts in parser.segments if "".join(parts).strip()]
    if not segments:
        raise ExtractionError("the page has no readable text")
    return Extracted(" ".join(parser.title.split()), segments)


# --------------------------------------------------------------------------- Markdown / text


def extract_markdown(text: str) -> Extracted:
    title, segments, anchor, buf, fence = "", [], "", [], False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if m:
            if "".join(buf).strip():
                segments.append((anchor, "\n".join(buf)))
            title = title or (m.group(2) if len(m.group(1)) == 1 else "")
            anchor, buf = slug(m.group(2)), [m.group(2)]
        else:
            buf.append(line)
    if "".join(buf).strip():
        segments.append((anchor, "\n".join(buf)))
    if not segments:
        raise ExtractionError("the file is empty")
    return Extracted(title, segments)


def extract_text(text: str) -> Extracted:
    segments, start, buf = [], 1, []
    for n, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            if not buf:
                start = n
            buf.append(line)
        elif buf:
            segments.append((f"L{start}", "\n".join(buf)))
            buf = []
    if buf:
        segments.append((f"L{start}", "\n".join(buf)))
    if not segments:
        raise ExtractionError("the file is empty")
    return Extracted("", segments)


def extract(data: bytes, kind: str, charset: str | None = None) -> Extracted:
    if kind == "pdf":
        return extract_pdf(data)
    if kind == "html":
        return extract_html(data, charset)
    if kind == "markdown":
        return extract_markdown(decode(data, charset))
    if kind == "text":
        return extract_text(decode(data, charset))
    raise ExtractionError(f"unsupported document kind: {kind}")


# --------------------------------------------------------------------------- chunking

CHUNK_WORDS = 300
CHUNK_OVERLAP = 50
# The embedding model truncates at 128 tokens (~85 words), so a chunk is embedded as several
# windows and scores by its best window.
WINDOW_WORDS = 80


def chunk_marks(segments: list[tuple[str, str]], size: int = CHUNK_WORDS,
                overlap: int = CHUNK_OVERLAP) -> list[tuple[str, list[list]]]:
    """Like chunk_segments, but each chunk carries its anchor change points
    `[[word_offset, anchor], ...]`, so a hit deep inside a chunk that spans pages 2-3 can still
    point at page 3."""
    words: list[str] = []
    anchors: list[str] = []
    for anchor, text in segments:
        ws = text.split()
        words += ws
        anchors += [anchor] * len(ws)
    out, start, step = [], 0, max(1, size - overlap)
    while start < len(words):
        end = min(start + size, len(words))
        marks = [[0, anchors[start]]]
        for i in range(start + 1, end):
            if anchors[i] != anchors[i - 1]:
                marks.append([i - start, anchors[i]])
        out.append((" ".join(words[start:end]), marks))
        if end >= len(words):
            break
        start += step
    return out


def anchor_at(marks: list[list], offset: int) -> str:
    anchor = marks[0][1] if marks else ""
    for pos, a in marks:
        if pos <= offset:
            anchor = a
    return anchor


def chunk_segments(segments: list[tuple[str, str]], size: int = CHUNK_WORDS,
                   overlap: int = CHUNK_OVERLAP) -> list[tuple[str, str]]:
    """~`size`-word chunks overlapping by `overlap` words; each keeps the anchor of its first word."""
    words: list[str] = []
    anchors: list[str] = []
    for anchor, text in segments:
        ws = text.split()
        words += ws
        anchors += [anchor] * len(ws)
    out, start, step = [], 0, max(1, size - overlap)
    while start < len(words):
        end = min(start + size, len(words))
        out.append((anchors[start], " ".join(words[start:end])))
        if end >= len(words):
            break
        start += step
    return out


def windows(text: str, size: int = WINDOW_WORDS) -> list[str]:
    words = text.split()
    parts = [words[i:i + size] for i in range(0, len(words), size)] or [[]]
    if len(parts) > 1 and len(parts[-1]) < size // 4:
        tail = parts.pop()
        parts[-1] = parts[-1] + tail
    return [" ".join(p) for p in parts]
