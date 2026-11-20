"""Markdown + YAML frontmatter reader/writer."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import yaml

from second_brain.models import Memory

_DELIM = "---"


class ParseError(ValueError):
    pass


def split_frontmatter(text: str) -> tuple[dict, str]:
    text = text.lstrip("﻿")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != _DELIM:
        raise ParseError("file does not start with a YAML frontmatter block")
    for i in range(1, len(lines)):
        if lines[i].strip() == _DELIM:
            raw = "".join(lines[1:i])
            body = "".join(lines[i + 1 :])
            try:
                meta = yaml.safe_load(raw) or {}
            except yaml.YAMLError as exc:
                raise ParseError(f"invalid YAML frontmatter: {exc}") from exc
            if not isinstance(meta, dict):
                raise ParseError("frontmatter must be a YAML mapping")
            return meta, body.lstrip("\r\n")
    raise ParseError("unterminated YAML frontmatter block")


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: Path) -> tuple[Memory, str]:
    """Parse a memory file. Returns (memory, sha256 of the raw bytes)."""
    data = Path(path).read_bytes()
    meta, body = split_frontmatter(data.decode("utf-8"))
    try:
        mem = Memory.from_frontmatter(meta, body)
    except ValueError as exc:
        raise ParseError(str(exc)) from exc
    return mem, content_hash(data)


def read_raw(path: Path) -> tuple[dict, str]:
    meta, body = split_frontmatter(Path(path).read_text(encoding="utf-8"))
    return meta, body


def render(mem: Memory) -> str:
    fm = yaml.safe_dump(
        mem.frontmatter(), sort_keys=False, allow_unicode=True, default_flow_style=False, width=1000
    )
    body = mem.body.strip("\r\n")
    return f"{_DELIM}\n{fm}{_DELIM}\n\n{body}\n"


def write_file(path: Path, mem: Memory) -> str:
    """Atomically write a memory file. Returns the content hash of what was written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = render(mem).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".partial", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return content_hash(data)
