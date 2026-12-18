# Cortel architecture

How Cortel stores, indexes, ranks and guards memories. For tool signatures, CLI options and configuration, see
[reference.md](reference.md). Back to the [README](../README.md).

- [Storage model](#storage-model)
- [Search ranking](#search-ranking)
- [Embedding model (multilingual)](#embedding-model-multilingual)
- [Guardrails: secrets and memory poisoning](#guardrails-secrets-and-memory-poisoning)
- [Sync behaviour](#sync-behaviour)
- [Reference library](#reference-library)

## Storage model

- **Source of truth:** atomic Markdown files with YAML frontmatter in `vault/<project>/<id>_<slug>.md`. The vault
  opens in Obsidian as-is.
- **Derived index:** `memory.db` (SQLite): `nodes`, `edges`, `nodes_fts` (FTS5/BM25), `nodes_vec`
  (sqlite-vec cosine, numpy fallback), `parse_errors`. `cortel rebuild` clears and refills every index table from
  the vault in one transaction, inside the existing `memory.db` (it works while MCP servers have it open; only an
  unreadable file is recreated). `cortel sync` is the incremental, hash-based version.
- **Links by ID** (`dec_8f9a2b`), never by path: moving or renaming files never breaks the graph.
- **Explicit lifecycle:** `active | superseded | archived`; searches return only `active` by default.
  `supersede_memory` links the new version to the old (`supersedes`), `archive_memory` retires dead ends with a
  reason, and `include_history=true` shows the rest.
- **Progressive retrieval:** `search_index` (one-line summaries) → `traverse_graph` (follow links) →
  `read_memory` (only the bodies you need).
- **Reference library (separate layer):** PDFs, web pages, Markdown and text files ingested into `library/` and
  searched only with `search_library`; they never appear in `search_index`. See [below](#reference-library).

The MCP server loads the embedding model in its startup background thread (before the initial sync), so the
session's first search doesn't pay the multi-second model load and the `initialize` handshake never waits for it.

## Search ranking

- **Hybrid:** FTS5/BM25 (English and Dutch stopwords dropped while content words remain) and cosine similarity,
  fused with RRF (k=60).
- **Keyword coverage:** for queries with 3+ content words, a keyword-only hit must match at least half of them
  (unless the vector side also found it or it contains a full identifier), so one generic word such as "model"
  doesn't drag in unrelated memories.
- **Identifiers first:** memories that contain *every* identifier-like token of the query (anything with `_`, a
  digit, `.` or `/`: error codes, file paths, versions, SHAs) are ranked above all others, so
  `importer crash ERR_ASSET_0x7F` puts the memory containing that code at #1 even when semantic neighbours score
  higher.
- **Relevance gate:** a vector-only hit (no keyword match) must reach the model's absolute cosine floor *and* beat
  its own baseline (mean similarity to content-free anchor queries) by a margin. Calibrated per model on EN/NL/mixed
  paraphrases and nonsense (`0.34` / `0.10` for MiniLM, see `embeddings.RELEVANCE`) and re-checked on a held-out
  set by `tests/test_relevance.py`. Nonsense queries return `[]` instead of noise. Known miss: a few very loose
  paraphrases ("what happens when a file transfer fails" for an upload-retry memory) score below the floor;
  keywords still find them.
- **Links:** `relates_to` drops ids that no longer exist and points links to superseded memories at their active
  successor (raw links with `include_history=true`). The Markdown itself is never rewritten for this.
- **Code pointers:** `source_ref` entries are indexed for keyword search, so `search_index("src/foo.py")` finds the
  memories that cite a file.

## Embedding model (multilingual)

Embeddings run locally (ONNX via fastembed); Cortel never calls an LLM or a remote API. The default model handles
English, Dutch and mixed queries, including cross-lingual matches (a Dutch question finds an English memory).
Benchmark on 24 held-out EN/NL/cross-lingual/mixed queries over 15 memories, plus 27 nonsense/off-topic queries in
both languages that must return nothing (CPU, ONNX via fastembed):

| Model | top-1 | top-3 | NL / cross / mixed top-1 | best relevance gate | query ms |
|---|---|---|---|---|---|
| **paraphrase-multilingual-MiniLM-L12-v2** (default) | **20/24** | **23/24** | 5/6 · 5/6 · 4/5 | **48/51** | ~85 |
| multilingual-e5-small (`query:`/`passage:` prefixes) | 16/24 | 22/24 | 5/6 · 2/6 · 5/5 | 47/51 | ~100 |
| potion-multilingual-128M (static) | 19/24 | 21/24 | 5/6 · 4/6 · 5/5 | 45/51 | <1 |
| bge-small-en-v1.5 (previous default) | 15/24 | 19/24 | 2/6 · 2/6 · 4/5 | 41/51 | ~6 |

e5-small squeezes every similarity into 0.80–0.84, so no threshold separates good from nonsense reliably;
MiniLM spreads them (good ≥ 0.27, nonsense ≤ 0.40) and wins on accuracy. ~85 ms per query is irrelevant next
to an agent's round trip; the model loads lazily, so server startup stays fast.

`CORTEL_EMBEDDER=hash` swaps in a lexical-only offline fallback with no model download. Changing the model or
backend is detected on startup (or by `rebuild`) and all vectors are recomputed (see
[configuration](reference.md#configuration-environment-variables)).

## Guardrails: secrets and memory poisoning

Memories are read back into agents' context, so every write (`write_memory`, `supersede_memory`,
`update_memory`, `archive_memory`) is checked deterministically, with regexes only:

- **Refused, nothing saved:** credentials with an unambiguous shape (PEM private keys with a key body; AWS,
  GitHub, Anthropic, OpenAI, Slack, Stripe live and Google API keys) and invisible Unicode that hides text from a
  human reader (bidi overrides, tag characters, zero-width characters inside words). The error shows only a
  fingerprint (first 4 characters and the length), never the value. There is no override parameter: an agent
  could set it too. If you really need such text, edit the Markdown by hand (`doctor` will still report it).
- **Saved with a warning:** `password=`/`api_key:`-style assignments with a random-looking value, JWTs, and
  prompt-injection phrasing ("ignore previous instructions", "you are now", role markers such as `System:`).
  Text in code spans and quotations is skipped, so notes *about* prompt injection save cleanly. `read_memory`
  adds a `content_warning` to such memories, and `hook-start` leaves them out of the session brief.
- Placeholders (`EXAMPLE`, `xxxx`, `<your-key>`, `${VAR}`) never match. An update is only refused for content
  it adds: a secret already in the file is reported but doesn't block fixing a tag.
- `cortel doctor` fails on stored secrets and hidden Unicode in *any* memory (superseded and archived ones too)
  and lists the softer findings as warnings. `cortel ingest` warns when a web page or PDF contains injection
  phrasing, since `search_library` hands its text to agents.

## Sync behaviour

The MCP server (`cortel serve`) starts a file watcher and an initial sync, so edits made by hand or in Obsidian
show up in search without a restart.

- **Move/rename:** the file's `id` is found at a new path → only `filepath` is updated (no re-embed).
  Delete events wait a 1 s grace period, so tools that report a move as delete+create are handled the same way.
- **Modify:** skipped if the SHA-256 is unchanged; re-embedded only if title/summary/tags changed.
- **Delete:** the node, its own outgoing edges, FTS row and vector are removed. Incoming links declared
  in *other* files stay in `edges` as dangling links (ignored by traversal), exactly as a rebuild would recreate
  them.
- Files edited while the server was off are picked up by the startup sync.
- Duplicate IDs: the already-indexed file wins and a warning is logged.
- **Unparseable file:** its stale index row is removed (search no longer serves the last good version) and the
  error is recorded in `parse_errors`; fixing the file re-indexes it. `status`/`type` are case-normalised and
  YAML 1.2 booleans are used, so `status: Active`, `title: No` or `tags: [on, off]` parse as written.
- **Unknown frontmatter keys** (`aliases`, Obsidian fields, ...) are preserved on every rewrite.

## Reference library

Memories are short, curated *why* notes. Manuals, specs, papers and web pages are a different kind of
knowledge, so they live in a strictly separate layer, managed with `cortel ingest <file|folder|url> ...
--project NAME [--title T]`, `cortel ingest-list` and `cortel ingest-remove <doc_id>`:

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
