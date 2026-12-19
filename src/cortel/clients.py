"""`cortel init`: register the MCP server (and the agent hooks) in the MCP clients on this machine.

Supported: Claude Code (user scope: ~/.claude.json, hooks in ~/.claude/settings.json), Claude Desktop
(Windows classic and MSIX paths, macOS, Linux), Cursor (~/.cursor/mcp.json), Windsurf
(~/.codeium/windsurf/mcp_config.json) and Google Antigravity (global customization root ~/.gemini/config/:
mcp_config.json and hooks.json, the same on every OS; the pre-2.0 ~/.gemini/antigravity/mcp_config.json is
updated too when it exists). A client counts as installed when its config folder exists.

Safety rules, all enforced here:
* Each config file gets an edit function. The plan runs it on a copy; applying runs it again on a fresh
  read just before writing. So the plan is exactly what gets written, a second run changes nothing,
  and a file that a running client rewrote in between is not clobbered with stale content.
* Only our own entries are touched: `mcpServers.<name>` and hooks whose command runs `cortel
  hook-stop`/`hook-start` (in Antigravity's hooks.json: the named hook `cortel`). Old `engram`/`second_brain` entries are replaced, and that is shown in the plan.
  Env vars already set on our entry are kept.
* A file that does not parse as a JSON object is reported and skipped, never rewritten.
* Every written file is first copied to <user data>/backups/<client>/<file>.<timestamp>; writes go to a
  temp file that is then swapped in atomically.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

HOOK_TIMEOUT = 10
HOOK_EVENTS = {"stop": ("Stop", "hook-stop"), "start": ("SessionStart", "hook-start")}
LEGACY_SERVER_KEYS = ("engram", "second-brain", "second_brain", "secondbrain")
_HOOK_CMD = re.compile(r"(?:-m\s+|[\\/\s\"']|^)(cortel|engram|second_brain|second-brain)(?:\.exe)?[\"']?\s+(hook-stop|hook-start)\b")
_LEGACY_MODULE = re.compile(r"^(engram|second_brain)$")

CLAUDE_MD_SNIPPET = """\
## Cortel Memory Protocol
You have access to the `cortel` MCP server. Follow these rules:
1. **Recall first:** at the start of a task, or when asked about past decisions, call `search_index`, then
   `read_memory` only for the 1-3 most relevant ids.
2. **Evolve, don't duplicate:** search before writing. Decision changed -> `supersede_memory`; approach
   removed -> `archive_memory`; typo, tags, links or code pointer -> `update_memory`.
3. **Save only what the repo can't tell you:** lasting *why* decisions, rejected alternatives, non-obvious
   root causes, environment gotchas. One atomic memory per topic, summary under 30 words, always with
   `source_ref` (file paths, file:line, commit SHAs).
4. **Link context:** pass related ids in `relates_to`."""


# ----------------------------------------------------------------------------------------- the plan
@dataclass
class Change:
    target: str  # "mcpServers.cortel", "hooks.Stop", ...
    action: str  # add | update | remove | unchanged
    before: Any = None
    after: Any = None


@dataclass
class FilePlan:
    client: str
    path: Path
    edit: Callable[[dict], list[Change]]
    changes: list[Change] = field(default_factory=list)
    error: str | None = None
    exists: bool = True

    @property
    def dirty(self) -> bool:
        return self.error is None and any(c.action != "unchanged" for c in self.changes)


@dataclass
class Client:
    key: str
    label: str
    files: list[tuple[Path, str]]  # (path, kind: "claude-code" | "mcp" | "hooks" | "antigravity-hooks")
    installed: bool


# ----------------------------------------------------------------------------------------- detection
def _same(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def detect_clients(home: Path | None = None, env: dict | None = None, platform: str | None = None) -> list[Client]:
    home = home or Path.home()
    env = os.environ if env is None else env
    platform = platform or sys.platform
    clients = [Client("claude-code", "Claude Code",
                      [(home / ".claude.json", "claude-code"), (home / ".claude" / "settings.json", "hooks")],
                      (home / ".claude.json").exists() or (home / ".claude").is_dir())]

    desktop: list[Path] = []
    if platform == "win32":
        appdata = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        desktop.append(appdata / "Claude" / "claude_desktop_config.json")
        # The Microsoft Store (MSIX) build keeps its own copy under its package folder.
        packages = local / "Packages"
        if packages.is_dir():
            desktop += sorted(p / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
                              for p in packages.glob("Claude_*") if p.is_dir())
    elif platform == "darwin":
        desktop.append(home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json")
    else:
        desktop.append(Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "Claude" / "claude_desktop_config.json")
    unique: list[Path] = []
    for p in desktop:
        if p.parent.is_dir() and not any(_same(p, q) for q in unique):
            unique.append(p)
    clients.append(Client("claude-desktop", "Claude Desktop", [(p, "mcp") for p in unique], bool(unique)))
    clients.append(Client("cursor", "Cursor", [(home / ".cursor" / "mcp.json", "mcp")], (home / ".cursor").is_dir()))
    windsurf = home / ".codeium" / "windsurf"
    clients.append(Client("windsurf", "Windsurf", [(windsurf / "mcp_config.json", "mcp")], windsurf.is_dir()))
    clients.append(antigravity_client(home))
    return clients


def antigravity_client(home: Path) -> Client:
    """Antigravity 2.0, its CLI (`agy`) and the IDE share ~/.gemini/config/ for MCP servers and hooks. A bare
    ~/.gemini is not enough: Gemini CLI uses it too, so an Antigravity product folder must exist."""
    gemini = home / ".gemini"
    config = gemini / "config"
    installed = config.is_dir() or any((gemini / d).is_dir() for d in ("antigravity", "antigravity-cli", "antigravity-ide"))
    files = [(config / "mcp_config.json", "mcp")]
    legacy = gemini / "antigravity" / "mcp_config.json"  # read by pre-2.0 builds; never created
    if legacy.is_file() and not _same(legacy, files[0][0]):
        files.append((legacy, "mcp"))
    files.append((config / "hooks.json", "antigravity-hooks"))
    return Client("antigravity", "Antigravity", files, installed)


# ----------------------------------------------------------------------------------------- entries
def python_exe() -> str:
    return str(Path(sys.executable).resolve())


def server_entry(extra_args: list[str], env: dict[str, str], claude_code: bool) -> dict:
    entry: dict[str, Any] = {"type": "stdio"} if claude_code else {}
    entry["command"] = python_exe()
    entry["args"] = ["-m", "cortel", *extra_args, "serve"]
    if env:
        entry["env"] = dict(env)
    return entry


def hook_command(sub: str, extra_args: list[str]) -> str:
    quote = lambda s: f'"{s}"' if " " in s else s  # noqa: E731
    exe = Path(python_exe()).as_posix()
    return " ".join([f'"{exe}"', "-m", "cortel", *(quote(a) for a in extra_args), sub])


def _is_legacy_entry(key: str, entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    args = [str(a) for a in entry.get("args") or []]
    module = args[args.index("-m") + 1] if "-m" in args[:-1] else ""
    command = Path(str(entry.get("command", ""))).stem.lower()
    return key.lower() in LEGACY_SERVER_KEYS or bool(_LEGACY_MODULE.match(module)) or command in ("engram",)


def edit_servers(name: str, template: dict) -> Callable[[dict], list[Change]]:
    def edit(data: dict) -> list[Change]:
        entry = copy.deepcopy(template)
        servers = data.get("mcpServers")
        if servers is None:
            servers = data["mcpServers"] = {}
        if not isinstance(servers, dict):
            raise ValueError("mcpServers is not an object")
        changes: list[Change] = []
        for key in [k for k in servers if k != name and _is_legacy_entry(k, servers[k])]:
            changes.append(Change(f"mcpServers.{key}", "remove", servers[key], None))
            if name not in servers:  # carry the old entry's env (vault and db paths) over
                old_env = servers[key].get("env") or {}
                entry_env = {re.sub(r"^(ENGRAM|SECOND_BRAIN)_", "CORTEL_", k): v for k, v in old_env.items()}
                if entry_env:
                    entry.setdefault("env", {})
                    entry["env"] = {**entry_env, **entry["env"]}
            del servers[key]
        current = servers.get(name)
        wanted = dict(entry)
        if isinstance(current, dict) and isinstance(current.get("env"), dict):
            wanted["env"] = {**current["env"], **(entry.get("env") or {})}  # never drop the user's env vars
        if current == wanted:
            changes.append(Change(f"mcpServers.{name}", "unchanged"))
        else:
            changes.append(Change(f"mcpServers.{name}", "update" if current is not None else "add", current, wanted))
            servers[name] = wanted
        return changes
    return edit


def edit_hooks(commands: dict[str, str]) -> Callable[[dict], list[Change]]:
    """commands: {"Stop": cmd, "SessionStart": cmd}."""
    def edit(data: dict) -> list[Change]:
        hooks = data.get("hooks")
        if hooks is None:
            hooks = data["hooks"] = {}
        if not isinstance(hooks, dict):
            raise ValueError("hooks is not an object")
        changes = []
        for event, command in commands.items():
            sub = command.rsplit(" ", 1)[-1]
            groups = hooks.setdefault(event, [])
            if not isinstance(groups, list):
                raise ValueError(f"hooks.{event} is not a list")
            ours = [(g, h) for g in groups if isinstance(g, dict) for h in (g.get("hooks") or [])
                    if isinstance(h, dict) and (m := _HOOK_CMD.search(str(h.get("command", "")))) and m.group(2) == sub]
            target = f"hooks.{event}"
            if not ours:
                groups.append({"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]})
                changes.append(Change(target, "add", None, command))
                continue
            (first_group, first), extra = ours[0], ours[1:]
            for g, h in extra:  # duplicates would run the hook twice
                g["hooks"].remove(h)
                changes.append(Change(target, "remove", h.get("command"), None))
            hooks[event] = [g for g in groups if not isinstance(g, dict) or g.get("hooks") != []]
            before = dict(first)
            first.update({"type": "command", "command": command})
            first.setdefault("timeout", HOOK_TIMEOUT)
            changes.append(Change(target, "unchanged" if first == before else "update", before.get("command"), command))
        return changes
    return edit


AG_HOOK_NAME = "cortel"


def edit_antigravity_hooks(commands: dict[str, str]) -> Callable[[dict], list[Change]]:
    """Antigravity's hooks.json: {"<hook name>": {"enabled": bool, "<Event>": [handler, ...]}}, where
    SessionStart and Stop take a flat list of {"type": "command", "command", "timeout"} handlers. Ours live
    under the named hook `cortel`; a cortel handler found under another name is removed so it cannot run
    twice. `"enabled": false` set by the user on our hook is left alone."""
    def edit(data: dict) -> list[Change]:
        ours = data.get(AG_HOOK_NAME)
        if ours is None:
            ours = data[AG_HOOK_NAME] = {}
        if not isinstance(ours, dict):
            raise ValueError(f"{AG_HOOK_NAME} is not an object")
        changes = []
        for event, command in commands.items():
            sub = command.rsplit(" ", 1)[-1]
            target = f"{AG_HOOK_NAME}.{event}"

            def is_ours(h: Any, sub: str = sub) -> bool:
                m = _HOOK_CMD.search(str(h.get("command", ""))) if isinstance(h, dict) else None
                return bool(m) and m.group(2) == sub

            for name, spec in list(data.items()):
                if name == AG_HOOK_NAME or not isinstance(spec, dict) or not isinstance(spec.get(event), list):
                    continue
                for h in [h for h in spec[event] if is_ours(h)]:
                    spec[event].remove(h)
                    changes.append(Change(f"{name}.{event}", "remove", h.get("command"), None))
            handlers = ours.setdefault(event, [])
            if not isinstance(handlers, list):
                raise ValueError(f"{target} is not a list")
            found = [h for h in handlers if is_ours(h)]
            if not found:
                handlers.append({"type": "command", "command": command, "timeout": HOOK_TIMEOUT})
                changes.append(Change(target, "add", None, command))
                continue
            for h in found[1:]:
                handlers.remove(h)
                changes.append(Change(target, "remove", h.get("command"), None))
            first, before = found[0], dict(found[0])
            first.update({"type": "command", "command": command})
            first.setdefault("timeout", HOOK_TIMEOUT)
            changes.append(Change(target, "unchanged" if first == before else "update", before.get("command"), command))
        return changes
    return edit


# ----------------------------------------------------------------------------------------- files
def _load(path: Path) -> tuple[dict, str]:
    if not path.exists():
        return {}, ""
    raw = path.read_text(encoding="utf-8-sig")
    if not raw.strip():
        return {}, raw
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data, raw


def _indent(raw: str) -> int:
    m = re.search(r"\n( +)\"", raw)
    return len(m.group(1)) if m else 2


def plan_file(fp: FilePlan) -> FilePlan:
    try:
        data, _ = _load(fp.path)
        fp.exists = fp.path.exists()
        fp.changes = fp.edit(copy.deepcopy(data))
    except (ValueError, OSError) as exc:  # json.JSONDecodeError is a ValueError
        fp.error = f"{type(exc).__name__}: {exc} (left untouched)"
    return fp


def backup_dir() -> Path:
    from cortel.config import user_data_dir

    return user_data_dir() / "backups"


def apply_file(fp: FilePlan, backups: Path, stamp: str) -> Path | None:
    """Re-read, re-apply the edit, back up, write atomically. Returns the backup path (if any)."""
    data, raw = _load(fp.path)
    if not any(c.action != "unchanged" for c in fp.edit(data)):
        return None
    backup = None
    if fp.path.exists():
        backup = backups / fp.client / f"{fp.path.name}.{stamp}"
        n = 1
        while backup.exists():  # one client can own two files with the same name (Antigravity, Claude Desktop)
            n += 1
            backup = backups / fp.client / f"{fp.path.name}.{stamp}.{n}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fp.path, backup)
    fp.path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=_indent(raw), ensure_ascii=False) + ("\n" if raw.endswith("\n") or not raw else "")
    fd, tmp = tempfile.mkstemp(prefix=f".{fp.path.name}.", suffix=".tmp", dir=fp.path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        json.loads(Path(tmp).read_text(encoding="utf-8"))  # never swap in something unreadable
        os.replace(tmp, fp.path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return backup


def build_plans(clients: list[Client], name: str, extra_args: list[str], env: dict[str, str],
                hook_events: list[str]) -> list[FilePlan]:
    plans = []
    for c in clients:
        for path, kind in c.files:
            if kind in ("hooks", "antigravity-hooks"):
                if not hook_events:
                    continue
                cmds = {HOOK_EVENTS[e][0]: hook_command(HOOK_EVENTS[e][1], extra_args) for e in hook_events}
                edit = edit_hooks(cmds) if kind == "hooks" else edit_antigravity_hooks(cmds)
            else:
                # vault/db reach the server through env (CORTEL_VAULT/DB); hooks get them as flags
                edit = edit_servers(name, server_entry([], env, claude_code=kind == "claude-code"))
            plans.append(plan_file(FilePlan(c.label, path, edit)))
    return plans


# ----------------------------------------------------------------------------------------- report
def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 160 else text[:157] + "..."


def format_plan(clients: list[Client], plans: list[FilePlan], skipped: list[Client]) -> str:
    lines = []
    for c in clients:
        lines.append(c.label)
        for fp in (p for p in plans if p.client == c.label):
            lines.append(f"  {fp.path}{'' if fp.exists else '  (new file)'}")
            if fp.error:
                lines.append(f"    ERROR {fp.error}")
                continue
            for ch in fp.changes:
                lines.append(f"    {ch.action:<9} {ch.target}")
                if ch.action in ("update", "remove") and ch.before is not None:
                    lines.append(f"      - {_short(ch.before)}")
                if ch.action in ("add", "update") and ch.after is not None:
                    lines.append(f"      + {_short(ch.after)}")
    for c in skipped:
        lines.append(f"{c.label}: not installed (skipped)")
    return "\n".join(lines)


# ----------------------------------------------------------------------------------------- verify
def configured_entry(plans: list[FilePlan], name: str) -> dict | None:
    """Our server entry as it now stands in the first MCP config that has it."""
    for fp in plans:
        if fp.error or not any(c.target == f"mcpServers.{name}" for c in fp.changes):
            continue
        try:
            entry = _load(fp.path)[0].get("mcpServers", {}).get(name)
        except (ValueError, OSError):
            continue
        if isinstance(entry, dict) and entry.get("command"):
            return entry
    return None


def verify_server(entry: dict, timeout: float = 60.0) -> str:
    """MCP initialize + tools/list over stdio against the configured command. Returns a status line."""
    proc_env = {**os.environ, **(entry.get("env") or {})}
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "cortel-init", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    try:
        proc = subprocess.Popen([entry["command"], *entry.get("args", [])], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=proc_env,
                                text=True, encoding="utf-8")
    except OSError as exc:
        return f"FAILED to start: {exc}"
    try:
        deadline = time.monotonic() + timeout
        for m in msgs:
            proc.stdin.write(json.dumps(m) + "\n")
            proc.stdin.flush()
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                return f"FAILED: server exited (code {proc.poll()})"
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == 2:
                tools = [t["name"] for t in msg.get("result", {}).get("tools", [])]
                return f"ok: {len(tools)} tools ({', '.join(tools[:3])}, ...)" if tools else f"FAILED: {msg}"
        return "FAILED: no answer in time"
    finally:
        proc.kill()
        proc.wait(timeout=5)


# ----------------------------------------------------------------------------------------- command
def run_init(selected: list[str] | None, hook_events: list[str], name: str, extra_args: list[str],
             env: dict[str, str], dry_run: bool, yes: bool, verify: bool,
             clients: list[Client] | None = None, backups: Path | None = None,
             ask: Callable[[str], str] = input, out=print, interactive: bool | None = None) -> int:
    clients = clients if clients is not None else detect_clients()
    wanted = [c for c in clients if not selected or c.key in selected]
    active = [c for c in wanted if c.installed]
    skipped = [c for c in wanted if not c.installed]
    if not active:
        out("No supported MCP client found (Claude Code, Claude Desktop, Cursor, Windsurf, Antigravity).")
        return 1
    plans = build_plans(active, name, extra_args, env, hook_events)
    out(format_plan(active, plans, skipped))
    dirty = [p for p in plans if p.dirty]
    errors = [p for p in plans if p.error]
    if not dirty:
        out("\nNothing to change: Cortel is already set up" + (" (fix the errors above first)." if errors else "."))
    elif dry_run:
        out("\nDry run: nothing was written.")
    else:
        if not yes:
            if not (sys.stdin.isatty() if interactive is None else interactive):
                out("\nNo terminal to confirm in: nothing was written (rerun with --yes to apply).")
                return 1
            if ask(f"\nApply these changes to {len(dirty)} file(s)? [y/N] ").strip().lower() not in ("y", "yes"):
                out("Nothing was written.")
                return 1
        backups = backups or backup_dir()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for fp in dirty:
            try:
                backup = apply_file(fp, backups, stamp)
            except (ValueError, OSError) as exc:
                out(f"ERROR {fp.path}: {exc} (left untouched)")
                errors.append(fp)
                continue
            out(f"wrote {fp.path}" + (f"  (backup: {backup})" if backup else ""))
        out("Restart the clients you changed so they load the cortel server.")
    if verify:
        out("\nVerifying the server command (MCP initialize + tools/list)...")
        out("  " + verify_server(configured_entry(plans, name) or server_entry([], env, claude_code=False)))
    if any(c.key == "claude-code" for c in active):
        out("\nTip: add these rules to ~/.claude/CLAUDE.md (or a project CLAUDE.md / AGENTS.md) so agents use "
            "the memory reliably:\n\n" + CLAUDE_MD_SNIPPET)
    elif any(c.key == "antigravity" for c in active):
        out("\nTip: add these rules to a GEMINI.md or AGENTS.md rules file so the agent uses the memory "
            "reliably:\n\n" + CLAUDE_MD_SNIPPET)
    return 1 if errors else 0
