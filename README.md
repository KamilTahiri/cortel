<p align="center">
  <img src="src/cortel/assets/brain-mark.png" width="112" alt="Cortel logo">
</p>

<h1 align="center">Cortel</h1>

<p align="center"><b>Local, token-lean memory &amp; decision-graph MCP server + desktop app for AI coding agents.</b></p>

<p align="center">
  <img src="assets/demo.gif" width="960" alt="Cortel's Graph view replaying a vault's growth, then focusing a decision and its evolution">
</p>

Cortel gives Claude Code, Codex, Gemini CLI, Antigravity or any MCP client a long-term memory for *why* things are the way
they are: decisions and the alternatives you rejected, non-obvious root causes, tooling gotchas. Memories are
plain Markdown files you own; the agent finds them with a few hundred tokens instead of re-reading your repo.

## Why Cortel?

- **Every project, any MCP client.** One memory across all your repos, shared by Claude Code, Claude Desktop,
  Cursor, Windsurf, Google Antigravity, Codex or Gemini CLI, instead of notes tied to one folder and one tool.
- **Decisions evolve, they aren't overwritten.** A changed decision becomes a new memory linked to the old one
  (`supersedes`), so the history of *why* stays readable. Default searches only see what is current.
- **100% deterministic, zero background LLMs.** SQLite + FTS5 + a small local embedding model over plain Markdown
  on disk. No API keys, no token spend, nothing leaves your machine; the vault even opens in Obsidian.
- **You can see it.** A native desktop app with an interactive constellation Graph, Growth Replay of how your
  knowledge evolved, and a token/usage dashboard.
- **Guardrails and health checks built in.** Secrets and prompt-injection text are caught on write, and
  `cortel doctor` finds broken links, index drift and code pointers that no longer exist.

<p align="center">
  <img src="assets/screenshot-graph.png" width="49%" alt="Graph view, Obsidian Rose dark theme">
  <img src="assets/screenshot-memories.png" width="49%" alt="Memories view, Soft Cortex light theme">
</p>

## Quickstart

Cortel needs Python 3.13+. Install it straight from GitHub (it is not on PyPI yet):

```powershell
uv tool install "cortel[desktop] @ git+https://github.com/KamilTahiri/cortel"
# or
pipx install "cortel[desktop] @ git+https://github.com/KamilTahiri/cortel"
```

Leave out `[desktop]` if you only want the MCP server and the browser dashboard. The first search downloads the
embedding model (~250 MB, once).

**Connect your MCP clients** (Claude Code, Claude Desktop, Cursor, Windsurf, Google Antigravity). `init` shows what it will change,
backs files up and asks before writing:

```powershell
cortel init --dry-run      # show the plan only
cortel init                # register the server + the Claude Code / Antigravity hooks
```

For any other client, run `cortel serve` over stdio:
`{ "mcpServers": { "cortel": { "command": "cortel", "args": ["serve"] } } }`.

**Look at it:**

```powershell
cortel app                 # native desktop window
cortel ui                  # the same dashboard in your browser
cortel doctor              # health check of the vault and index
```

| | Windows | macOS | Linux |
|---|---|---|---|
| MCP server, CLI, `cortel doctor` | ✓ | ✓ | ✓ |
| Browser dashboard (`cortel ui`) | ✓ | ✓ | ✓ |
| Desktop app (`cortel app`) | ✓ Edge WebView2 | ✓ WebKit | ✓ GTK or Qt WebKit ([setup](docs/reference.md#desktop-app)) |
| Start Menu/Desktop shortcuts | ✓ | – | – |

**Try the demo vault** (40 fictional memories across four made-up projects) from a clone of this repository:

```powershell
cortel --vault demo_vault --db demo.db app
```

## Features

- **Desktop app & Graph** — a read-only dashboard as a native window or in the browser: the whole vault as a
  force-directed constellation, click-to-focus on a decision's neighbourhood and evolution, and Growth Replay
  from the first memory to today. → [Desktop app](docs/reference.md#desktop-app) ·
  [Graph](docs/reference.md#graph-the-knowledge-universe)
- **Claude Code & Antigravity hooks** — `SessionStart` injects a ~200-token brief of the project's key decisions;
  `Stop` nudges the agent once per long session to save a lasting *why*. → [Hooks](docs/reference.md#hooks-claude-code-and-antigravity)
- **Secret & injection guardrails** — unambiguous credentials and hidden Unicode are refused, prompt-injection
  phrasing is flagged and kept out of briefs. → [Guardrails](docs/architecture.md#guardrails-secrets-and-memory-poisoning)
- **Reference library** — ingest PDFs, web pages and Markdown into a separate, page-accurate search layer that
  never pollutes your memories. → [Reference library](docs/architecture.md#reference-library)
- **`cortel doctor`** — read-only health check for dangling links, broken supersede chains, index drift, stale
  `source_ref` paths and stored secrets; `--fix` applies only safe repairs. → [Doctor](docs/reference.md#cortel-doctor)
- **Hybrid search** — BM25 + embeddings fused with RRF, identifiers ranked first, and a relevance gate so nonsense
  returns `[]`. → [Search ranking](docs/architecture.md#search-ranking)

Agents use eight MCP tools: `search_index` → `traverse_graph` → `read_memory` for token-lean retrieval, and
`write_memory`, `supersede_memory`, `update_memory`, `archive_memory`, `search_library`. See the
[MCP tools reference](docs/reference.md#mcp-tools).

## CLI

| Command | What it does |
|---|---|
| `cortel serve` | MCP server over stdio (default command) |
| `cortel init` | register the MCP server and the Claude Code / Antigravity hooks in installed clients |
| `cortel app` / `cortel ui` | desktop app / browser dashboard |
| `cortel doctor` | read-only health check (exit code 1 on issues) |
| `cortel search "query" [--library]` | search memories (or the library) from the terminal |
| `cortel sync` / `cortel rebuild` | incremental / full re-index from the vault |
| `cortel stats` | MCP tool usage: calls, errors, latency, estimated tokens |
| `cortel ingest` / `ingest-list` / `ingest-remove` | manage reference-library documents |
| `cortel rename-project "OldApp" "NewApp"` | rename a project across the vault (`--dry-run` to preview) |
| `cortel hook-start` / `cortel hook-stop` | `SessionStart` / `Stop` hooks (Claude Code, Antigravity) |
| `cortel install-shortcut` | Windows: Start Menu + Desktop shortcuts for the app |

All options, environment variables (`CORTEL_HOME`, `CORTEL_VAULT`, ...) and data locations are in
[docs/reference.md](docs/reference.md); how it works under the hood is in [docs/architecture.md](docs/architecture.md).

## Development

```powershell
git clone https://github.com/KamilTahiri/cortel; cd cortel
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,desktop]"
.venv\Scripts\python -m pytest
```

From a checkout, Cortel keeps its data in the checkout itself (`vault/`, `memory.db`, `.models/`; all
git-ignored). Tests use the real fastembed model when available, else the hash embedder (force with
`$env:CORTEL_TEST_EMBEDDER="hash"`). `scripts/make_demo_vault.py` regenerates `demo_vault/` and
`scripts/record_demo.py` re-records the GIF and screenshots.

## License

[MIT](LICENSE) © 2026 Kamil Tahiri
