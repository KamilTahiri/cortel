"""Objective per-call usage log (`usage.jsonl`, next to memory.db) and its summary."""

from __future__ import annotations

import functools
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)
_write_lock = threading.Lock()


def usage_path(db_path: Path) -> Path:
    return Path(db_path).with_name("usage.jsonl")


def _chars(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))


def record(path: Path, tool: str, duration_ms: float, input_chars: int, output_chars: int,
           error: str | None = None) -> dict:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "tool": tool,
        "duration_ms": round(duration_ms, 1),
        "input_chars": input_chars,
        "output_chars": output_chars,
        "est_tokens": (input_chars + output_chars) // 4,
    }
    if error:
        entry["error"] = error
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock, open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:  # logging must never break a tool call
        log.warning("could not append to %s", path, exc_info=True)
    return entry


def logged(path_fn: Callable[[], Path]) -> Callable:
    """Decorator: time a tool call and append one usage line, keeping the signature intact."""

    def decorate(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            input_chars = _chars({**dict(zip(fn.__code__.co_varnames, args)), **kwargs})
            start = time.perf_counter()
            result, error = None, None
            try:
                result = fn(*args, **kwargs)
                return result
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                record(path_fn(), fn.__name__, (time.perf_counter() - start) * 1000,
                       input_chars, _chars(result if error is None else error), error)

        return wrapper

    return decorate


def summarize(path: Path) -> dict:
    tools: dict[str, dict] = {}
    total_tokens = calls = bad = 0
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                t = tools.setdefault(e["tool"], {"calls": 0, "errors": 0, "_ms": 0.0, "est_tokens": 0})
                t["calls"] += 1
                t["errors"] += 1 if e.get("error") else 0
                t["_ms"] += float(e["duration_ms"])
                t["est_tokens"] += int(e["est_tokens"])
            except (ValueError, KeyError, TypeError):
                bad += 1
                continue
    for t in tools.values():
        t["avg_ms"] = round(t.pop("_ms") / t["calls"], 1)
        calls += t["calls"]
        total_tokens += t["est_tokens"]
    out = {"file": str(path), "calls": calls, "est_tokens": total_tokens,
           "tools": dict(sorted(tools.items(), key=lambda kv: -kv[1]["calls"]))}
    if bad:
        out["unreadable_lines"] = bad
    return out


def format_summary(s: dict) -> str:
    if not s["calls"]:
        return f"No tool calls logged yet ({s['file']})."
    lines = [f"{'tool':<18}{'calls':>7}{'errors':>8}{'avg ms':>9}{'est tokens':>12}"]
    for name, t in s["tools"].items():
        lines.append(f"{name:<18}{t['calls']:>7}{t['errors']:>8}{t['avg_ms']:>9}{t['est_tokens']:>12}")
    lines.append(f"{'total':<18}{s['calls']:>7}{'':>8}{'':>9}{s['est_tokens']:>12}")
    if s.get("unreadable_lines"):
        lines.append(f"({s['unreadable_lines']} unreadable lines skipped)")
    return "\n".join(lines)
