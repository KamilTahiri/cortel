"""SQLite index: node registry, FTS5, vectors, knowledge graph, hybrid search.

Everything in here is derived from the Markdown vault and can be rebuilt at any time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np

from second_brain.embeddings import Embedder
from second_brain.models import Memory, project_key, utc_now
from second_brain.parser import ParseError, read_file

log = logging.getLogger(__name__)

SCHEMA_VERSION = "1"
RRF_K = 60
CANDIDATES = 50

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    type         TEXT NOT NULL,
    project      TEXT NOT NULL,
    status       TEXT NOT NULL,
    summary      TEXT NOT NULL DEFAULT '',
    tags         TEXT NOT NULL DEFAULT '[]',
    filepath     TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    embed_hash   TEXT
);
CREATE INDEX IF NOT EXISTS idx_nodes_status_project ON nodes(status, project);
CREATE TABLE IF NOT EXISTS edges (
    source_id     TEXT NOT NULL,
    target_id     TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    PRIMARY KEY (source_id, target_id, relation_type)
);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
CREATE TABLE IF NOT EXISTS parse_errors (
    filepath TEXT PRIMARY KEY,
    error    TEXT NOT NULL,
    seen_at  TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    id, title, summary, tags, body,
    tokenize = "porter unicode61 tokenchars '_'"
);
-- Reference library (see library.py): a separate layer that search() never reads.
CREATE TABLE IF NOT EXISTS docs (
    id           TEXT PRIMARY KEY,
    project      TEXT NOT NULL,
    title        TEXT NOT NULL,
    source       TEXT NOT NULL,
    kind         TEXT NOT NULL,
    dir          TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    ingested_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS docs_chunks (
    id       TEXT PRIMARY KEY,
    doc_id   TEXT NOT NULL,
    ord      INTEGER NOT NULL,
    locator  TEXT NOT NULL,
    text     TEXT NOT NULL,
    marks    TEXT NOT NULL DEFAULT '[]',
    n_vec    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_docs_chunks_doc ON docs_chunks(doc_id, ord);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    id UNINDEXED, text,
    tokenize = "porter unicode61 tokenchars '_'"
);
"""


# --------------------------------------------------------------------------- vectors


class _SqliteVecStore:
    backend = "sqlite-vec"

    def __init__(self, conn: sqlite3.Connection, dim: int, table: str = "nodes_vec"):
        import sqlite_vec

        self._ser = sqlite_vec.serialize_float32
        self.conn = conn
        self.dim = dim
        self.table = table

    def create(self) -> None:
        self.conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.table} USING vec0("
            f"id TEXT PRIMARY KEY, embedding float[{self.dim}] distance_metric=cosine)"
        )

    def upsert(self, node_id: str, vec: np.ndarray) -> None:
        self.conn.execute(f"DELETE FROM {self.table} WHERE id = ?", (node_id,))
        self.conn.execute(
            f"INSERT INTO {self.table}(id, embedding) VALUES (?, ?)",
            (node_id, self._ser(np.asarray(vec, dtype=np.float32).tolist())),
        )

    def delete(self, node_id: str) -> None:
        self.conn.execute(f"DELETE FROM {self.table} WHERE id = ?", (node_id,))

    def clear(self) -> None:
        self.conn.execute(f"DELETE FROM {self.table}")

    def has(self, node_id: str) -> bool:
        return self.conn.execute(f"SELECT 1 FROM {self.table} WHERE id = ?", (node_id,)).fetchone() is not None

    def search(self, qvec: np.ndarray) -> list[tuple[str, float]]:
        total = self.conn.execute(f"SELECT count(*) FROM {self.table}").fetchone()[0]
        if not total:
            return []
        rows = self.conn.execute(
            f"SELECT id, distance FROM {self.table} WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (self._ser(np.asarray(qvec, dtype=np.float32).tolist()), min(total, 4096)),
        ).fetchall()
        return [(r[0], 1.0 - float(r[1])) for r in rows]


class _NumpyVecStore:
    """Fallback when sqlite-vec cannot be loaded: brute-force cosine over BLOBs."""

    backend = "numpy"

    def __init__(self, conn: sqlite3.Connection, dim: int, table: str = "nodes_vec"):
        self.conn = conn
        self.dim = dim
        self.table = table

    def create(self) -> None:
        self.conn.execute(
            f"CREATE TABLE IF NOT EXISTS {self.table} (id TEXT PRIMARY KEY, embedding BLOB NOT NULL)"
        )

    def upsert(self, node_id: str, vec: np.ndarray) -> None:
        self.conn.execute(
            f"INSERT OR REPLACE INTO {self.table}(id, embedding) VALUES (?, ?)",
            (node_id, np.asarray(vec, dtype=np.float32).tobytes()),
        )

    def delete(self, node_id: str) -> None:
        self.conn.execute(f"DELETE FROM {self.table} WHERE id = ?", (node_id,))

    def clear(self) -> None:
        self.conn.execute(f"DELETE FROM {self.table}")

    def has(self, node_id: str) -> bool:
        return self.conn.execute(f"SELECT 1 FROM {self.table} WHERE id = ?", (node_id,)).fetchone() is not None

    def search(self, qvec: np.ndarray) -> list[tuple[str, float]]:
        rows = self.conn.execute(f"SELECT id, embedding FROM {self.table}").fetchall()
        if not rows:
            return []
        ids = [r[0] for r in rows]
        mat = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), self.dim)
        sims = mat @ np.asarray(qvec, dtype=np.float32)
        order = np.argsort(-sims)
        return [(ids[i], float(sims[i])) for i in order]


def _load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    if os.environ.get("SECOND_BRAIN_VECTOR_BACKEND", "").lower() == "numpy":
        return False
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return True
    except Exception as exc:  # AttributeError, ImportError, sqlite3.OperationalError
        log.warning("sqlite-vec unavailable (%s); using numpy cosine fallback", exc)
        return False


# --------------------------------------------------------------------------- helpers


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Function words (English + Dutch) that would otherwise turn every natural-language query
# into a keyword hit on every memory ("how do I ...", "wat is de ..."), defeating the
# similarity gate. Only dropped while at least one content word remains.
STOPWORDS = frozenset("""
a an and are as at be been but by can do does did for from had has have how i if in into is it
its me my no not of on or our so than that the their them then there these they this to was we
were what when where which who why will with you your
aan al alle als bij dan dat de deze die dit door dus een en er geen ha hebben heb heeft hem het
hier hij hoe hun ik in is je jij jouw kan kunnen maar me men met mijn moet moeten na naar niet
niets nog nu of om onder ons onze ook op over te tegen toch tot u uit van veel voor waar wanneer
waarom was wat we welk welke wie wij wil wordt worden zal ze zelf zij zijn zo zou zullen
""".split())
_MIN_KEYWORD_COVERAGE = 0.5

_IDENT_EDGE = "\"'`()[]{}<>,;:!?"


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def fts_terms(query: str, max_terms: int = 32) -> list[str]:
    """Distinct words of a query, without stopwords while content words remain."""
    terms = list(dict.fromkeys(t for t in re.findall(r"\w+", query, flags=re.UNICODE)))
    content = [t for t in terms if t.lower() not in STOPWORDS]
    return (content or terms)[:max_terms]


def build_fts_query(query: str, max_terms: int = 32) -> str | None:
    """Turn free text into a safe FTS5 OR-query of quoted terms (BM25 does the ranking)."""
    terms = fts_terms(query, max_terms)
    if not terms:
        return None
    return " OR ".join(_quote(t) for t in terms)


def identifier_tokens(query: str) -> list[str]:
    """Identifier-like words of a query: error codes, file paths, versions, SHAs, snake_case
    (anything with `_`, a digit, `.` or `/`). Memories containing all of them rank first."""
    out = []
    for raw in query.split():
        tok = raw.strip(_IDENT_EDGE).rstrip(".")
        if len(tok) >= 3 and re.search(r"[_\d./]", tok) and re.search(r"[^\W_]", tok):
            out.append(tok)
    return list(dict.fromkeys(out))


# Content-free probe queries. A memory's mean similarity to them is its "baseline": with
# bge-small every text scores ~0.5-0.6 against anything, and generic memories score higher,
# so a vector-only hit must also beat its own baseline by `min_margin`.
BASELINE_ANCHORS = ("test", "hello world", "something", "a b c", "random words", "lorem", "the",
                    "query", "zzz", "asdfgh")


@dataclass
class _Parsed:
    path: Path
    rel: str
    mem: Memory
    chash: str


# --------------------------------------------------------------------------- database


class Database:
    def __init__(self, db_path: Path, vault_dir: Path, embedder: Embedder,
                 min_similarity: float | None = None):
        self.db_path = Path(db_path)
        self.vault_dir = Path(vault_dir).resolve()
        self.embedder = embedder
        # Vector-only hits below this cosine similarity are dropped, so unrelated queries can
        # return []. Calibrated per model (see embeddings.MIN_SIMILARITY).
        self.min_similarity = (min_similarity if min_similarity is not None
                               else getattr(embedder, "min_similarity", None))
        self.min_margin = getattr(embedder, "min_margin", None)
        self._baselines: dict[str, float] | None = None  # node id -> mean anchor similarity
        # The anchors are constant, so their query vectors are embedded once per Database;
        # a vector change then only re-runs the cheap vector scans, not ~10 model calls.
        self._anchor_vecs: list[np.ndarray] | None = None
        self.lock = threading.RLock()
        self._tx_depth = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA busy_timeout=10000")
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            store_cls = _SqliteVecStore if _load_sqlite_vec(self.conn) else _NumpyVecStore
            self.vec = store_cls(self.conn, embedder.dim)
            self.docs_vec = store_cls(self.conn, embedder.dim, table="docs_vec")
            self._init_schema()
        except BaseException:
            self.conn.close()  # e.g. a corrupt file: don't keep it locked (Windows)
            raise

    # ------------------------------------------------------------------ plumbing

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            if self._tx_depth == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            self._tx_depth += 1
            try:
                yield self.conn
            except BaseException:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    self.conn.execute("ROLLBACK")
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    self.conn.execute("COMMIT")

    def _init_schema(self) -> None:
        with self.transaction() as c:
            for stmt in _SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            meta = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}
            wanted = {
                "schema_version": SCHEMA_VERSION,
                "embed_model": self.embedder.name,
                "embed_dim": str(self.embedder.dim),
                "vec_backend": self.vec.backend,
            }
            if any(meta.get(k) != v for k, v in wanted.items() if k != "schema_version") and meta:
                log.warning("embedding config changed (%s -> %s); vectors will be recomputed", meta, wanted)
                c.execute("DROP TABLE IF EXISTS nodes_vec")
                c.execute("UPDATE nodes SET embed_hash = NULL")
                c.execute("DROP TABLE IF EXISTS docs_vec")
                c.execute("UPDATE docs_chunks SET n_vec = 0")  # library.ensure_vectors() refills
            self.vec.create()
            self.docs_vec.create()
            for k, v in wanted.items():
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (k, v))

    def rel(self, path: Path) -> str:
        p = Path(path)
        if not p.is_absolute():
            p = self.vault_dir / p
        return p.resolve().relative_to(self.vault_dir).as_posix()

    def abspath(self, rel: str) -> Path:
        return self.vault_dir / Path(rel)

    # ------------------------------------------------------------------ reads

    def get_node(self, node_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()

    def node_by_path(self, rel: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM nodes WHERE filepath = ?", (rel,)).fetchone()

    def existing_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        q = ",".join("?" * len(ids))
        return {r[0] for r in self.conn.execute(f"SELECT id FROM nodes WHERE id IN ({q})", ids)}

    def edge_map(self, ids: list[str], relation: str) -> dict[str, list[str]]:
        """Outgoing targets of one relation type for each id (sorted, deterministic)."""
        out: dict[str, list[str]] = {i: [] for i in ids}
        if not ids:
            return out
        q = ",".join("?" * len(ids))
        for r in self.conn.execute(
            f"SELECT source_id, target_id FROM edges WHERE relation_type = ? "
            f"AND source_id IN ({q}) ORDER BY source_id, target_id",
            [relation, *ids],
        ):
            out[r[0]].append(r[1])
        return out

    def relates_to_map(self, ids: list[str]) -> dict[str, list[str]]:
        return self.edge_map(ids, "relates_to")

    def resolve_link(self, target: str, follow_supersedes: bool = True) -> str | None:
        """Where a link should point now: None if the target no longer exists; with
        follow_supersedes, a superseded target is replaced by its latest existing successor."""
        node = self.get_node(target)
        if node is None:
            return None
        seen = {target}
        while follow_supersedes and node["status"] == "superseded":
            nxt = self.conn.execute(
                "SELECT target_id FROM edges WHERE source_id = ? AND relation_type = 'superseded_by' "
                "ORDER BY target_id LIMIT 1", (target,)).fetchone()
            if nxt is None or nxt[0] in seen:
                break
            nxt_node = self.get_node(nxt[0])
            if nxt_node is None:
                break
            target, node = nxt[0], nxt_node
            seen.add(target)
        return target

    def parse_errors(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT filepath, error, seen_at FROM parse_errors ORDER BY filepath")]

    def stats(self) -> dict:
        with self.lock:
            c = self.conn
            by_status = {r[0]: r[1] for r in c.execute("SELECT status, count(*) FROM nodes GROUP BY status")}
            return {
                "nodes": c.execute("SELECT count(*) FROM nodes").fetchone()[0],
                "edges": c.execute("SELECT count(*) FROM edges").fetchone()[0],
                "by_status": by_status,
                "vec_backend": self.vec.backend,
                "embed_model": self.embedder.name,
            }

    # ------------------------------------------------------------------ indexing

    def _parse(self, path: Path) -> _Parsed | str | None:
        """Parsed file, an error message if it exists but can't be parsed, or None if gone."""
        path = Path(path)
        try:
            mem, chash = read_file(path)
        except FileNotFoundError:
            return None
        except (ParseError, UnicodeDecodeError, OSError) as exc:
            log.warning("skipping %s: %s", path, exc)
            return str(exc) or type(exc).__name__
        return _Parsed(path=path, rel=self.rel(path), mem=mem, chash=chash)

    def index_files(self, paths: list[Path], rebuild: bool = False) -> dict[str, int]:
        """Index (or re-index) Markdown files. Unchanged files are skipped by content hash,
        moved files only get their filepath updated, and embeddings are only recomputed
        when the embedded text changed. All writes happen in one transaction.

        A file that stops parsing loses its (now stale) index row and is recorded in
        `parse_errors` (see `doctor`). With rebuild=True every table is cleared and refilled
        in that same transaction (embeddings are computed before it starts)."""
        counts = {"indexed": 0, "moved": 0, "unchanged": 0, "skipped": 0, "unparseable": 0}
        parsed = [(Path(x), self._parse(Path(x))) for x in paths]
        with self.lock:
            plans: list[tuple[_Parsed, bool]] = []
            seen: dict[str, str] = {}
            failed: list[tuple[str, str]] = []
            ok_paths: list[str] = []
            for path, item in parsed:
                if item is None:
                    counts["skipped"] += 1
                    continue
                if isinstance(item, str):
                    counts["skipped"] += 1
                    counts["unparseable"] += 1
                    failed.append((self.rel(path), item))
                    continue
                mem = item.mem
                if mem.id in seen and seen[mem.id] != item.rel:
                    log.warning("duplicate id %s in %s and %s; ignoring the latter", mem.id, seen[mem.id], item.rel)
                    counts["skipped"] += 1
                    continue
                ok_paths.append(item.rel)
                existing = None if rebuild else self.get_node(mem.id)
                if existing is not None and existing["filepath"] != item.rel:
                    other = self.abspath(existing["filepath"])
                    if other.exists() and not _same_file(other, item.path):
                        other_parsed = self._parse(other)
                        if other_parsed is not None and other_parsed.mem.id == mem.id:
                            log.warning("duplicate id %s in %s and %s; keeping the indexed one",
                                        mem.id, existing["filepath"], item.rel)
                            counts["skipped"] += 1
                            continue
                seen[mem.id] = item.rel
                embed_hash = _sha(mem.embedding_text())
                needs_embed = (
                    rebuild
                    or existing is None
                    or existing["embed_hash"] != embed_hash
                    or not self.vec.has(mem.id)
                )
                if (
                    existing is not None
                    and existing["content_hash"] == item.chash
                    and not needs_embed
                ):
                    if existing["filepath"] != item.rel:
                        plans.append((item, False))  # pure move
                    else:
                        counts["unchanged"] += 1
                    continue
                plans.append((item, needs_embed))

            to_embed = [it for it, need in plans if need]
            vectors = {}
            if to_embed:
                mat = self.embedder.embed_documents([it.mem.embedding_text() for it in to_embed])
                vectors = {it.mem.id: mat[i] for i, it in enumerate(to_embed)}

            with self.transaction() as c:
                if rebuild:
                    for table in ("nodes", "edges", "nodes_fts", "parse_errors"):
                        c.execute(f"DELETE FROM {table}")
                    self.vec.clear()
                    self._baselines = None
                for rel, error in failed:
                    stale = self.node_by_path(rel)
                    if stale is not None:  # don't keep serving the last good version silently
                        self._delete_node(stale["id"])
                    c.execute("INSERT OR REPLACE INTO parse_errors(filepath, error, seen_at) VALUES (?,?,?)",
                              (rel, error, utc_now()))
                c.executemany("DELETE FROM parse_errors WHERE filepath = ?", [(r,) for r in ok_paths])
                for item, need in plans:
                    existing = self.get_node(item.mem.id)
                    if existing is not None and existing["content_hash"] == item.chash and not need:
                        c.execute("UPDATE nodes SET filepath = ? WHERE id = ?", (item.rel, item.mem.id))
                        counts["moved"] += 1
                        continue
                    self._write_node(item, vectors.get(item.mem.id))
                    counts["indexed"] += 1
        return counts

    def index_file(self, path: Path) -> dict[str, int]:
        return self.index_files([path])

    def _write_node(self, item: _Parsed, vector: np.ndarray | None) -> None:
        c = self.conn
        mem = item.mem
        # A different id may have lived at this path before (frontmatter id was edited).
        prev = self.node_by_path(item.rel)
        if prev is not None and prev["id"] != mem.id:
            self._delete_node(prev["id"])
        embed_hash = _sha(mem.embedding_text())
        old = self.get_node(mem.id)
        if vector is None and old is not None:
            embed_hash = old["embed_hash"]
        c.execute(
            """INSERT INTO nodes(id, title, type, project, status, summary, tags, filepath,
                                 created_at, updated_at, content_hash, embed_hash)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title, type=excluded.type, project=excluded.project,
                 status=excluded.status, summary=excluded.summary, tags=excluded.tags,
                 filepath=excluded.filepath, created_at=excluded.created_at,
                 updated_at=excluded.updated_at, content_hash=excluded.content_hash,
                 embed_hash=excluded.embed_hash""",
            (
                mem.id, mem.title, mem.type, mem.project, mem.status, mem.summary,
                json.dumps(mem.tags, ensure_ascii=False), item.rel, mem.created, mem.updated,
                item.chash, embed_hash,
            ),
        )
        c.execute("DELETE FROM edges WHERE source_id = ?", (mem.id,))
        c.executemany(
            "INSERT OR IGNORE INTO edges(source_id, target_id, relation_type) VALUES (?,?,?)",
            mem.edges(),
        )
        c.execute("DELETE FROM nodes_fts WHERE id = ?", (mem.id,))
        c.execute(
            "INSERT INTO nodes_fts(id, title, summary, tags, body) VALUES (?,?,?,?,?)",
            (mem.id, mem.title, mem.summary, " ".join(mem.tags), mem.fts_body()),
        )
        if vector is not None:
            self.vec.upsert(mem.id, vector)
            self._baselines = None

    def _delete_node(self, node_id: str) -> None:
        # Only the node's own (outgoing) edges are removed: incoming edges are declared in
        # *other* Markdown files, so they stay (dangling) exactly as a rebuild would recreate them.
        self.conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
        self.conn.execute("DELETE FROM edges WHERE source_id = ?", (node_id,))
        self.conn.execute("DELETE FROM nodes_fts WHERE id = ?", (node_id,))
        self.vec.delete(node_id)
        self._baselines = None

    def remove_path(self, path: Path | str) -> str | None:
        """Remove the node stored at `path`, but only if that file is really gone
        (guards against delete events that are actually the first half of a move)."""
        rel = path if isinstance(path, str) else self.rel(Path(path))
        with self.lock:
            if self.abspath(rel).exists():
                return None
            row = self.node_by_path(rel)
            with self.transaction():
                self.conn.execute("DELETE FROM parse_errors WHERE filepath = ?", (rel,))
                if row is not None:
                    self._delete_node(row["id"])
            return row["id"] if row is not None else None

    def vault_files(self) -> list[Path]:
        return sorted(p for p in self.vault_dir.rglob("*.md") if p.is_file() and not _hidden(p, self.vault_dir))

    def rebuild(self) -> dict[str, int]:
        """Clear and repopulate every index table from the vault inside one transaction, in the
        existing database file (works while other server instances have it open)."""
        with self.lock:
            return self.index_files(self.vault_files(), rebuild=True)

    def sync_vault(self) -> dict[str, int]:
        """Reconcile the index with the vault: index new/changed files, drop vanished ones."""
        files = self.vault_files()
        with self.lock:
            counts = self.index_files(files)
            present = {self.rel(p) for p in files}
            removed = 0
            with self.transaction():
                for row in self.conn.execute("SELECT id, filepath FROM nodes").fetchall():
                    if row["filepath"] not in present and not self.abspath(row["filepath"]).exists():
                        self._delete_node(row["id"])
                        removed += 1
                for row in self.conn.execute("SELECT filepath FROM parse_errors").fetchall():
                    if row[0] not in present:
                        self.conn.execute("DELETE FROM parse_errors WHERE filepath = ?", (row[0],))
            counts["removed"] = removed
            return counts

    # ------------------------------------------------------------------ search

    def project_counts(self) -> dict[str, int]:
        """Every project name stored in the index (any status) with its node count."""
        with self.lock:
            return {r[0]: r[1] for r in self.conn.execute(
                "SELECT project, count(*) FROM nodes GROUP BY project ORDER BY project")}

    def project_variants(self, project: str) -> list[str]:
        """Stored project names equal to `project` ignoring case/whitespace, most-used first."""
        key = project_key(project)
        counts = self.project_counts()
        return sorted((p for p in counts if project_key(p) == key), key=lambda p: (-counts[p], p))

    def _filter_sql(self, projects: list[str] | None, include_history: bool,
                    alias: str = "n") -> tuple[str, list]:
        clauses, params = [], []
        if not include_history:
            clauses.append(f"{alias}.status = 'active'")
        if projects is not None:
            clauses.append(f"{alias}.project IN ({','.join('?' * len(projects)) or 'NULL'})")
            params.extend(projects)
        return (" AND ".join(clauses) or "1=1"), params

    def warm_baselines(self) -> None:
        """Compute the anchor baselines now (several query embeddings) instead of inside the
        session's first vector search."""
        if self.min_margin is not None:
            with self.lock:
                self._baseline()

    def _baseline(self) -> dict[str, float]:
        """Mean similarity of every stored vector to the content-free anchors (cached until a
        vector changes)."""
        if self._baselines is None:
            if self._anchor_vecs is None:
                self._anchor_vecs = [self.embedder.embed_query(a) for a in BASELINE_ANCHORS]
            sums: dict[str, float] = {}
            for anchor_vec in self._anchor_vecs:
                for node_id, sim in self.vec.search(anchor_vec):
                    sums[node_id] = sums.get(node_id, 0.0) + sim
            self._baselines = {k: v / len(BASELINE_ANCHORS) for k, v in sums.items()}
        return self._baselines

    def _relevant(self, hits: list[tuple[str, float]]) -> list[tuple[str, float]]:
        """Keep vector hits that clear the model's absolute floor and beat their own baseline."""
        if self.min_similarity is not None:
            hits = [(i, s) for i, s in hits if s >= self.min_similarity]
        if self.min_margin is not None and hits:
            base = self._baseline()
            default = sum(base.values()) / len(base) if base else 0.0
            hits = [(i, s) for i, s in hits if s - base.get(i, default) >= self.min_margin]
        return hits

    def _keyword_gate(self, fts_ids: list[str], terms: list[str], vouched: set[str]) -> list[str]:
        """A keyword-only hit on a long query must contain at least half of its content words:
        "embedding model threshold calibration" must not return every memory that merely says
        "model". Hits that the vector gate or the identifier match vouch for are always kept."""
        if len(terms) < 3 or not fts_ids:
            return fts_ids
        need = -(-len(terms) * _MIN_KEYWORD_COVERAGE // 1)  # ceil
        q = ",".join("?" * len(fts_ids))
        hits = dict.fromkeys(fts_ids, 0)
        for term in terms:
            try:
                for r in self.conn.execute(
                        f"SELECT id FROM nodes_fts WHERE nodes_fts MATCH ? AND id IN ({q})",
                        [_quote(term), *fts_ids]):
                    hits[r[0]] += 1
            except sqlite3.OperationalError:
                continue
        return [i for i in fts_ids if i in vouched or hits[i] >= need]

    def _fts_ids(self, match: str, where: str, params: list) -> list[str]:
        try:
            return [r[0] for r in self.conn.execute(
                f"""SELECT n.id FROM nodes_fts f JOIN nodes n ON n.id = f.id
                    WHERE nodes_fts MATCH ? AND {where}
                    ORDER BY round(bm25(nodes_fts, 10.0, 10.0, 5.0, 3.0, 1.0), 6), n.id LIMIT {CANDIDATES}""",
                [match, *params])]
        except sqlite3.OperationalError as exc:  # never let an odd query break search
            log.warning("FTS query %r failed: %s", match, exc)
            return []

    def search(self, query: str, project: str | None = None, include_history: bool = False,
               limit: int = 8) -> list[dict]:
        """Hybrid search. Output is trimmed for tokens: `status` only when not active,
        `project` only without a project filter, `relates_to`/`supersedes`/`superseded_by`
        only when set. `project` matches case-insensitively (all stored spellings)."""
        limit = max(1, min(int(limit), 50))
        projects = self.project_variants(project) if project else None
        if projects == []:
            return []
        where, params = self._filter_sql(projects, include_history)
        with self.lock:
            match = build_fts_query(query)
            fts_ids = self._fts_ids(match, where, params) if match else []
            idents = identifier_tokens(query)
            exact = set(self._fts_ids(" AND ".join(_quote(t) for t in idents), where, params)) if idents else set()
            # A memory containing any full identifier of the query is a real keyword hit.
            some_ident = set().union(*(self._fts_ids(_quote(t), where, params) for t in idents)) if idents else set()

            allowed = {r[0] for r in self.conn.execute(f"SELECT n.id FROM nodes n WHERE {where}", params)}
            vec_ids: list[str] = []
            if allowed and query.strip():
                qvec = self.embedder.embed_query(query)
                hits = self._relevant([(i, s) for i, s in self.vec.search(qvec) if i in allowed])
                # Deterministic order (ties broken by id) so a rebuild yields identical rankings.
                hits.sort(key=lambda h: (-round(h[1], 6), h[0]))
                vec_ids = [i for i, _ in hits[:CANDIDATES]]
            fts_ids = self._keyword_gate(fts_ids, fts_terms(query), set(vec_ids) | some_ident)

            scores: dict[str, float] = {i: 0.0 for i in exact}
            for ranked in (fts_ids, vec_ids):
                for rank, node_id in enumerate(ranked, start=1):
                    scores[node_id] = scores.get(node_id, 0.0) + 1.0 / (RRF_K + rank)
            # Memories containing every identifier of the query (error code, path, SHA) first.
            top = sorted(scores, key=lambda i: (i not in exact, -scores[i], i))[:limit]
            if not top:
                return []
            q = ",".join("?" * len(top))
            rows = {r["id"]: r for r in self.conn.execute(f"SELECT * FROM nodes WHERE id IN ({q})", top)}
            rel = self.relates_to_map(top)
            sup = self.edge_map(top, "supersedes")
            sup_by = self.edge_map(top, "superseded_by") if include_history else {}
            results = []
            for i in top:
                if i not in rows:
                    continue
                row = rows[i]
                item = {"id": i, "title": row["title"], "type": row["type"]}
                if projects is None:
                    item["project"] = row["project"]
                if row["status"] != "active":
                    item["status"] = row["status"]
                item["summary"] = row["summary"]
                links = []
                for target in rel[i]:  # drop dangling links; point superseded ones at the successor
                    resolved = self.resolve_link(target, follow_supersedes=not include_history)
                    if resolved and resolved != i and resolved not in links:
                        links.append(resolved)
                if links:
                    item["relates_to"] = links
                if sup[i]:
                    item["supersedes"] = sup[i][0]
                if include_history and sup_by[i]:
                    item["superseded_by"] = sup_by[i][0]
                item["updated_at"] = row["updated_at"]
                results.append(item)
            return results

    # ------------------------------------------------------------------ graph

    def traverse(self, memory_id: str, depth: int = 1, include_history: bool = False) -> list[dict]:
        depth = max(1, min(int(depth), 2))
        with self.lock:
            if self.get_node(memory_id) is None:
                raise KeyError(memory_id)
            visited = {memory_id}
            frontier = [memory_id]
            out: list[dict] = []
            for level in range(1, depth + 1):
                nxt: list[str] = []
                for nid in frontier:
                    links = [
                        (r[0], r[1], "out")
                        for r in self.conn.execute(
                            "SELECT target_id, relation_type FROM edges WHERE source_id = ? "
                            "ORDER BY relation_type, target_id", (nid,))
                    ] + [
                        (r[0], r[1], "in")
                        for r in self.conn.execute(
                            "SELECT source_id, relation_type FROM edges WHERE target_id = ? "
                            "ORDER BY relation_type, source_id", (nid,))
                    ]
                    for other, relation, direction in links:
                        if other in visited:
                            continue
                        node = self.get_node(other)
                        if node is None:
                            continue  # dangling link to an unknown/deleted memory
                        if not include_history and node["status"] != "active":
                            continue
                        visited.add(other)
                        nxt.append(other)
                        item = {
                            "id": other,
                            "title": node["title"],
                            "relation_type": relation,
                            "direction": direction,
                            "status": node["status"],
                            "summary": node["summary"],
                        }
                        if level > 1:
                            item["via"] = nid
                        out.append(item)
                frontier = nxt
            return out


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _hidden(path: Path, root: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(root).parts)
