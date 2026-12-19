"""`cortel init`: detection, idempotent edits, legacy migration, backups and never corrupting a config."""

import json
import sys
from pathlib import Path

import pytest

from cortel import clients as cl


def _home(tmp_path):
    home = tmp_path / "home"
    env = {"APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local")}
    (home / ".claude").mkdir(parents=True)
    (home / "AppData" / "Roaming" / "Claude").mkdir(parents=True)
    (home / "AppData" / "Local" / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude").mkdir(parents=True)
    (home / ".cursor").mkdir()
    return home, env


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _run(home, osenv, *, platform="win32", **kw):
    lines = []
    kw.setdefault("selected", None)
    kw.setdefault("hook_events", ["stop", "start"])
    code = cl.run_init(kw.pop("selected"), kw.pop("hook_events"), "cortel", kw.pop("extra_args", []), kw.pop("env", {}),
                       kw.pop("dry_run", False), kw.pop("yes", True), False,
                       clients=cl.detect_clients(home, osenv, platform), backups=home / "backups",
                       out=lines.append, interactive=False, **kw)
    return code, "\n".join(lines)


def test_detects_claude_code_both_desktop_paths_cursor_and_skips_windsurf(tmp_path):
    home, env = _home(tmp_path)
    found = {c.key: c for c in cl.detect_clients(home, env, "win32")}
    assert found["claude-code"].installed and found["cursor"].installed and not found["windsurf"].installed
    desktop = [p for p, _ in found["claude-desktop"].files]
    assert len(desktop) == 2 and any("Packages" in str(p) for p in desktop)
    mac = {c.key: c for c in cl.detect_clients(home, {}, "darwin")}
    assert not mac["claude-desktop"].installed  # no ~/Library/Application Support/Claude


def test_first_run_adds_everything_and_second_run_changes_nothing(tmp_path):
    home, env = _home(tmp_path)
    other = {"mcpServers": {"polyforge": {"command": "pf.exe"}}, "theme": "dark", "projects": {"x": {}}}
    _write(home / ".claude.json", other)
    code, out = _run(home, env)
    assert code == 0 and "add       mcpServers.cortel" in out
    data = _read(home / ".claude.json")
    assert list(data) == ["mcpServers", "theme", "projects"]  # key order kept
    assert list(data["mcpServers"]) == ["polyforge", "cortel"] and data["mcpServers"]["polyforge"] == {"command": "pf.exe"}
    entry = data["mcpServers"]["cortel"]
    assert entry["type"] == "stdio" and entry["args"] == ["-m", "cortel", "serve"]
    assert Path(entry["command"]) == Path(sys.executable).resolve()
    for p in (home / ".cursor" / "mcp.json", home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"):
        assert "type" not in _read(p)["mcpServers"]["cortel"]
    hooks = _read(home / ".claude" / "settings.json")["hooks"]
    assert hooks["Stop"][0]["hooks"][0]["command"].endswith("-m cortel hook-stop")
    assert hooks["SessionStart"][0]["hooks"][0]["command"].endswith("-m cortel hook-start")
    assert len(list((home / "backups").rglob("*"))) >= 1  # .claude.json existed, so it was backed up

    snapshot = {p: p.read_bytes() for p in home.rglob("*.json")}
    code, out = _run(home, env)
    assert code == 0 and "Nothing to change" in out
    assert {p: p.read_bytes() for p in home.rglob("*.json")} == snapshot


def test_legacy_engram_entries_are_replaced_and_env_carried_over(tmp_path):
    home, env = _home(tmp_path)
    _write(home / ".claude.json", {"mcpServers": {"engram": {
        "type": "stdio", "command": "py.exe", "args": ["-m", "engram", "serve"],
        "env": {"ENGRAM_VAULT": "C:\\v", "ENGRAM_DB": "C:\\m.db"}}}})
    _write(home / ".claude" / "settings.json", {"hooks": {"Stop": [
        {"hooks": [{"type": "command", "command": "\"C:/py.exe\" -m engram hook-stop", "timeout": 10}]},
        {"hooks": [{"type": "command", "command": "notify.exe"}]}]}, "model": "opus"})
    code, out = _run(home, env, selected=["claude-code"])
    assert code == 0 and "remove    mcpServers.engram" in out
    servers = _read(home / ".claude.json")["mcpServers"]
    assert list(servers) == ["cortel"] and servers["cortel"]["env"] == {"CORTEL_VAULT": "C:\\v", "CORTEL_DB": "C:\\m.db"}
    settings = _read(home / ".claude" / "settings.json")
    stop = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
    assert stop[0].endswith("-m cortel hook-stop") and stop[1] == "notify.exe" and settings["model"] == "opus"


def test_user_env_on_our_entry_is_kept_and_duplicate_hooks_removed(tmp_path):
    home, env = _home(tmp_path)
    entry = cl.server_entry([], {}, claude_code=True) | {"env": {"CORTEL_VAULT": "D:\\vault", "HTTPS_PROXY": "p"}}
    _write(home / ".claude.json", {"mcpServers": {"cortel": entry}})
    cmd = cl.hook_command("hook-stop", [])
    _write(home / ".claude" / "settings.json", {"hooks": {"Stop": [
        {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]},
        {"hooks": [{"type": "command", "command": "cortel hook-stop"}]}]}})
    code, out = _run(home, env, selected=["claude-code"], hook_events=["stop"])
    assert "unchanged mcpServers.cortel" in out and "remove    hooks.Stop" in out
    assert _read(home / ".claude.json")["mcpServers"]["cortel"]["env"]["HTTPS_PROXY"] == "p"
    assert len(_read(home / ".claude" / "settings.json")["hooks"]["Stop"]) == 1


def test_unparseable_config_is_reported_and_never_rewritten(tmp_path):
    home, env = _home(tmp_path)
    bad = home / ".cursor" / "mcp.json"
    _write(bad, '{"mcpServers": {"x": ')
    code, out = _run(home, env, selected=["cursor"])
    assert code == 1 and "ERROR" in out and bad.read_text(encoding="utf-8") == '{"mcpServers": {"x": '
    _write(bad, "[1, 2]")
    assert _run(home, env, selected=["cursor"])[0] == 1 and bad.read_text(encoding="utf-8") == "[1, 2]"


def test_dry_run_and_missing_confirmation_write_nothing(tmp_path):
    home, env = _home(tmp_path)
    code, out = _run(home, env, dry_run=True)
    assert code == 0 and "Dry run" in out and not list(home.rglob("*.json"))
    code, out = _run(home, env, yes=False)
    assert code == 1 and "nothing was written" in out and not list(home.rglob("*.json"))
    code = cl.run_init(None, [], "cortel", [], {}, False, False, False,
                          clients=cl.detect_clients(home, env, "win32"), backups=home / "b",
                          ask=lambda _: "n", out=lambda *_: None, interactive=True)
    assert code == 1 and not list(home.rglob("*.json"))


def test_apply_rereads_the_file_so_a_concurrent_write_survives(tmp_path):
    path = tmp_path / "claude.json"
    _write(path, {"mcpServers": {}})
    fp = cl.plan_file(cl.FilePlan("Claude Code", path, cl.edit_servers("cortel", cl.server_entry([], {}, True))))
    assert fp.dirty
    _write(path, {"mcpServers": {}, "numStartups": 42})  # the client rewrote it after we planned
    cl.apply_file(fp, tmp_path / "backups", "t")
    data = _read(path)
    assert data["numStartups"] == 42 and "cortel" in data["mcpServers"]


def test_explicit_vault_goes_to_env_for_the_server_and_flags_for_hooks(tmp_path):
    home, env = _home(tmp_path)
    vault = str(tmp_path / "my vault")
    _run(home, env, selected=["claude-code"], env={"CORTEL_VAULT": vault}, extra_args=["--vault", vault])
    assert _read(home / ".claude.json")["mcpServers"]["cortel"]["env"] == {"CORTEL_VAULT": vault}
    cmd = _read(home / ".claude" / "settings.json")["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert f'--vault "{vault}" hook-start' in cmd


def test_verify_talks_mcp_to_the_configured_server(tmp_path):
    entry = cl.server_entry([], {"CORTEL_VAULT": str(tmp_path / "v"), "CORTEL_DB": str(tmp_path / "m.db"),
                                 "CORTEL_EMBEDDER": "hash"}, claude_code=False)
    status = cl.verify_server(entry, timeout=60)
    assert status.startswith("ok:") and "search_index" in status


@pytest.mark.parametrize("command, sub", [
    ('"C:/x/python.exe" -m cortel hook-stop', "hook-stop"),
    ("cortel hook-start", "hook-start"),
    ("C:\\tools\\cortel.exe hook-stop", "hook-stop"),
    ('"C:/x/python.exe" -m engram --vault "D:/v" hook-stop', None),  # flags between: not ours to judge
])
def test_hook_detection(command, sub):
    m = cl._HOOK_CMD.search(command)
    assert (m.group(2) if m else None) == sub


# ------------------------------------------------------------------------------------------ Antigravity
def _antigravity_home(tmp_path, legacy=True):
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    if legacy:
        _write(home / ".gemini" / "antigravity" / "mcp_config.json", {"mcpServers": {
            "second-brain": {"command": "py.exe", "args": ["-m", "second_brain", "serve"],
                             "env": {"SECOND_BRAIN_VAULT": "C:\\v"}}}})
    return home


def test_antigravity_detection_needs_an_antigravity_folder_not_just_gemini_cli(tmp_path):
    home = tmp_path / "home"
    (home / ".gemini").mkdir(parents=True)
    _write(home / ".gemini" / "settings.json", {"mcpServers": {}})  # Gemini CLI only
    assert not {c.key: c for c in cl.detect_clients(home, {}, "linux")}["antigravity"].installed
    (home / ".gemini" / "antigravity-cli").mkdir()
    ag = {c.key: c for c in cl.detect_clients(home, {}, "darwin")}["antigravity"]
    assert ag.installed and [(p.relative_to(home).as_posix(), k) for p, k in ag.files] == [
        (".gemini/config/mcp_config.json", "mcp"), (".gemini/config/hooks.json", "antigravity-hooks")]
    ag = cl.antigravity_client(_antigravity_home(tmp_path / "b"))
    assert [p.parent.name for p, _ in ag.files] == ["config", "antigravity", "config"]  # legacy file only if present


def test_antigravity_init_registers_server_and_named_hooks_idempotently(tmp_path):
    home = _antigravity_home(tmp_path)
    config = home / ".gemini" / "config"
    _write(config / "mcp_config.json", '{\n    "mcpServers": {\n        "polyforge": {"command": "pf.exe",'
           ' "$typeName": "exa.x"}\n    }\n}\n')
    _write(config / "hooks.json", {"lint": {"PostToolUse": [{"matcher": "*", "hooks": [{"command": "lint.sh"}]}]},
                                   "old": {"Stop": [{"command": "cortel hook-stop"}, {"command": "notify.exe"}]}})
    code, out = _run(home, {}, selected=["antigravity"])
    assert code == 0 and "add       cortel.SessionStart" in out and "remove    old.Stop" in out
    mcp = _read(config / "mcp_config.json")
    assert mcp["mcpServers"]["polyforge"] == {"command": "pf.exe", "$typeName": "exa.x"}
    entry = mcp["mcpServers"]["cortel"]
    assert "type" not in entry and entry["args"] == ["-m", "cortel", "serve"]
    assert '    "mcpServers"' in (config / "mcp_config.json").read_text(encoding="utf-8")  # 4-space indent kept
    legacy = _read(home / ".gemini" / "antigravity" / "mcp_config.json")["mcpServers"]
    assert list(legacy) == ["cortel"] and legacy["cortel"]["env"] == {"CORTEL_VAULT": "C:\\v"}
    hooks = _read(config / "hooks.json")
    assert hooks["lint"]["PostToolUse"][0]["hooks"] == [{"command": "lint.sh"}]
    assert hooks["old"]["Stop"] == [{"command": "notify.exe"}]
    for event, sub in (("SessionStart", "hook-start"), ("Stop", "hook-stop")):
        (handler,) = hooks["cortel"][event]  # flat list of handlers, no matcher group
        assert handler["type"] == "command" and handler["timeout"] == 10 and handler["command"].endswith(f"-m cortel {sub}")

    snapshot = {p: p.read_bytes() for p in home.rglob("*.json")}
    code, out = _run(home, {}, selected=["antigravity"])
    assert code == 0 and "Nothing to change" in out
    assert {p: p.read_bytes() for p in home.rglob("*.json")} == snapshot


def test_antigravity_keeps_a_disabled_hook_disabled_and_respects_no_hooks(tmp_path):
    home = _antigravity_home(tmp_path, legacy=False)
    hooks_file = home / ".gemini" / "config" / "hooks.json"
    _write(hooks_file, {"cortel": {"enabled": False, "Stop": [{"type": "command", "command": "cortel hook-stop"}]}})
    _run(home, {}, selected=["antigravity"], hook_events=["stop"])
    ours = _read(hooks_file)["cortel"]
    assert ours["enabled"] is False and "SessionStart" not in ours and len(ours["Stop"]) == 1
    assert ours["Stop"][0]["command"].endswith("-m cortel hook-stop")
    before = hooks_file.read_bytes()
    code, out = _run(home, {}, selected=["antigravity"], hook_events=[])
    assert "hooks.json" not in out and hooks_file.read_bytes() == before


def test_antigravity_dry_run_writes_nothing_and_bad_hooks_file_is_left_alone(tmp_path):
    home = _antigravity_home(tmp_path, legacy=False)
    code, out = _run(home, {}, selected=["antigravity"], dry_run=True)
    assert code == 0 and "Dry run" in out and "(new file)" in out and not list(home.rglob("*.json"))
    bad = home / ".gemini" / "config" / "hooks.json"
    _write(bad, '{"cortel": []}')
    code, out = _run(home, {}, selected=["antigravity"])
    assert code == 1 and "ERROR" in out and bad.read_text(encoding="utf-8") == '{"cortel": []}'
    assert "cortel" in _read(home / ".gemini" / "config" / "mcp_config.json")["mcpServers"]  # the other file still went in


def test_two_same_named_files_of_one_client_get_separate_backups(tmp_path):
    home = _antigravity_home(tmp_path)  # config/ and the legacy antigravity/ file are both mcp_config.json
    _write(home / ".gemini" / "config" / "mcp_config.json", {"mcpServers": {"only-in-config": {"command": "x"}}})
    assert _run(home, {}, selected=["antigravity"], hook_events=[])[0] == 0
    backups = sorted((home / "backups" / "Antigravity").iterdir())
    assert len(backups) == 2
    assert sorted(sorted(_read(b)["mcpServers"]) for b in backups) == [["only-in-config"], ["second-brain"]]
