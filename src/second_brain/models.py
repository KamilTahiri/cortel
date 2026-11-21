"""Schemas for Atomic Knowledge Units (AKUs)."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

MEMORY_TYPES: dict[str, str] = {
    "decision": "dec",
    "architecture": "arch",
    "bugfix": "bug",
    "workflow": "wf",
    "note": "note",
}
STATUSES = ("active", "superseded", "archived")
RELATIONS = ("relates_to", "supersedes", "superseded_by")

ID_RE = re.compile(r"^[a-z]+_[0-9a-f]{6}$")
_INVALID_DIR_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_timestamp(value: Any) -> str:
    """YAML may parse timestamps into datetime objects; normalise to ISO-8601 Z strings."""
    if value is None or value == "":
        return utc_now()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def new_id(memory_type: str) -> str:
    return f"{MEMORY_TYPES[memory_type]}_{secrets.token_hex(3)}"


def slugify(text: str, max_len: int = 50) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len].rstrip("-")) or "memory"


def project_key(name: str) -> str:
    """Comparison key for project names: case- and surrounding-whitespace-insensitive."""
    return " ".join((name or "").split()).casefold()


def safe_dirname(name: str) -> str:
    cleaned = _INVALID_DIR_CHARS.sub("_", name).strip().rstrip(".")
    return cleaned or "default"


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(v).strip() for v in value if v is not None and str(v).strip()]


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


@dataclass
class Memory:
    id: str
    title: str
    type: str
    project: str
    status: str = "active"
    created: str = field(default_factory=utc_now)
    updated: str = field(default_factory=utc_now)
    supersedes: str | None = None
    superseded_by: str | None = None
    relates_to: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source_ref: list[str] = field(default_factory=list)
    summary: str = ""
    body: str = ""

    def validate(self) -> None:
        if not self.id:
            raise ValueError("memory is missing an 'id'")
        if self.type not in MEMORY_TYPES:
            raise ValueError(f"invalid type {self.type!r}; expected one of {list(MEMORY_TYPES)}")
        if self.status not in STATUSES:
            raise ValueError(f"invalid status {self.status!r}; expected one of {list(STATUSES)}")
        if not self.title.strip():
            raise ValueError("title must not be empty")
        if not self.project.strip():
            raise ValueError("project must not be empty")

    @classmethod
    def from_frontmatter(cls, meta: dict[str, Any], body: str) -> "Memory":
        mem = cls(
            id=str(meta.get("id") or "").strip(),
            title=str(meta.get("title") or "").strip(),
            type=str(meta.get("type") or "note").strip(),
            project=str(meta.get("project") or "default").strip(),
            status=str(meta.get("status") or "active").strip(),
            created=normalize_timestamp(meta.get("created")),
            updated=normalize_timestamp(meta.get("updated") or meta.get("created")),
            supersedes=(str(meta["supersedes"]).strip() or None) if meta.get("supersedes") else None,
            superseded_by=(str(meta["superseded_by"]).strip() or None) if meta.get("superseded_by") else None,
            relates_to=_dedupe(_str_list(meta.get("relates_to"))),
            tags=_dedupe(_str_list(meta.get("tags"))),
            source_ref=_dedupe(_str_list(meta.get("source_ref"))),
            summary=str(meta.get("summary") or "").strip(),
            body=body,
        )
        mem.validate()
        return mem

    def frontmatter(self) -> dict[str, Any]:
        """Ordered frontmatter mapping, matching the documented file format."""
        return {
            "id": self.id,
            "title": self.title,
            "type": self.type,
            "project": self.project,
            "status": self.status,
            "created": self.created,
            "updated": self.updated,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "relates_to": list(self.relates_to),
            "tags": list(self.tags),
            "source_ref": list(self.source_ref),
            "summary": self.summary,
        }

    def edges(self) -> list[tuple[str, str, str]]:
        out = [(self.id, target, "relates_to") for target in self.relates_to if target != self.id]
        if self.supersedes:
            out.append((self.id, self.supersedes, "supersedes"))
        if self.superseded_by:
            out.append((self.id, self.superseded_by, "superseded_by"))
        return out

    def fts_body(self) -> str:
        """Body text for the keyword index; code pointers are appended so a search for a
        file path or commit SHA finds the memories that cite it."""
        return self.body + "\n" + " ".join(self.source_ref) if self.source_ref else self.body

    def embedding_text(self) -> str:
        return f"{self.title}. {self.summary}. Tags: {', '.join(self.tags)}"
