"""Command line: `python -m second_brain [serve|rebuild|sync|stats|search|doctor|ui|hook-stop]`."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path

from second_brain.config import Settings


def _settings(args: argparse.Namespace) -> Settings:
    s = Settings.from_env()
    if getattr(args, "vault", None):
        s = dataclasses.replace(s, vault_dir=Path(args.vault).expanduser().resolve())
    if getattr(args, "db", None):
        s = dataclasses.replace(s, db_path=Path(args.db).expanduser().resolve())
    return s


def delete_db_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)


def rebuild(settings: Settings, embedder=None) -> dict:
    """Clear and repopulate the index from the Markdown vault in one transaction inside the
    existing memory.db, so it works while MCP servers have the file open (Windows can't
    delete an open file). Only an unreadable/corrupt database file is deleted and recreated."""
    from second_brain.brain import Brain

    start = time.perf_counter()
    try:
        brain = Brain(settings, embedder=embedder)
    except sqlite3.DatabaseError:
        logging.getLogger(__name__).warning("index is unreadable; recreating %s", settings.db_path)
        delete_db_files(settings.db_path)
        brain = Brain(settings, embedder=embedder)
    try:
        counts = brain.db.rebuild()
        stats = brain.db.stats()
    finally:
        brain.close()
    return {**stats, "indexed": counts["indexed"], "skipped": counts["skipped"],
            "seconds": round(time.perf_counter() - start, 2)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="second_brain", description=__doc__)
    parser.add_argument("--vault", help="vault directory (overrides SECOND_BRAIN_VAULT)")
    parser.add_argument("--db", help="SQLite path (overrides SECOND_BRAIN_DB)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    sub.add_parser("rebuild", help="clear and rebuild the index from the vault (safe while servers run)")
    sub.add_parser("sync", help="incrementally reconcile the index with the vault")
    p_stats = sub.add_parser("stats", help="summarize MCP tool usage from usage.jsonl")
    p_stats.add_argument("--json", action="store_true", help="machine-readable output")
    p_stats.add_argument("--index", action="store_true", help="also print index statistics")
    p_search = sub.add_parser("search", help="debug: run search_index from the terminal")
    p_search.add_argument("query")
    p_search.add_argument("--project")
    p_search.add_argument("--history", action="store_true")
    p_search.add_argument("--limit", type=int, default=8)
    p_doc = sub.add_parser("doctor", help="read-only health check of vault and index (exit 1 on issues)")
    p_doc.add_argument("--repo", help="check active memories' source_ref paths/SHAs against this repository")
    p_doc.add_argument("--project", help="project whose source_refs --repo checks (default: repo folder name)")
    p_doc.add_argument("--fix", action="store_true",
                       help="apply strictly safe fixes: lower-case status/type, sync the derived index")
    p_doc.add_argument("--json", action="store_true", help="machine-readable output")
    p_ui = sub.add_parser("ui", help="local read-only web dashboard on 127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8765, help="port (a free one is used if it is taken)")
    p_ui.add_argument("--no-browser", action="store_true", help="only print the URL")
    sub.add_parser("hook-stop", help="opt-in Claude Code Stop hook (reads the hook JSON on stdin)")
    args = parser.parse_args(argv)

    logging.basicConfig(stream=sys.stderr, level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    command = args.command or "serve"
    settings = _settings(args)
    if command != "serve":  # the MCP stdio transport manages its own streams
        for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")

    if command == "serve":
        if args.vault:
            os.environ["SECOND_BRAIN_VAULT"] = str(settings.vault_dir)
        if args.db:
            os.environ["SECOND_BRAIN_DB"] = str(settings.db_path)
        from second_brain.server import run

        run()
        return 0

    if command == "stats" and not args.index:
        from second_brain.usage import format_summary, summarize, usage_path

        summary = summarize(usage_path(settings.db_path))
        print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
        return 0

    if command == "hook-stop":
        from second_brain.hooks import run_stop_hook

        return run_stop_hook(settings.db_path.parent / ".hook_state")

    if command == "ui":
        from second_brain.ui import serve

        serve(settings, port=args.port, open_browser=not args.no_browser)
        return 0

    if command == "doctor":
        from second_brain.doctor import format_report, run as run_doctor

        report = run_doctor(settings, repo=Path(args.repo).expanduser() if args.repo else None,
                            project=args.project, apply_fixes=args.fix)
        print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else format_report(report))
        return 0 if report["ok"] else 1

    if command == "rebuild":
        print(json.dumps(rebuild(settings), indent=2))
        return 0

    from second_brain.brain import Brain

    brain = Brain(settings)
    try:
        if command == "sync":
            print(json.dumps(brain.sync(), indent=2))
        elif command == "stats":
            from second_brain.usage import format_summary, summarize, usage_path

            summary = summarize(usage_path(settings.db_path))
            print(format_summary(summary))
            print(json.dumps(brain.db.stats(), indent=2))
        elif command == "search":
            brain.sync()
            res = brain.search_index(args.query, args.project, args.history, args.limit)
            print(json.dumps(res, indent=2, ensure_ascii=False))
    finally:
        brain.close()
    return 0
