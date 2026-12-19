# Cortel reference

The complete reference for Cortel's MCP tools, CLI commands, configuration, agent hooks and the desktop
app. For how search, guardrails and sync work under the hood, see [architecture.md](architecture.md). Back to
the [README](../README.md).

- [MCP tools](#mcp-tools)
- [How agents should use it](#how-agents-should-use-it)
- [Usage log](#usage-log)
- [Configuration (environment variables)](#configuration-environment-variables)
- [`cortel init`](#cortel-init)
- [`cortel rename-project`](#cortel-rename-project)
- [`cortel doctor`](#cortel-doctor)
- [Hooks (Claude Code and Antigravity)](#hooks-claude-code-and-antigravity)
- [Web UI](#web-ui)
- [Desktop app](#desktop-app)
- [Graph: the knowledge universe](#graph-the-knowledge-universe)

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
| `search_library(query, project?, limit=5)` | `[{source, title, doc, project?, snippet}]` — [reference library](architecture.md#reference-library) only; `source` is a locator such as `manual.pdf#page=12`, `guide.md#rolling-back` or `https://site/page#section`, `snippet` ~60 words around the query words |

All payloads are compact JSON strings. MCP responses never include absolute file paths (the Brain API and CLI
still do).

`source_ref` is an optional list of code pointers (file paths, `file:line`, commit SHAs) stored in the
frontmatter and indexed for keyword search, so `search_index("src/foo.py")` finds the memories that cite a file.

**Size warnings:** `write_memory`, `supersede_memory` and `update_memory` return advisory warnings (but still
save) for a summary over 35 words (aim for one sentence under 30, since every search returns it) and a body
over 400 words. Writes that trip the [guardrails](architecture.md#guardrails-secrets-and-memory-poisoning) are
refused or saved with a warning.

## How agents should use it

The server sends its own usage rules to the client. In short: search before writing; save only lasting *why*
knowledge the repo doesn't already record; one atomic memory per decision, linked with `relates_to`; when a
decision changes, `supersede_memory` instead of writing a second one; always pass `source_ref` (file paths,
`file:line`, commit SHAs) so stale memories are easy to spot. Putting the same few lines in your `CLAUDE.md` /
`AGENTS.md` makes agents follow them reliably (`cortel init` prints a snippet).

**What to save:** lasting *why* decisions, rejected alternatives, non-obvious root causes, and cross-session
environment/tooling gotchas the repo doesn't already explain. Not routine implementation summaries that
code, comments, README/AGENTS.md or git history already record.

**Lots of information at once:** one memory per distinct decision or root cause, linked with `relates_to`;
never bundle unrelated topics, and never split one indivisible topic into "Part 1 / Part 2". A single decision
that is still over ~400 words after dropping code snippets and facts already in git stays one memory (the limit
only warns). Large raw reference material (docs, tables, specs) goes into the library with `cortel ingest`; the
vault keeps the short takeaway with the library locator in `source_ref`.

## Usage log

Every tool call appends one line to `usage.jsonl` next to `memory.db`: `timestamp` (UTC), `tool`, `duration_ms`,
`input_chars`, `output_chars`, `est_tokens` (`(input+output)//4`), plus `error` when the call failed. Searches
(`search_index`, `search_library`) also log `query_hash` (8 hex chars of BLAKE2b over the lower-cased query; the
text itself is never logged) and `result_count`; `read_memory` logs `not_found_count`.

`cortel stats` summarises it: calls, errors, average latency and estimated tokens per tool, plus empty and
repeated searches (the same hash recurring within 10 minutes) and not-found `read_memory` ids. `--json` gives
raw output, `--index` adds node/edge counts. Lines written before 0.4.1 lack the search fields and are left out
of those numbers only.

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `CORTEL_HOME` | the checkout when run from source, else `%LOCALAPPDATA%\Cortel` (Windows), `~/Library/Application Support/Cortel` (macOS) or `$XDG_DATA_HOME/cortel` (default `~/.local/share/cortel`) |
| `CORTEL_VAULT` | `$HOME/vault` |
| `CORTEL_DB` | `$HOME/memory.db` |
| `CORTEL_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |
| `CORTEL_MODELS` | `$HOME/.models` (model cache; kept out of `%TEMP%` so Windows cleanup doesn't delete it) |
| `CORTEL_LIBRARY` | `$HOME/library` (ingested reference documents) |
| `CORTEL_EMBEDDER` | `fastembed` (or `hash`: lexical-only offline fallback, no model download) |
| `CORTEL_VECTOR_BACKEND` | auto (`numpy` forces the fallback instead of sqlite-vec) |
| `CORTEL_MIN_SIMILARITY` | per model (`0.34` for MiniLM, `0.60` for bge-small): cosine floor for vector-only search hits |

`$HOME` in the table means `CORTEL_HOME`. The global flags `--vault` and `--db` override the vault and database
for one command (for example `cortel --vault demo_vault --db demo.db app`).

Changing the model or backend is detected on startup (or by `rebuild`) and all vectors are recomputed.
Restart every running Cortel MCP server after switching models: an old server still embedding with the
previous model would keep fighting over the vector table.

## `cortel init`

```powershell
cortel init --dry-run      # show the plan only
cortel init                # register the server + the Stop/SessionStart hooks (Claude Code, Antigravity)
```

`init` finds Claude Code, Claude Desktop (including the Microsoft Store build on Windows), Cursor, Windsurf and
Google Antigravity, shows exactly what it will change and asks before writing. It only touches its own entries
(`mcpServers.cortel`, the `cortel hook-*` hooks and, in Antigravity's `hooks.json`, the named hook `cortel`), keeps env vars you set on its entry, backs every file up
first (to `<data folder>/backups/`), skips a config that doesn't parse, and changes nothing on a second run.

Options: `--client claude-code|claude-desktop|cursor|windsurf|antigravity|all` (repeatable), `--hooks stop,start` or
`--no-hooks`, `--yes`, `--verify` (start the server once and check that it answers MCP). It prints a
`CLAUDE.md` snippet with the usage rules instead of editing your `CLAUDE.md` (for Antigravity: paste it into a
`GEMINI.md` or `AGENTS.md` rules file).

**Antigravity** (the 2.0 app, the `agy` CLI and the IDE) counts as installed when `~/.gemini/config/` or one of
`~/.gemini/antigravity`, `antigravity-cli`, `antigravity-ide` exists; a bare `~/.gemini` (Gemini CLI) is not
enough. The paths are the same on Windows, macOS and Linux:

| File | What `init` writes |
|---|---|
| `~/.gemini/config/mcp_config.json` | `mcpServers.cortel` (stdio `command`/`args`/`env`); the file `agy mcp list` reads |
| `~/.gemini/antigravity/mcp_config.json` | the same entry, only if this pre-2.0 file already exists (never created) |
| `~/.gemini/config/hooks.json` | the named hook `cortel` with `SessionStart` and `Stop` handlers |

Manual setup: `claude mcp add --scope user cortel -- cortel serve`, or for any other MCP client run
`cortel serve` over stdio:

```json
{ "mcpServers": { "cortel": { "command": "cortel", "args": ["serve"] } } }
```

## `cortel rename-project`

```powershell
cortel rename-project "OldApp" "NewApp" --dry-run   # preview: counts by status, folder move, every file
cortel rename-project "OldApp" "NewApp"
```

Renames a project across the whole vault: every memory whose project matches `OLD` (case-insensitively), active,
superseded and archived alike, so no old name lingers in filters, the Graph or the SessionStart brief.

- Only the `project:` line of each file changes; ids, timestamps, links, the body and unknown keys stay
  byte-for-byte. Every rewritten file is parsed back and compared before anything is written, and one surprise
  (say, a multi-line `project:` value) aborts the run with nothing changed.
- Files move from the old project folder into the new one (subfolders kept; a name already taken there gets a
  `-2` suffix) and emptied folders are removed. Case-only renames (`newapp` -> `NewApp`) work, also on
  Windows and macOS.
- Refused: an unknown `OLD`, a name that is already `NEW`, or a `NEW` that already has memories. Pass `--merge`
  to merge into it on purpose; the merged memories then take `NEW`'s existing spelling.
- The index is synced right away (nothing is re-embedded), so `search_index`, `doctor`, the UI and `hook-start`
  see the new name at once. Reference-library documents are not moved; the preview lists them.
- It is a CLI command only, on purpose: renaming a project is a maintenance step for a human, not something an
  agent should do mid-session.

## `cortel doctor`

```powershell
cortel doctor [--repo PATH] [--project NAME] [--fix] [--json]
```

`cortel doctor` opens `memory.db` read-only, never loads the embedding model and exits 1 when it finds:
unparseable files, non-canonical `status`/`type` case, duplicate ids, dangling links, links to superseded memories
(with the successor), broken supersede chains, index drift (unindexed, changed or vanished files) and FTS/vector row
count mismatches. It also fails on stored secrets and hidden Unicode in *any* memory (superseded and archived
ones too) and lists softer guardrail findings as warnings.

- `--repo PATH` also checks the `source_ref` paths (`file`, `file:line`, `file#L3-L9`) and commit SHAs of the
  active memories of the project named like the repo folder (or `--project`).
- It also checks the library: unreadable document folders, documents not indexed or changed since indexing,
  index rows whose folder is gone, chunks without vectors and FTS/vector row counts. After a model switch,
  memories and chunks without vectors are reported as `unembedded` (fixable).
- `--fix` applies only strictly safe repairs: lower-casing `status`/`type` in place (every other byte kept) and
  an incremental sync of the memory index and/or the library. Everything else is left for a human.
- Advisory warnings never change the exit code: `long_summary` (an active memory's summary over 35 words) and
  `long_body` (over 400 words).

## Hooks (Claude Code and Antigravity)

`cortel init` adds both hooks for you, for Claude Code and for Antigravity. The same `hook-start` / `hook-stop`
commands serve both: they recognise Antigravity's camelCase payload (`conversationId`, `transcriptPath`,
`hookEventName`) and answer in its format. To configure them by hand, add them to `~/.claude/settings.json`
(Claude Code) or `~/.gemini/config/hooks.json` (Antigravity, see [below](#antigravity-hooksjson)).

### Capture hook (`Stop`)

Agents tend to forget to save at the end of long sessions. `hook-stop` is a Claude Code `Stop` hook that, **at most
once per session**, asks Claude to save a lasting *why* (or to end silently if nothing qualifies). It stays silent
unless the session made 25+ tool calls including file edits and saved nothing to Cortel yet, never fires
inside its own continuation, loads no model and scans the transcript in tens of milliseconds.

```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command", "timeout": 10,
      "command": "cortel hook-stop" }] }]
  }
}
```

`PreCompact` was considered and rejected: it cannot reach the model before compaction, so it cannot trigger a save.

In Antigravity the hook reads `transcriptPath` (`.../brain/<conversation>/.system_generated/logs/transcript_full.jsonl`),
counts the model's `tool_calls`, treats `edit_file`, `write_file`, `write_to_file`, `replace_file_content` and
`multi_replace_file_content` as file edits and a `call_mcp_tool` whose `ToolName` is `write_memory`,
`supersede_memory`, `update_memory` or `archive_memory` as a save. It answers `{"decision": "continue", "reason":
...}`, which Antigravity injects as a system message. It stays silent when `continuationActive` is true and
whenever `terminationReason` is anything but `NO_TOOL_CALL` (errors, cancels, limits).

### Project brief (`SessionStart`)

`hook-start [--max-tokens 250]` gives every new session a head start: it maps the session's working directory to
a vault project and injects a brief of about 150-250 tokens, the project's hub decisions (active decisions and
architecture notes with the most links) and its most recently updated memories, as titles and ids only:

```text
Cortel memory for project "Harbor" (10 active memories). Before changing an approach here,
search_index(project="Harbor"); read_memory(<id>) gives the full why.
Key decisions:
- arch_ec0f13 Harbor pipeline: plan, diff, apply
- dec_a0a223 Rollback via blue/green switch with health-gated cutover
Recent:
- bug_370099 Apply hung waiting for an SSH passphrase prompt (2026-11-30)
```

- **Project matching:** the repository root is found by walking up to `.git` (a worktree maps back to its main
  repository). The first of these that names a vault project wins, case-insensitively: a `.cortel-project`
  file in the repository root (one line, the project name), the repository folder name, the current folder.
  No match means no output and no tokens.
- **Deterministic and fast:** one read-only query on `memory.db`; no model, no network, no LLM. Resumed
  sessions get nothing (the brief is already in the transcript); `startup`, `clear` and `compact` do.
- **Antigravity:** the project comes from `cwd` (or the first of `workspacePaths`) and the brief is returned as
  `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`. Antigravity sends no `source` field and keeps
  injected system messages in the conversation, so each conversation is briefed once (a marker per
  `conversationId` in `.hook_state/` next to `memory.db`) instead of again on resume.
- Memories that trip the injection guardrails are never put into the brief. Each brief is logged to
  `usage.jsonl` as `hook-start`, so its token cost shows up in `cortel stats` and the Usage tab.

```json
{ "hooks": { "SessionStart": [{ "hooks": [{ "type": "command", "timeout": 10,
    "command": "cortel hook-start" }] }] } }
```

### Antigravity `hooks.json`

Antigravity's hooks file maps a hook *name* to its events; `SessionStart` and `Stop` take a flat list of
handlers (no `matcher` group). Commands run through `cmd /c` on Windows (`sh -c` elsewhere) from the folder
holding `hooks.json`, so `init` writes the full path of the Python that runs Cortel:

```json
{
  "cortel": {
    "SessionStart": [{ "type": "command", "command": "cortel hook-start", "timeout": 10 }],
    "Stop": [{ "type": "command", "command": "cortel hook-stop", "timeout": 10 }]
  }
}
```

Set `"enabled": false` on the `cortel` hook to switch both off; `init` leaves that setting alone. Antigravity
parses hook output strictly (an unknown key voids it), so Cortel's answers contain only the documented keys.

## Web UI

`cortel ui [--port 8765] [--no-browser]` serves a read-only dashboard on `http://127.0.0.1:8765/` (a free port
if that one is taken) and opens it in the browser. Standard library only, decoupled from the MCP server: it reads
the Markdown vault and `usage.jsonl` directly, loads no model and never writes.

- Filter by status, type and project, search, and read each body rendered as Markdown (headings, lists,
  bold/italic, inline code, fenced code blocks, quotes; built from DOM nodes, so HTML inside a memory shows as
  text and never runs), with `source_ref` and clickable `relates_to` / supersedes / superseded-by / linked-from
  links.
- Per-tool usage stats with proportion bars.
- Two themes cover every tab, the graph included: "Soft Cortex" (light, blush pink) and "Obsidian Rose" (dark),
  switched with `T` or the top-bar button; `/` focuses search.
- It answers GET only, rejects requests for any other host name (DNS-rebinding guard) and sends a strict
  Content-Security-Policy.

The logo master is `src/cortel/assets/brain-mark.png` (2048 px, transparent); `python scripts/build_logo.py
[source]` cleans a new source image into it, re-embeds the header and favicon renditions and writes the Windows
icon `src/cortel/assets/brain-mark.ico` (16-256 px, small sizes with thickened lines; needs Pillow).

## Desktop app

```powershell
.venv\Scripts\python -m pip install -e ".[desktop]"     # pywebview; optional, the MCP server never needs it
.venv\Scripts\cortel app                # any OS
.venv\Scripts\cortel install-shortcut   # Windows: Start Menu + Desktop "Cortel" shortcuts
```

The app runs the read-only UI server in-process on `127.0.0.1` with a free port and shows it in a native
window through pywebview (1360×860, minimum 960×640): Edge WebView2 on Windows, WebKit on macOS, GTK or Qt
WebKit on Linux. Closing the window stops the server and the process. The page remembers your theme on every
OS (in `desktop.json`: `~/Library/Application Support/Cortel` on macOS, `~/.config/cortel` on Linux).
`cortel app --debug` enables the developer tools.

On Linux, pywebview needs a GUI toolkit: the system packages for GTK WebKit (Debian/Ubuntu:
`python3-gi gir1.2-webkit2-4.1`) or `pip install "pywebview[qt]"`.

**Open file / Reveal in folder** (Memories tab, desktop app only): open the memory's `.md` file in your default
editor, or show it selected in Explorer, Finder or your Linux file manager. These two actions exist only on the
app's pywebview bridge, never as HTTP routes: the UI server stays GET-only and `cortel ui` in a browser doesn't
show them. The page sends a memory id, never a path. The file is looked up in the vault when you click and
opened only if, with symlinks and junctions resolved, it is a `.md` file inside the vault folder, and only while
the window still shows Cortel's own page.

### Windows details

Start *Cortel* from the Start Menu, the Desktop or a pinned taskbar icon: the shortcut runs the installed
environment's `pythonw.exe -m cortel app`, so no console window opens. `cortel install-shortcut [--desktop]
[--start-menu]` creates them (default: both); on other systems it prints how to launch the app instead.
Windows-only touches (all skipped on other systems):

- It has its own AppUserModelID (`Cortel.Desktop.App`, also stored in the shortcuts) and the brain icon, so
  the taskbar shows and pins *Cortel*, not Python. A second launch brings the open window to the front.
- The native title bar follows the page theme (dark for Obsidian Rose, light for Soft Cortex), also when you
  toggle it.
- The WebView2 profile lives in `%LOCALAPPDATA%\Cortel\WebView2`, outside the repo. The page keeps its theme
  in `localStorage`, which belongs to one origin, and the port changes every launch. So the app also keeps your
  explicit theme choice in `%LOCALAPPDATA%\Cortel\desktop.json` and passes it to the page as `?theme=`.
- Without pywebview, `app` prints the install command (a message box under `pythonw.exe`) instead of a traceback.

## Graph: the knowledge universe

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
each other by bounding box and fade in as you zoom; hovering shows the full title. A press that moves under 4 px is
a click; dragging pulls linked neighbours along and the layout settles about a second after release.

`/api/graph` serves the nodes and edges: undirected `relates_to` links are deduplicated, evolution edges point
old -> new whichever side recorded them, and links to missing ids are counted (`dangling`) rather than drawn. It
stays smooth with hundreds of memories (checked at 600+).

The vault also opens as an Obsidian vault as-is (frontmatter shows as properties, unknown keys survive rewrites).
Links stay id-based rather than `[[wikilinks]]`, so Obsidian's graph won't draw them; use the UI's Graph tab
instead.
