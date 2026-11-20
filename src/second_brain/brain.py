"""Service layer: the five memory operations, shared by the MCP server, CLI and tests."""

from __future__ import annotations

import logging
from pathlib import Path

from second_brain.config import Settings
from second_brain.database import Database
from second_brain.embeddings import Embedder, make_embedder
from second_brain.models import ID_RE, MEMORY_TYPES, Memory, new_id, safe_dirname, slugify, utc_now
from second_brain.parser import ParseError, read_file, write_file

log = logging.getLogger(__name__)


def _clean_list(values: list[str] | None) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in (values or []) if v and v.strip()))


class Brain:
    def __init__(self, settings: Settings, embedder: Embedder | None = None):
        self.settings = settings
        self.vault_dir = settings.vault_dir
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder or make_embedder(settings.embedder, settings.model_name, settings.models_dir)
        self.db = Database(settings.db_path, self.vault_dir, self.embedder)

    def close(self) -> None:
        self.db.close()

    def sync(self) -> dict[str, int]:
        return self.db.sync_vault()

    # ------------------------------------------------------------------ retrieval

    def search_index(self, query: str, project: str | None = None, include_history: bool = False,
                     limit: int = 8) -> list[dict]:
        return self.db.search(query, project=project or None, include_history=include_history, limit=limit)

    def traverse_graph(self, memory_id: str, depth: int = 1, include_history: bool = False) -> list[dict]:
        try:
            return self.db.traverse(memory_id, depth=depth, include_history=include_history)
        except KeyError:
            raise ValueError(f"unknown memory id: {memory_id}") from None

    def read_memory(self, ids: list[str]) -> list[dict]:
        results = []
        for memory_id in _clean_list(ids):
            results.append(self._read_one(memory_id, retry=True))
        return results

    def _read_one(self, memory_id: str, retry: bool) -> dict:
        row = self.db.get_node(memory_id)
        path = self.db.abspath(row["filepath"]) if row is not None else None
        if path is None or not path.exists():
            if retry:  # index may be stale (file moved while nobody was watching)
                self.db.sync_vault()
                return self._read_one(memory_id, retry=False)
            return {"id": memory_id, "error": "not found"}
        try:
            mem, _ = read_file(path)
        except ParseError as exc:
            return {"id": memory_id, "error": f"unreadable: {exc}"}
        out = {k: v for k, v in mem.frontmatter().items() if v not in (None, [], "")}
        out["filepath"] = str(path)
        out["body"] = mem.body.strip()
        if mem.status == "superseded":
            out["warning"] = (
                f"SUPERSEDED: this memory is outdated; read {mem.superseded_by} instead."
                if mem.superseded_by else "SUPERSEDED: this memory is outdated."
            )
        elif mem.status == "archived":
            out["warning"] = "ARCHIVED: this memory is no longer maintained."
        return out

    # ------------------------------------------------------------------ writes

    def _unique_id(self, memory_type: str) -> str:
        while True:
            candidate = new_id(memory_type)
            if self.db.get_node(candidate) is None and not any(self.vault_dir.rglob(f"{candidate}_*.md")):
                return candidate

    def _path_for(self, mem: Memory) -> Path:
        return self.vault_dir / safe_dirname(mem.project) / f"{mem.id}_{slugify(mem.title)}.md"

    def _link_warnings(self, ids: list[str]) -> list[str]:
        bad_format = [i for i in ids if not ID_RE.match(i)]
        known = self.db.existing_ids(ids)
        unknown = [i for i in ids if i not in known and i not in bad_format]
        warnings = []
        if unknown:
            warnings.append(f"relates_to contains unknown ids: {unknown}")
        if bad_format:
            warnings.append(f"relates_to contains malformed ids: {bad_format}")
        return warnings

    def write_memory(self, title: str, type: str, project: str, summary: str, body: str,
                     tags: list[str] | None = None, relates_to: list[str] | None = None) -> dict:
        type = (type or "").strip().lower()
        if type not in MEMORY_TYPES:
            raise ValueError(f"invalid type {type!r}; expected one of {list(MEMORY_TYPES)}")
        relates = _clean_list(relates_to)
        now = utc_now()
        mem = Memory(
            id=self._unique_id(type), title=title.strip(), type=type, project=(project or "").strip(),
            status="active", created=now, updated=now, relates_to=relates,
            tags=_clean_list(tags), summary=(summary or "").strip(), body=body or "",
        )
        mem.validate()
        path = self._path_for(mem)
        with self.db.lock:
            write_file(path, mem)
            self.db.index_file(path)
        result = {"id": mem.id, "filepath": str(path), "status": "created"}
        warnings = self._link_warnings(relates)
        if warnings:
            result["warnings"] = warnings
        return result

    def supersede_memory(self, old_id: str, title: str, summary: str, body: str,
                         tags: list[str] | None = None, relates_to: list[str] | None = None) -> dict:
        with self.db.lock:
            row = self.db.get_node(old_id)
            if row is None:
                raise ValueError(f"unknown memory id: {old_id}")
            old_path = self.db.abspath(row["filepath"])
            old, _ = read_file(old_path)  # Markdown is the source of truth
            if old.status != "active":
                hint = f" (superseded_by: {old.superseded_by})" if old.superseded_by else ""
                raise ValueError(f"{old_id} is {old.status}, only active memories can be superseded{hint}")

            now = utc_now()
            relates = [r for r in _clean_list(relates_to) if r != old_id]
            new = Memory(
                id=self._unique_id(old.type), title=title.strip(), type=old.type, project=old.project,
                status="active", created=now, updated=now, supersedes=old_id, relates_to=relates,
                tags=_clean_list(tags), summary=(summary or "").strip(), body=body or "",
            )
            new.validate()
            new_path = self._path_for(new)
            write_file(new_path, new)

            old.status = "superseded"
            old.superseded_by = new.id
            old.updated = now
            try:
                write_file(old_path, old)
            except BaseException:
                new_path.unlink(missing_ok=True)
                raise
            # One transaction for both files.
            self.db.index_files([new_path, old_path])

        result = {"old_id": old_id, "new_id": new.id, "filepath": str(new_path), "status": "superseded"}
        warnings = self._link_warnings(relates)
        if warnings:
            result["warnings"] = warnings
        return result
