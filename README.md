# Second Brain — local-first MCP memory for coding agents

A deterministic, token-efficient memory system for AI coding agents (Claude, Codex, Gemini),
exposed as an MCP server over stdio. Zero LLM calls, zero API keys. English, Dutch and mixed-language
memories and queries work out of the box.

- **Source of truth:** atomic Markdown files with YAML frontmatter in `vault/<project>/<id>_<slug>.md`.
- **Derived index:** `memory.db` (SQLite): `nodes`, `edges`, `nodes_fts` (FTS5/BM25), `nodes_vec`
  (sqlite-vec cosine, numpy fallback), `parse_errors`. `rebuild` refills it from the vault at any time.
- **Links by ID** (`dec_8f9a2b`), never by path — moving/renaming files never breaks the graph.
- **Explicit lifecycle:** `active | superseded | archived`; searches return only `active` by default.
- **Progressive retrieval:** `search_index` → `traverse_graph` → `read_memory`.
- **Reference library (separate layer):** PDFs, web pages, Markdown and text files ingested into `library/`
  and searched only with `search_library`; they never appear in `search_index`.

## Setup (Windows)

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m second_brain rebuild     # first run downloads the embedding model (~250 MB) to .models\
```

## CLI

| Command | What it does |
|---|---|
| `python -m second_brain serve` | MCP server over stdio (default command); starts the file watcher and an initial sync |
| `python -m second_brain rebuild` | clear and refill every index table from the vault in one transaction, inside the existing `memory.db` (works while MCP servers have it open; only an unreadable file is recreated) |
| `python -m second_brain sync` | incremental reconcile (hash-based; only changed files are re-parsed/re-embedded) |
| `python -m second_brain stats` | MCP tool usage from `usage.jsonl`: calls, errors, average latency and estimated tokens per tool, plus empty and repeated searches and not-found `read_memory` ids (`--json` for raw output, `--index` to add node/edge counts) |
| `python -m second_brain search "query"` | run `search_index` from the terminal |
| `python -m second_brain doctor [--repo PATH] [--project NAME] [--fix] [--json]` | read-only health check, exit code 1 on issues (see below) |
| `python -m second_brain ui [--port 8765] [--no-browser]` | local read-only web dashboard with Graph view and growth replay (see below) |
| `python -m second_brain app [--debug]` | the same dashboard as a native Windows desktop app (Edge WebView2; needs the `[desktop]` extra, see below) |
| `python -m second_brain install-shortcut [--desktop] [--start-menu]` | Windows shortcut(s) that open `app` without a console window (default: both) |
| `python -m second_brain ingest <file\|folder\|url> ... --project NAME [--title T]` | add reference documents to the library (see below) |
| `python -m second_brain ingest-list [--project NAME] [--json]` | list library documents |
| `python -m second_brain ingest-remove <doc_id> ...` | remove library documents (folder + index rows) |
| `python -m second_brain search "query" --library` | run `search_library` from the terminal |
| `python -m second_brain hook-stop` | opt-in Claude Code `Stop` hook (see below) |

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `SECOND_BRAIN_HOME` | project root |
| `SECOND_BRAIN_VAULT` | `$HOME/vault` |
| `SECOND_BRAIN_DB` | `$HOME/memory.db` |
| `SECOND_BRAIN_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |
| `SECOND_BRAIN_MODELS` | `$HOME/.models` (model cache; kept out of `%TEMP%` so Windows cleanup doesn't delete it) |
| `SECOND_BRAIN_LIBRARY` | `$HOME/library` (ingested reference documents) |
| `SECOND_BRAIN_EMBEDDER` | `fastembed` (or `hash`: lexical-only offline fallback, no model download) |
| `SECOND_BRAIN_VECTOR_BACKEND` | auto (`numpy` forces the fallback instead of sqlite-vec) |
| `SECOND_BRAIN_MIN_SIMILARITY` | per model (`0.34` for MiniLM, `0.60` for bge-small): cosine floor for vector-only search hits |

Changing the model or backend is detected on startup (or by `rebuild`) and all vectors are recomputed.
Restart every running second-brain MCP server after switching models: an old server still embedding with the
previous model would keep fighting over the vector table.

### Embedding model (multilingual)

The default model handles English, Dutch and mixed queries, including cross-lingual matches (a Dutch question
finds an English memory). Benchmark on 24 held-out EN/NL/cross-lingual/mixed queries over 15 memories, plus 27
nonsense/off-topic queries in both languages that must return nothing (CPU, ONNX via fastembed):

| Model | top-1 | top-3 | NL / cross / mixed top-1 | best relevance gate | query ms |
|---|---|---|---|---|---|
| **paraphrase-multilingual-MiniLM-L12-v2** (default) | **20/24** | **23/24** | 5/6 · 5/6 · 4/5 | **48/51** | ~85 |
| multilingual-e5-small (`query:`/`passage:` prefixes) | 16/24 | 22/24 | 5/6 · 2/6 · 5/5 | 47/51 | ~100 |
| potion-multilingual-128M (static) | 19/24 | 21/24 | 5/6 · 4/6 · 5/5 | 45/51 | <1 |
| bge-small-en-v1.5 (previous default) | 15/24 | 19/24 | 2/6 · 2/6 · 4/5 | 41/51 | ~6 |

e5-small squeezes every similarity into 0.80–0.84, so no threshold separates good from nonsense reliably;
MiniLM spreads them (good ≥ 0.27, nonsense ≤ 0.40) and wins on accuracy. ~85 ms per query is irrelevant next
to an agent's round trip; the model loads lazily, so server startup stays fast.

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

| `search_library(query, project?, limit=5)` | `[{source, title, doc, project?, snippet}]` — reference library only (see below); `source` is a locator such as `manual.pdf#page=12`, `guide.md#rolling-back` or `https://site/page#section`, `snippet` ~60 words around the query words |

MCP responses never include absolute file paths (the Brain API and CLI still do).

### Search ranking

- **Hybrid:** FTS5/BM25 (English and Dutch stopwords dropped while content words remain) and cosine similarity,
  fused with RRF (k=60).
- **Keyword coverage:** for queries with 3+ content words, a keyword-only hit must match at least half of them
  (unless the vector side also found it or it contains a full identifier), so one generic word such as "model"
  no longer drags in unrelated memories.
- **Identifiers first:** memories that contain *every* identifier-like token of the query (anything with `_`, a digit,
  `.` or `/`: error codes, file paths, versions, SHAs) are ranked above all others, so `importer crash ERR_ASSET_0x7F`
  puts the memory containing that code at #1 even when semantic neighbours score higher.
- **Relevance gate:** a vector-only hit (no keyword match) must reach the model's absolute cosine floor *and* beat
  its own baseline (mean similarity to content-free anchor queries) by a margin. Calibrated per model on EN/NL/mixed
  paraphrases and nonsense (`0.34` / `0.10` for MiniLM, see `embeddings.RELEVANCE`) and re-checked on a held-out
  set by `tests/test_relevance.py`. Known miss: a few very loose paraphrases ("what happens when a file transfer
  fails" for an upload-retry memory) score below the floor; keywords still find them.
- **Links:** `relates_to` drops ids that no longer exist and points links to superseded memories at their active
  successor (raw links with `include_history=true`). The Markdown itself is never rewritten for this.

`source_ref` is an optional list of code pointers (file paths, `file:line`, commit SHAs) stored in the
frontmatter and indexed for keyword search, so `search_index("src/foo.py")` finds the memories that cite a file.

**What to save:** lasting *why* decisions, rejected alternatives, non-obvious root causes, and cross-session
environment/tooling gotchas the repo doesn't already explain. Not routine implementation summaries that
code, comments, README/AGENTS.md or git history already record. The same rule is in the server instructions.

**Lots of information at once:** one memory per distinct decision or root cause, linked with `relates_to`;
never bundle unrelated topics, and never split one indivisible topic into "Part 1 / Part 2". A single decision
that is still over ~400 words after dropping code snippets and facts already in git stays one memory (the limit
only warns). Large raw reference material (docs, tables, specs) goes into the library with `ingest`; the vault
keeps the short takeaway with the library locator in `source_ref`.

Every tool call appends one line to `usage.jsonl` next to `memory.db`: `timestamp` (UTC), `tool`, `duration_ms`, `input_chars`, `output_chars`, `est_tokens` (`(input+output)//4`), plus `error` when the call failed. Searches (`search_index`, `search_library`) also log `query_hash` (8 hex chars of BLAKE2b over the lower-cased query; the text itself is never logged) and `result_count`; `read_memory` logs `not_found_count`. `stats` counts a search as repeated when the same hash recurs within 10 minutes. Lines written before 0.4.1 lack these fields and are left out of those numbers only.

All payloads are compact JSON strings.

## Reference library

Memories are short, curated *why* notes. Manuals, specs, papers and web pages are a different kind of
knowledge, so they live in a strictly separate layer:

- **Source of truth:** `library/<project>/<doc_id>/` holds the original file (or the fetched page) and a
  `meta.json`. The index tables `docs`, `docs_chunks`, `docs_fts` and `docs_vec` in `memory.db` are derived
  from it. `search_index` never reads them and `search_library` never reads the memory tables.
- **Formats:** PDF (`pypdf`: pure Python, ~4 MB, no dependencies; chosen over `pymupdf`, whose 2.x release pulls
  in ~110 MB including layout/LLM add-ons), HTML (standard library parser; `nav`, `footer`, `aside`, forms,
  scripts and styles are skipped), Markdown and plain text. `http(s)` URLs are fetched once with
  urllib (100 MB cap); scanned PDFs without a text layer are rejected (no OCR).
- **Chunks:** ~300 words with 50 words of overlap. Each chunk keeps where its pages or sections change, so a
  result points at the page or heading of the *matching words* (`#page=12`, a heading id/slug, `#L40` for text).
- **Embeddings:** the same local model as memories. It reads at most 128 tokens (~85 words), so each chunk is
  embedded as ~80-word windows and scores by its best window. Same relevance floor and keyword-coverage rule
  as `search_index`; nonsense returns `[]`.
- **Lifecycle:** re-ingesting the same file/URL for the same project replaces it (same `doc_id`);
  `rebuild` re-extracts every stored document; a model switch re-embeds library chunks in the background on
  server start (or via `rebuild` / `doctor --fix`). The file watcher and startup sync only look at `vault/`.
- **Use it for** explicit reference questions. Durable takeaways belong in the vault: `write_memory` with the
  chunk's locator in `source_ref`.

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
It also checks the library: unreadable document folders, documents not indexed or changed since indexing, index
rows whose folder is gone, chunks without vectors and FTS/vector row counts. After a model switch, memories and
chunks without vectors are reported as `unembedded` (fixable).
`--fix` applies only strictly safe repairs: lower-casing `status`/`type` in place (every other byte kept) and an
incremental sync of the memory index and/or the library. Everything else is left for a human.
Advisory warnings never change the exit code: `long_summary` (an active memory's summary over 35 words; aim for one
sentence under 30, since every search returns it) and `long_body` (over 400 words). `write_memory`,
`supersede_memory` and `update_memory` return the same warnings in their result but still save.

The MCP server loads the embedding model in its startup background thread (before the initial sync), so the
session's first search no longer pays the multi-second model load and the `initialize` handshake never waits for it.

## Web UI

`python -m second_brain ui` serves a read-only dashboard on `http://127.0.0.1:8765/` (a free port if that one is
taken) and opens it in the browser. Standard library only, decoupled from the MCP server: it reads the Markdown
vault and `usage.jsonl` directly, loads no model and never writes. Filter by status, type and project, search,
read each body rendered as Markdown (headings, lists, bold/italic, inline code, fenced code blocks, quotes; built
from DOM nodes, so HTML inside a memory shows as text and never runs), `source_ref` and clickable `relates_to` /
supersedes / superseded-by / linked-from links, and see per-tool usage stats with proportion bars. Two themes cover
every tab, the graph included: "Soft Cortex" (light, blush pink) and "Obsidian Rose" (dark), switched with `T` or the
top-bar button; the logo master is `assets/brain-mark.png` (2048 px, transparent), and `python scripts/build_logo.py [source]` cleans a new source image into it, re-embeds the header and favicon renditions and writes the Windows icon `assets/brain-mark.ico` (16-256 px, small sizes with thickened lines; needs Pillow); `/` focuses search. It answers GET only, rejects
requests for any other host name (DNS-rebinding guard) and sends a strict Content-Security-Policy.

### Desktop app (Windows)

```powershell
.venv\Scripts\python -m pip install -e ".[desktop]"     # pywebview; optional, the MCP server never needs it
.venv\Scripts\python -m second_brain install-shortcut   # Start Menu + Desktop "Second Brain" shortcuts
```

Start *Second Brain* from the Start Menu, the Desktop or a pinned taskbar icon: the shortcut runs the venv's
`pythonw.exe -m second_brain app`, so no console window opens. (`python -m second_brain app` from a terminal works
too.) The app runs the read-only UI server in-process on `127.0.0.1` with a free port and shows it in an Edge
WebView2 window (1360×860, minimum 960×640); closing the window stops the server and the process. Details:

- It has its own AppUserModelID (`SecondBrain.Desktop.App`, also stored in the shortcuts) and the brain icon, so
  the taskbar shows and pins *Second Brain*, not Python. A second launch brings the open window to the front.
- The native title bar follows the page theme (dark for Obsidian Rose, light for Soft Cortex), also when you toggle it.
- The WebView2 profile lives in `%LOCALAPPDATA%\SecondBrain\WebView2`, outside the repo. The page keeps its theme
  in `localStorage`, which belongs to one origin, and the port changes every launch. So the app also keeps your
  explicit theme choice in `%LOCALAPPDATA%\SecondBrain\desktop.json` and passes it to the page as `?theme=`.
- Without pywebview, `app` prints the install command (a message box under `pythonw.exe`) instead of a traceback.

### Graph: the knowledge universe

The **Graph** tab (`#/graph`) draws the whole vault as a force-directed "constellation" on an HTML5 canvas (no
libraries): memories are stars sized by their number of links, softly clustered by project, with drag, pan, wheel
zoom and **Reset view** (`R`). It shows what a plain folder of notes can't:

- **Color by** project (default) or type; the legend solos a project or type on click and hides it on Ctrl+click.
- **Lifecycles:** active memories glow; superseded ones are dimmed with a dashed rim and a **dashed arrow to the
  memory that replaced them**; archived ones are hidden until **Show archived** (superseded ones toggle too).
- **Click to focus:** the rest of the universe dims to the memory's direct neighbourhood (`relates_to`,
  supersedes, superseded-by) and a side panel shows its summary, status, code pointers and evolution, with
  **Open in Memories** (double-click a star does the same). Memories link back with **Show in graph**.
  **Find** (`/`) highlights matches; Enter focuses the best one.
- **Growth Replay:** **Play** (`Space`) replays the vault from its first `created` date to today at 1x/2x/4x:
  stars pop in next to their neighbours, links connect, and decisions dim the moment their replacement appears.
  The timeline scrubber shows the vault as it was on any date.

Nodes are flat discs (a soft glow only on hover, focus and the busiest hubs); superseded memories are open rings
with a curved dashed arrow to their replacement, explained by the legend's symbol key. Labels are truncated, avoid
each other by bounding box and fade in as you zoom; hovering shows the full title. A press that moves under 4 px is a
click; dragging pulls linked neighbours along and the layout settles about a second after release.
`/api/graph` serves the nodes and
edges: undirected `relates_to` links are deduplicated, evolution edges point old -> new whichever side recorded
them, and links to missing ids are counted (`dangling`) rather than drawn. It stays smooth with hundreds of
memories (checked at 600+).

The vault also opens as an Obsidian vault as-is (frontmatter shows as properties, unknown keys survive rewrites).
Links stay id-based rather than `[[wikilinks]]`, so Obsidian's graph won't draw them; use the UI's Graph tab instead.

## Capture hook (opt-in)

Agents tend to forget to save at the end of long sessions. `hook-stop` is a Claude Code `Stop` hook that, **at most
once per session**, asks Claude to save a lasting *why* (or to end silently if nothing qualifies). It stays silent
unless the session made 25+ tool calls including file edits and saved nothing to second-brain yet, never fires
inside its own continuation, loads no model and scans the transcript in tens of milliseconds. Enable it in
`~/.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command", "timeout": 10,
      "command": "\"C:/path/to/Second Brain/.venv/Scripts/python.exe\" -m second_brain hook-stop" }] }]
  }
}
```

`PreCompact` was considered and rejected: it cannot reach the model before compaction, so it cannot trigger a save.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

Tests use the real fastembed model when available, else the hash embedder
(force with `$env:SECOND_BRAIN_TEST_EMBEDDER="hash"`); the semantic-recall and relevance-calibration tests are
skipped in that case.
