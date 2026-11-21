# Second Brain — local-first MCP memory for coding agents

A deterministic, token-efficient memory system for AI coding agents (Claude, Codex, Gemini),
exposed as an MCP server over stdio. Zero LLM calls, zero API keys.

- **Source of truth:** atomic Markdown files with YAML frontmatter in `vault/<project>/<id>_<slug>.md`.
- **Derived index:** `memory.db` (SQLite): `nodes`, `edges`, `nodes_fts` (FTS5/BM25), `nodes_vec`
  (sqlite-vec cosine, numpy fallback), `parse_errors`. `rebuild` refills it from the vault at any time.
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
| `python -m second_brain rebuild` | clear and refill every index table from the vault in one transaction, inside the existing `memory.db` (works while MCP servers have it open; only an unreadable file is recreated) |
| `python -m second_brain sync` | incremental reconcile (hash-based; only changed files are re-parsed/re-embedded) |
| `python -m second_brain stats` | MCP tool usage from `usage.jsonl`: calls, errors, average latency and estimated tokens per tool (`--json` for raw output, `--index` to add node/edge counts) |
| `python -m second_brain search "query"` | run `search_index` from the terminal |
| `python -m second_brain doctor [--repo PATH] [--project NAME] [--fix] [--json]` | read-only health check, exit code 1 on issues (see below) |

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
| `SECOND_BRAIN_MIN_SIMILARITY` | per model (`0.60` for bge-small): cosine floor for vector-only search hits |

Changing the model or backend is detected on startup and all vectors are recomputed.

## MCP tools

| Tool | Returns |
|---|---|
| `search_index(query, project?, include_history=false, limit=8)` | `[{id,title,type,project?,status?,summary,relates_to?,supersedes?,superseded_by?,updated_at}]` — empty/implied fields are omitted: `status` when active, `project` when filtered, links when unset. `[]` means nothing relevant. `project` is case-insensitive; an unknown project returns `{"results":[],"hint":"No project named 'x' found. Did you mean 'X'? Available projects: ..."}` |
| `traverse_graph(memory_id, depth=1, include_history=false)` | `[{id,title,relation_type,direction,status,summary,via?}]` — incoming + outgoing, depth ≤ 2 |
| `read_memory(ids)` | full frontmatter (unknown keys included) + body; superseded/archived memories carry a `warning` |
| `write_memory(title, type, project, summary, body, tags?, relates_to?, source_ref?)` | `{id, status:"created", project?, warnings?}` — `project` reuses an existing spelling case-insensitively (echoed back when it differs from the input) |
| `supersede_memory(old_id, title, summary, body, tags?, relates_to?, source_ref?)` | `{old_id, new_id, status:"superseded"}` — for changed decisions; the old version stays in history |
| `update_memory(memory_id, title?, summary?, body?, old_text?, new_text?, add_tags?, remove_tags?, add_relates_to?, remove_relates_to?, add_source_ref?, remove_source_ref?)` | `{id, status:"updated"\|"unchanged", changed?, previous?, warnings?}` — in-place fix (typo, metadata, link, code pointer): same id/file/history, `updated` bumped. Lists change only item by item (tags match case-insensitively), so adding a tag can't wipe the others; `previous` holds the old value of every changed field except the body. `old_text`→`new_text` patches the body (must match exactly once). Warns when >50% of the body is rewritten or a removal matched nothing |
| `archive_memory(memory_id, reason)` | `{id, status:"archived"}` — retire an active memory with no replacement (feature deleted); the reason is appended to the body, the memory leaves default searches |

MCP responses never include absolute file paths (the Brain API and CLI still do).

### Search ranking

- **Hybrid:** FTS5/BM25 (stopwords dropped while content words remain) and cosine similarity, fused with RRF (k=60).
- **Identifiers first:** memories that contain *every* identifier-like token of the query (anything with `_`, a digit,
  `.` or `/`: error codes, file paths, versions, SHAs) are ranked above all others, so `importer crash ERR_ASSET_0x7F`
  puts the memory containing that code at #1 even when semantic neighbours score higher.
- **Relevance gate:** a vector-only hit (no keyword match) must reach the model's absolute cosine floor *and* beat
  its own baseline (mean similarity to content-free anchor queries) by a margin. bge-small scores ~0.5–0.6 against
  any text, so neither check alone separates nonsense from paraphrases; calibrated on the real model
  (`0.60` / `0.075`, see `embeddings.RELEVANCE`) and re-checked by `tests/test_relevance.py`.
- **Links:** `relates_to` drops ids that no longer exist and points links to superseded memories at their active
  successor (raw links with `include_history=true`). The Markdown itself is never rewritten for this.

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
- **Unparseable file:** its stale index row is removed (search no longer serves the last good version) and the error
  is recorded in `parse_errors`; fixing the file re-indexes it. `status`/`type` are case-normalised and YAML 1.2
  booleans are used, so `status: Active`, `title: No` or `tags: [on, off]` parse as written.
- **Unknown frontmatter keys** (`aliases`, Obsidian fields, ...) are preserved on every rewrite.

## Doctor

`python -m second_brain doctor` opens `memory.db` read-only, never loads the embedding model and exits 1 when it finds:
unparseable files, non-canonical `status`/`type` case, duplicate ids, dangling links, links to superseded memories
(with the successor), broken supersede chains, index drift (unindexed, changed or vanished files) and FTS/vector row
count mismatches. `--repo PATH` also checks the `source_ref` paths (`file`, `file:line`, `file#L3-L9`) and commit SHAs of
the active memories of the project named like the repo folder (or `--project`).
`--fix` applies only strictly safe repairs: lower-casing `status`/`type` in place (every other byte kept) and an
incremental index sync. Everything else is left for a human.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

Tests use the real fastembed model when available, else the hash embedder
(force with `$env:SECOND_BRAIN_TEST_EMBEDDER="hash"`); the semantic-recall and relevance-calibration tests are
skipped in that case.
