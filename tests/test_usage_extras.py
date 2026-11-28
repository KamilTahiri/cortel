"""usage.jsonl extras: query hash + result_count for searches, not_found_count for read_memory."""

import json

from second_brain import cli, server
from second_brain.usage import format_summary, logged, query_hash, summarize, usage_path


def test_search_and_read_log_hash_counts_and_stats_surface_them(brain, monkeypatch, capsys):
    monkeypatch.setattr(server, "_brain", brain)
    log_file = usage_path(brain.settings.db_path)
    created = json.loads(server.write_memory("Hash test", "note", "p", "A summary.", "Body."))

    server.search_index("Hash   TEST")  # same normalised query twice -> one repeat
    server.search_index("hash test")
    server.search_index("zz qq xx nothing here 98765", project="p")
    server.search_index("anything", project="no-such-project")  # hint dict: 0 results
    server.read_memory([created["id"], "note_000000"])

    lines = [json.loads(l) for l in log_file.read_text(encoding="utf-8").splitlines()]
    searches = [l for l in lines if l["tool"] == "search_index"]
    assert all(len(l["query_hash"]) == 8 and "query" not in l for l in searches)
    assert searches[0]["query_hash"] == searches[1]["query_hash"] == query_hash("hash test")
    assert searches[0]["result_count"] >= 1 and searches[3]["result_count"] == 0
    read = next(l for l in lines if l["tool"] == "read_memory")
    assert read["not_found_count"] == 1
    assert "result_count" not in next(l for l in lines if l["tool"] == "write_memory")

    t = summarize(log_file)["tools"]
    assert t["search_index"]["counted"] == 4 and t["search_index"]["repeats"] == 1
    assert t["search_index"]["empty"] >= 1 and t["read_memory"]["not_found"] == 1

    monkeypatch.setenv("SECOND_BRAIN_DB", str(brain.settings.db_path))
    assert cli.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert "logged searches empty" in out and "1 repeated within 10 min" in out
    assert "read_memory: 1 requested id(s) not found" in out


def test_extras_failure_never_breaks_the_call_or_the_line(tmp_path):
    log_file = tmp_path / "usage.jsonl"

    def boom(call, result):
        raise RuntimeError("bad extras")

    @logged(lambda: log_file, extras=boom)
    def echo(text: str) -> str:
        return text

    assert echo("x") == "x"
    line = json.loads(log_file.read_text(encoding="utf-8"))
    assert line["tool"] == "echo" and "error" not in line


def test_repeat_window_and_old_lines(tmp_path):
    log_file = tmp_path / "usage.jsonl"

    def line(ts, **extra):
        return json.dumps({"timestamp": ts, "tool": "search_index", "duration_ms": 1.0, "input_chars": 10,
                           "output_chars": 2, "est_tokens": 3, **extra})

    log_file.write_text("\n".join([
        line("2026-11-20T18:30:00.000Z"),  # pre-0.4.1 line: no extras
        line("2026-11-28T10:00:00.000Z", query_hash="aaaaaaaa", result_count=0),
        line("2026-11-28T10:05:00.000Z", query_hash="aaaaaaaa", result_count=0),  # repeat
        line("2026-11-28T11:00:00.000Z", query_hash="aaaaaaaa", result_count=2),  # > 10 min later
    ]) + "\n", encoding="utf-8")
    t = summarize(log_file)["tools"]["search_index"]
    assert (t["calls"], t["counted"], t["empty"], t["repeats"]) == (4, 3, 2, 1)

    old_only = tmp_path / "old.jsonl"
    old_only.write_text(line("2026-11-20T18:30:00.000Z") + "\n", encoding="utf-8")
    s = summarize(old_only)
    assert "counted" not in s["tools"]["search_index"] and "logged searches" not in format_summary(s)
