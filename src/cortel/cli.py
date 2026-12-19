"""Cortel command line: `cortel [serve|rebuild|sync|stats|search|doctor|ui|app|install-shortcut|init|rename-project|hook-stop|hook-start|ingest|ingest-list|ingest-remove]`."""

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

from cortel.config import Settings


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
    from cortel.brain import Brain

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
        library = brain.library.rebuild()
    finally:
        brain.close()
    return {**stats, "indexed": counts["indexed"], "skipped": counts["skipped"], "library": library,
            "seconds": round(time.perf_counter() - start, 2)}


def _expand_sources(sources: list[str]) -> list[str]:
    from cortel.extract import KINDS
    from cortel.library import is_url

    out = []
    for src in sources:
        p = Path(src).expanduser()
        if not is_url(src) and p.is_dir():
            out += sorted(str(f) for f in p.rglob("*") if f.is_file() and f.suffix.lower() in KINDS
                          and not any(part.startswith(".") for part in f.relative_to(p).parts))
        else:
            out.append(src)
    return out


def _rename_project(settings: Settings, args) -> int:
    from cortel.models import project_key
    from cortel.rename import RenameError, apply_rename, format_plan, plan_rename

    try:
        plan = plan_rename(settings.vault_dir, args.old_name, args.new_name, merge=args.merge)
    except RenameError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    docs = 0
    if settings.db_path.is_file():
        try:
            conn = sqlite3.connect(settings.db_path.resolve().as_uri() + "?mode=ro", uri=True)
            docs = sum(1 for (p,) in conn.execute("SELECT project FROM docs") if project_key(p) == project_key(plan.old))
            conn.close()
        except sqlite3.Error:
            pass
    print(format_plan(plan, docs))
    if args.dry_run:
        print("\nDry run: nothing was changed.")
        return 0
    done = apply_rename(plan)
    from cortel.brain import Brain

    brain = Brain(settings)
    try:
        synced = brain.sync()
    finally:
        brain.close()
    print(f"\ndone: {done['moved']} moved, {done['rewritten_in_place']} rewritten in place, "
          f"{done['folders_removed']} empty folder(s) removed; index synced {synced}")
    print("Running MCP servers pick the change up through their file watcher; reload an open `cortel ui` or "
          "`cortel app` window (F5) to refresh its filters.")
    return 0


def _ingest(brain, args) -> int:
    sources = _expand_sources(args.sources)
    if args.title and len(sources) > 1:
        print("error: --title needs exactly one document", file=sys.stderr)
        return 2
    failed = 0
    for src in sources:
        start = time.perf_counter()
        try:
            res = brain.library.ingest(src, args.project, title=args.title)
        except Exception as exc:  # report and continue with the next document
            print(f"error: {src}: {exc}", file=sys.stderr)
            failed += 1
            continue
        res["seconds"] = round(time.perf_counter() - start, 2)
        print(json.dumps(res, ensure_ascii=False))
    if not sources:
        print("error: no supported documents found", file=sys.stderr)
    return 1 if failed or not sources else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cortel", description=__doc__)
    parser.add_argument("--vault", help="vault directory (overrides CORTEL_VAULT)")
    parser.add_argument("--db", help="SQLite path (overrides CORTEL_DB)")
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
    p_search.add_argument("--library", action="store_true", help="search the reference library instead")
    p_ing = sub.add_parser("ingest", help="add PDFs, web pages, Markdown or text files to the reference library")
    p_ing.add_argument("sources", nargs="+", help="files, folders (searched recursively) or http(s) URLs")
    p_ing.add_argument("--project", required=True)
    p_ing.add_argument("--title", help="title for a single document (default: from the document)")
    p_il = sub.add_parser("ingest-list", help="list reference library documents")
    p_il.add_argument("--project")
    p_il.add_argument("--json", action="store_true")
    p_ir = sub.add_parser("ingest-remove", help="remove documents from the reference library")
    p_ir.add_argument("ids", nargs="+", help="document ids (doc_xxxxxxxx)")
    p_doc = sub.add_parser("doctor", help="read-only health check of vault and index (exit 1 on issues)")
    p_doc.add_argument("--repo", help="check active memories' source_ref paths/SHAs against this repository")
    p_doc.add_argument("--project", help="project whose source_refs --repo checks (default: repo folder name)")
    p_doc.add_argument("--fix", action="store_true",
                       help="apply strictly safe fixes: lower-case status/type, sync the derived index")
    p_doc.add_argument("--json", action="store_true", help="machine-readable output")
    p_ui = sub.add_parser("ui", help="local read-only web dashboard on 127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8765, help="port (a free one is used if it is taken)")
    p_ui.add_argument("--no-browser", action="store_true", help="only print the URL")
    p_app = sub.add_parser("app", help="the read-only dashboard in a native window (needs the [desktop] extra)")
    p_app.add_argument("--debug", action="store_true", help="enable the WebView2 developer tools")
    p_sc = sub.add_parser("install-shortcut", help="Windows Start Menu/Desktop shortcut that opens `app` (no console)")
    p_sc.add_argument("--desktop", action="store_true", help="create the Desktop shortcut")
    p_sc.add_argument("--start-menu", action="store_true", help="create the Start Menu shortcut")
    sub.add_parser("hook-stop", help="opt-in Stop hook for Claude Code or Antigravity (reads the hook JSON on stdin)")
    p_init = sub.add_parser("init", help="register the cortel MCP server (and the agent hooks) in your MCP clients")
    p_init.add_argument("--client", action="append", choices=["claude-code", "claude-desktop", "cursor", "windsurf", "antigravity", "all"],
                        help="client to set up (repeatable; default: every installed one)")
    p_init.add_argument("--hooks", default="stop,start",
                        help="hooks to add (Claude Code, Antigravity): comma list of stop,start (default: both)")
    p_init.add_argument("--no-hooks", action="store_true", help="do not add any hooks")
    p_init.add_argument("--name", default="cortel", help="MCP server name in the configs (default: cortel)")
    p_init.add_argument("--dry-run", action="store_true", help="show the plan, write nothing")
    p_init.add_argument("--yes", "-y", action="store_true", help="apply without asking")
    p_init.add_argument("--verify", action="store_true", help="start the server once and check it answers MCP")
    p_rn = sub.add_parser("rename-project", help="rename a vault project: frontmatter, folder and index")
    p_rn.add_argument("old_name")
    p_rn.add_argument("new_name")
    p_rn.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    p_rn.add_argument("--merge", action="store_true", help="merge into NEW even if it already has memories")
    p_hs = sub.add_parser("hook-start", help="opt-in SessionStart hook for Claude Code or Antigravity: a short project brief")
    p_hs.add_argument("--max-tokens", type=int, default=250, help="upper bound for the brief (default 250)")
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
            os.environ["CORTEL_VAULT"] = str(settings.vault_dir)
        if args.db:
            os.environ["CORTEL_DB"] = str(settings.db_path)
        from cortel.server import run

        run()
        return 0

    if command == "stats" and not args.index:
        from cortel.usage import format_summary, summarize, usage_path

        summary = summarize(usage_path(settings.db_path))
        print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
        return 0

    if command == "hook-stop":
        from cortel.hooks import run_stop_hook

        return run_stop_hook(settings.db_path.parent / ".hook_state")

    if command == "init":
        from cortel.clients import run_init
        from cortel.config import env as config_env

        events = [] if args.no_hooks else [e.strip() for e in args.hooks.split(",") if e.strip()]
        bad = [e for e in events if e not in ("stop", "start")]
        if bad:
            print(f"error: unknown hook(s) {bad}: use stop, start", file=sys.stderr)
            return 2
        clients = None if not args.client or "all" in args.client else args.client
        # Pin the vault/db only when they were chosen explicitly (flag or env var); otherwise the server
        # resolves the same defaults as this command does.
        pinned = {k: str(v) for k, v, flag in (("CORTEL_VAULT", settings.vault_dir, args.vault or config_env("VAULT")),
                                                ("CORTEL_DB", settings.db_path, args.db or config_env("DB"))) if flag}
        extra = [x for k, flag in (("CORTEL_VAULT", "--vault"), ("CORTEL_DB", "--db")) if k in pinned
                 for x in (flag, pinned[k])]
        return run_init(clients, events, args.name, extra, pinned, args.dry_run, args.yes, args.verify)

    if command == "rename-project":
        return _rename_project(settings, args)

    if command == "hook-start":
        from cortel.hooks import run_start_hook

        return run_start_hook(settings.db_path, max_tokens=args.max_tokens,
                              state_dir=settings.db_path.parent / ".hook_state")

    if command == "ui":
        from cortel.ui import serve

        serve(settings, port=args.port, open_browser=not args.no_browser)
        return 0

    if command == "app":
        from cortel.desktop import report, run as run_app

        try:
            return run_app(settings, debug=args.debug)
        except Exception as exc:  # under pythonw.exe a traceback would vanish: show it
            logging.getLogger(__name__).exception("desktop app failed")
            report(f"Cortel could not start: {type(exc).__name__}: {exc}")
            return 1

    if command == "install-shortcut":
        from cortel.desktop import install_shortcuts, shortcut_unsupported_message

        if sys.platform != "win32":
            print(shortcut_unsupported_message())
            return 0

        extra = [x for flag, val in (("--vault", args.vault), ("--db", args.db)) if val
                 for x in (flag, str(Path(val).expanduser().resolve()))]
        for path in install_shortcuts(args.desktop, args.start_menu, extra):
            print(f"created {path}")
        return 0

    if command == "doctor":
        from cortel.doctor import format_report, run as run_doctor

        report = run_doctor(settings, repo=Path(args.repo).expanduser() if args.repo else None,
                            project=args.project, apply_fixes=args.fix)
        print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else format_report(report))
        return 0 if report["ok"] else 1

    if command == "rebuild":
        print(json.dumps(rebuild(settings), indent=2))
        return 0

    from cortel.brain import Brain

    brain = Brain(settings)
    try:
        if command == "sync":
            print(json.dumps(brain.sync(), indent=2))
        elif command == "stats":
            from cortel.usage import format_summary, summarize, usage_path

            summary = summarize(usage_path(settings.db_path))
            print(format_summary(summary))
            print(json.dumps(brain.db.stats(), indent=2))
        elif command == "search":
            if args.library:
                res = brain.library.search(args.query, args.project, args.limit)
            else:
                brain.sync()
                res = brain.search_index(args.query, args.project, args.history, args.limit)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif command == "ingest":
            return _ingest(brain, args)
        elif command == "ingest-list":
            docs = brain.library.list(args.project)
            if args.json:
                print(json.dumps(docs, indent=2, ensure_ascii=False))
            elif not docs:
                print("library is empty" + (f" for project {args.project!r}" if args.project else ""))
            for d in ([] if args.json else docs):
                print(f"{d['id']}  [{d['project']}] {d['title']}  ({d['kind']}, {d['chunks']} chunks)\n"
                      f"    {d['source']}")
        elif command == "ingest-remove":
            failed = 0
            for doc_id in args.ids:
                try:
                    print(json.dumps(brain.library.remove(doc_id), ensure_ascii=False))
                except ValueError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    failed += 1
            return 1 if failed else 0
    finally:
        brain.close()
    return 0


def app_main() -> int:
    """`cortel-app` (a windowless gui-script): `cortel [--vault ...] [--db ...] app`."""
    return main([*sys.argv[1:], "app"])
