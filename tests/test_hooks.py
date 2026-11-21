"""Opt-in Stop hook: fires once, only after substantial editing sessions without a save."""

import io
import json

from second_brain.hooks import MIN_TOOL_CALLS, decide, run_stop_hook


def _transcript(tmp_path, tools, name="t.jsonl"):
    path = tmp_path / name
    lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
    for tool in tools:
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "x"}, {"type": "tool_use", "id": "1", "name": tool, "input": {}}]}}))
    lines.append("{not json with \"tool_use\"")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _payload(path, session="s1", active=False):
    return {"session_id": session, "transcript_path": str(path), "stop_hook_active": active}


def test_nudges_once_after_a_substantial_session(tmp_path):
    t = _transcript(tmp_path, ["Read"] * MIN_TOOL_CALLS + ["Edit"])
    state = tmp_path / "state"
    first = decide(_payload(t), state)
    assert first["decision"] == "block" and "write_memory" in first["reason"]
    assert decide(_payload(t), state) is None  # never twice in one session
    assert decide(_payload(t, session="s2"), state)["decision"] == "block"


def test_stays_silent_when_it_should(tmp_path):
    state = tmp_path / "state"
    many_reads = _transcript(tmp_path, ["Read"] * 60, "a.jsonl")
    short = _transcript(tmp_path, ["Edit"] * 5, "b.jsonl")
    saved = _transcript(tmp_path, ["Edit"] * 40 + ["mcp__second-brain__write_memory"], "c.jsonl")
    superseded = _transcript(tmp_path, ["Edit"] * 40 + ["mcp__second-brain__supersede_memory"], "d.jsonl")
    busy = _transcript(tmp_path, ["Edit"] * 40, "e.jsonl")
    assert decide(_payload(many_reads), state) is None  # Q&A / exploration only
    assert decide(_payload(short), state) is None  # trivial chat
    assert decide(_payload(saved, "x"), state) is None
    assert decide(_payload(superseded, "y"), state) is None
    assert decide(_payload(busy, "z", active=True), state) is None  # already continuing: no loop
    assert decide({"session_id": "q", "transcript_path": str(tmp_path / "missing.jsonl")}, state) is None
    assert decide({"session_id": "../../evil", "transcript_path": ""}, state) is None


def test_cli_entry_never_fails(tmp_path):
    out = io.StringIO()
    assert run_stop_hook(tmp_path, io.StringIO("not json"), out) == 0 and out.getvalue() == ""
    t = _transcript(tmp_path, ["Edit"] * MIN_TOOL_CALLS)
    assert run_stop_hook(tmp_path, io.StringIO(json.dumps(_payload(t))), out) == 0
    assert json.loads(out.getvalue())["decision"] == "block"


def test_cli_prints_unicode_on_a_cp1252_console(tmp_path):
    import os
    import subprocess
    import sys

    from second_brain.brain import Brain
    from second_brain.config import Settings
    from second_brain.embeddings import HashEmbedder

    s = Settings(vault_dir=tmp_path / "vault", db_path=tmp_path / "m.db")
    b = Brain(s, embedder=HashEmbedder())
    b.write_memory("Arrow memory", "note", "p", "Old → new, café ✓.", "Body.")
    b.close()
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "SECOND_BRAIN_EMBEDDER": "hash"}
    out = subprocess.run([sys.executable, "-m", "second_brain", "--vault", str(s.vault_dir), "--db", str(s.db_path),
                          "search", "Arrow memory"], capture_output=True, env=env)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    assert "→" in out.stdout.decode("utf-8")
