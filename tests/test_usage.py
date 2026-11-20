import json

import pytest

from second_brain import cli, server
from second_brain.usage import logged, summarize, usage_path


def test_logged_appends_one_line_per_call(tmp_path):
    log_file = tmp_path / "usage.jsonl"

    @logged(lambda: log_file)
    def echo(text: str, times: int = 1) -> str:
        return text * times

    assert echo("ab", times=3) == "ababab"
    with pytest.raises(ZeroDivisionError):
        logged(lambda: log_file)(lambda x: x / 0)(1)

    lines = [json.loads(l) for l in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    ok = lines[0]
    assert set(ok) == {"timestamp", "tool", "duration_ms", "input_chars", "output_chars", "est_tokens"}
    assert ok["tool"] == "echo" and ok["timestamp"].endswith("Z")
    assert ok["input_chars"] == len('{"text":"ab","times":3}') and ok["output_chars"] == 6
    assert ok["est_tokens"] == (ok["input_chars"] + ok["output_chars"]) // 4
    assert "ZeroDivisionError" in lines[1]["error"]


def test_server_tools_log_to_usage_jsonl_next_to_db(brain, monkeypatch, capsys):
    monkeypatch.setattr(server, "_brain", brain)
    log_file = usage_path(brain.settings.db_path)
    assert log_file.parent == brain.settings.db_path.parent

    created = json.loads(server.write_memory("Usage test", "note", "p", "A summary.", "Body."))
    server.search_index("usage test")
    server.read_memory([created["id"]])
    server.traverse_graph(created["id"])
    server.supersede_memory(created["id"], "Usage test v2", "Newer.", "Body.")

    s = summarize(log_file)
    assert s["calls"] == 5
    assert set(s["tools"]) == {"write_memory", "search_index", "read_memory", "traverse_graph",
                               "supersede_memory"}
    assert s["est_tokens"] > 0

    monkeypatch.setenv("SECOND_BRAIN_DB", str(brain.settings.db_path))
    assert cli.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert "search_index" in out and "total" in out and "avg ms" in out
