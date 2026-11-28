"""Soft length warnings (write/update/supersede/doctor) and the server's embedding warm-up."""

import json
import threading

from second_brain import server
from second_brain.cli import main
from second_brain.models import BODY_MAX_WORDS, SUMMARY_MAX_WORDS, length_warnings

LONG_SUMMARY = " ".join(["word"] * (SUMMARY_MAX_WORDS + 5))
LONG_BODY = " ".join(["body"] * (BODY_MAX_WORDS + 10))


class _NoWatcher:
    def __init__(self, db):
        pass

    def start(self):
        return self

    def stop(self):
        pass


def test_length_warnings_thresholds():
    assert length_warnings(" ".join(["w"] * SUMMARY_MAX_WORDS), " ".join(["b"] * BODY_MAX_WORDS)) == []
    w = length_warnings(LONG_SUMMARY, LONG_BODY)
    assert len(w) == 2 and w[0].startswith("summary is 40 words") and w[1].startswith("body is 410 words")
    assert length_warnings(None, None) == []


def test_write_and_supersede_warn_but_still_save(brain):
    res = brain.write_memory("Long", "note", "p", LONG_SUMMARY, LONG_BODY)
    assert res["status"] == "created"
    assert any(w.startswith("summary is") for w in res["warnings"])
    assert any(w.startswith("body is") for w in res["warnings"])
    assert brain.read_memory([res["id"]])[0]["summary"] == LONG_SUMMARY

    sup = brain.supersede_memory(res["id"], "Long v2", "Short summary.", LONG_BODY)
    assert sup["status"] == "superseded"
    assert any(w.startswith("body is") for w in sup["warnings"])
    assert not any(w.startswith("summary is") for w in sup["warnings"])

    ok = brain.write_memory("Short", "note", "p", "One crisp sentence.", "Small body.")
    assert "warnings" not in ok


def test_update_warns_only_for_the_field_it_changed(brain):
    mem = brain.write_memory("M", "note", "p", "Short.", LONG_BODY + " END")
    res = brain.update_memory(mem["id"], summary=LONG_SUMMARY)
    assert res["status"] == "updated"
    assert any(w.startswith("summary is") for w in res["warnings"])
    assert not any(w.startswith("body is") for w in res["warnings"])

    res = brain.update_memory(mem["id"], summary="Now short.")
    assert "warnings" not in res  # the long body was not touched

    res = brain.update_memory(mem["id"], old_text="END", new_text="THE END")
    assert any(w.startswith("body is") for w in res["warnings"])


def test_doctor_reports_length_warnings_without_failing(brain, settings, capsys):
    brain.write_memory("Long", "note", "p", LONG_SUMMARY, LONG_BODY)
    old = brain.write_memory("Old", "note", "p", LONG_SUMMARY, "b")
    brain.supersede_memory(old["id"], "New", "Short.", "b")  # superseded ones are not nagged
    brain.close()
    args = ["--vault", str(settings.vault_dir), "--db", str(settings.db_path), "doctor"]
    code = main([*args, "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["ok"] and report["issues"] == []
    assert sorted(w["kind"] for w in report["warnings"]) == ["long_body", "long_summary"]

    code = main(args)
    out = capsys.readouterr().out
    assert code == 0 and "doctor: no issues" in out and "2 warning(s) (advisory" in out


def test_server_warms_the_model_in_the_background_without_blocking_mcp(brain, monkeypatch):
    release, warmed = threading.Event(), threading.Event()
    seen = {}

    def slow_warm_up():
        assert release.wait(10)
        warmed.set()

    def fake_mcp_run(transport):
        seen["warm_done_when_mcp_started"] = warmed.is_set()
        release.set()
        assert warmed.wait(10)

    monkeypatch.setattr(server, "_brain", brain)
    monkeypatch.setattr(brain, "warm_up", slow_warm_up)
    monkeypatch.setattr(brain, "close", lambda: None)
    monkeypatch.setattr(server, "VaultWatcher", _NoWatcher)
    monkeypatch.setattr(server.mcp, "run", fake_mcp_run)
    server.run()
    assert seen["warm_done_when_mcp_started"] is False  # the handshake never waited on it


def test_warm_up_failure_is_logged_and_sync_still_runs(brain, monkeypatch, caplog):
    synced = threading.Event()
    real_sync = brain.sync

    def sync():
        out = real_sync()
        synced.set()
        return out

    def broken():
        raise RuntimeError("no model")

    monkeypatch.setattr(server, "_brain", brain)
    monkeypatch.setattr(brain, "sync", sync)
    monkeypatch.setattr(brain, "warm_up", broken)
    monkeypatch.setattr(brain, "close", lambda: None)
    monkeypatch.setattr(server, "VaultWatcher", _NoWatcher)
    monkeypatch.setattr(server.mcp, "run", lambda transport: synced.wait(10))
    server.run()
    assert synced.is_set()
    assert "embedding warm-up failed" in caplog.text


def test_shutdown_waits_for_the_startup_thread_before_closing(brain, monkeypatch):
    order = []

    def slow_warm_up():
        threading.Event().wait(0.5)
        order.append("warm-done")

    monkeypatch.setattr(server, "_brain", brain)
    monkeypatch.setattr(brain, "warm_up", slow_warm_up)
    monkeypatch.setattr(brain, "close", lambda: order.append("close"))
    monkeypatch.setattr(server, "VaultWatcher", _NoWatcher)
    monkeypatch.setattr(server.mcp, "run", lambda transport: None)  # client hangs up at once
    server.run()
    assert order == ["warm-done", "close"]


def test_brain_warm_up_runs_with_the_real_embedder(brain):
    brain.warm_up()  # must not raise with fastembed or the hash fallback


def test_warm_search_precomputes_the_baselines(brain):
    brain.write_memory("Warm", "note", "p", "Baseline cache.", "Body.")
    brain.db._baselines = None
    brain.warm_search()
    if brain.db.min_margin is not None:  # only models with a margin gate use baselines
        assert brain.db._baselines is not None
