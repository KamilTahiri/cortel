# Second Brain — local-first MCP memory for coding agents

A deterministic, token-efficient memory system for AI coding agents (Claude, Codex, Gemini),
exposed as an MCP server over stdio. Zero LLM calls, zero API keys.

- **Source of truth:** atomic Markdown files with YAML frontmatter in `vault/<project>/<id>_<slug>.md`.
- **Derived index:** `memory.db` (SQLite): `nodes`, `edges`, `nodes_fts` (FTS5/BM25), `nodes_vec`
  (sqlite-vec cosine, numpy fallback). Delete it any time and run `rebuild`.
- **Links by ID** (`dec_8f9a2b`), never by path — moving/renaming files never breaks the graph.
- **Explicit lifecycle:** `active | superseded | archived`; searches return only `active` by default.
- **Progressive retrieval:** `search_index` → `traverse_graph` → `read_memory`.

## Setup (Windows)

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m second_brain rebuild     # first run downloads the embedding model (~70 MB) to .models\
```

## CLI

| Command | What it does |
|---|---|
| `python -m second_brain serve` | MCP server over stdio (default command); starts the file watcher and an initial sync |
| `python -m second_brain rebuild` | delete `memory.db` and rebuild everything from the vault |
| `python -m second_brain sync` | incremental reconcile (hash-based; only changed files are re-parsed/re-embedded) |
| `python -m second_brain stats` | MCP tool usage from `usage.jsonl`: calls, errors, average latency and estimated tokens per tool (`--json` for raw output, `--index` to add node/edge counts) |
| `python -m second_brain search "query"` | run `search_index` from the terminal |

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `SECOND_BRAIN_HOME` | project root |
| `SECOND_BRAIN_VAULT` | `$HOME/vault` |
| `SECOND_BRAIN_DB` | `$HOME/memory.db` |
| `SECOND_BRAIN_MODEL` | `BAAI/bge-small-en-v1.5` |
| `SECOND_BRAIN_MODELS` | `$HOME/.models` (model cache; kept out of `%TEMP%` so Windows cleanup doesn't delete it) |
| `SECOND_BRAIN_EMBEDDER` | `fastembed` (or `hash`: lexical-only offline fallback, no model download) |
| `SECOND_BRAIN_VECTOR_BACKEND` | auto (`numpy` forces the fallback instead of sqlite-vec) |

Changing the model or backend is detected on startup and all vectors are recomputed.

## MCP tools

| Tool | Returns |
|---|---|
| `search_index(query, project?, include_history=false, limit=8)` | `[{id,title,type,project,status,summary,relates_to,supersedes,updated_at}]` (+ `superseded_by` when `include_history=true`; unset links are `null`) — hybrid BM25 + cosine fused with RRF (k=60). `project` is case-insensitive; an unknown project returns `{"results":[],"hint":"No project named 'x' found. Did you mean 'X'? Available projects: ..."}` instead of a bare `[]` |
| `traverse_graph(memory_id, depth=1, include_history=false)` | `[{id,title,relation_type,direction,status,summary,via?}]` — incoming + outgoing, depth ≤ 2 |
| `read_memory(ids)` | full frontmatter + body; superseded memories carry a `warning` naming `superseded_by` |
| `write_memory(title, type, project, summary, body, tags?, relates_to?, source_ref?)` | `{id, filepath, status:"created", project?, warnings?}` — `project` reuses an existing spelling case-insensitively (echoed back when it differs from the input) |
| `supersede_memory(old_id, title, summary, body, tags?, relates_to?, source_ref?)` | `{old_id, new_id, filepath, status:"superseded"}` — for changed decisions; the old version stays in history |
| `update_memory(memory_id, title?, summary?, body?, old_text?, new_text?, tags?, relates_to?, source_ref?)` | `{id, filepath, status:"updated"\|"unchanged", changed?, warnings?}` — in-place fix (typo, metadata, code pointer): same id/file/history, `updated` bumped. `old_text`→`new_text` patches the body (must match exactly once); lists replace (`[]` clears). Warns when >50% of the body is rewritten |

`source_ref` is an optional list of code pointers (file paths, `file:line`, commit SHAs) stored in the
frontmatter and indexed for keyword search, so `search_index("src/foo.py")` finds the memories that cite a file.

**What to save:** lasting *why* decisions, rejected alternatives, non-obvious root causes, and cross-session
environment/tooling gotchas the repo doesn't already explain. Not routine implementation summaries that
code, comments, README/AGENTS.md or git history already record. The same rule is in the server instructions.

Every tool call appends one line to `usage.jsonl` next to `memory.db`: `timestamp` (UTC), `tool`, `duration_ms`, `input_chars`, `output_chars`, `est_tokens` (`(input+output)//4`), plus `error` when the call failed.

All payloads are compact JSON strings.

## Sync behaviour

- **Move/rename:** the file's `id` is found at a new path → only `filepath` is updated (no re-embed).
  Delete events wait a 1 s grace period, so tools that report a move as delete+create are handled the same way.
- **Modify:** skipped if the SHA-256 is unchanged; re-embedded only if title/summary/tags changed.
- **Delete:** the node, its own outgoing edges, FTS row and vector are removed. Incoming links declared
  in *other* files stay in `edges` as dangling links (ignored by traversal), exactly as a rebuild would recreate them.
- Files edited while the server was off are picked up by the startup sync.
- Duplicate IDs: the already-indexed file wins and a warning is logged.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

Tests use the real fastembed model when available, else the hash embedder
(force with `$env:SECOND_BRAIN_TEST_EMBEDDER="hash"`); the semantic-recall test is skipped in that case.
