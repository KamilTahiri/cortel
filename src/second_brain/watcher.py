"""watchdog-based live sync of the vault into the SQLite index."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from second_brain.database import Database

log = logging.getLogger(__name__)


def _is_md(path: str | bytes) -> bool:
    p = Path(path.decode() if isinstance(path, bytes) else path)
    return p.suffix.lower() == ".md" and not any(part.startswith(".") for part in p.parts[-1:])


class _Handler(FileSystemEventHandler):
    """Debounces bursts of editor events per path.

    Index updates fire after `debounce` seconds; deletions wait `delete_grace` seconds so a
    delete+create pair (how some tools report a move) resolves into a cheap filepath update
    instead of a delete followed by a full re-embed.
    """

    def __init__(self, db: Database, debounce: float, delete_grace: float):
        self.db = db
        self.debounce = debounce
        self.delete_grace = delete_grace
        self._timers: dict[tuple[str, str], threading.Timer] = {}
        self._lock = threading.Lock()

    def _schedule(self, kind: str, path: str, delay: float, fn) -> None:
        key = (kind, path)
        with self._lock:
            old = self._timers.pop(key, None)
            if old:
                old.cancel()
            timer = threading.Timer(delay, self._run, args=(key, fn, path))
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _run(self, key, fn, path) -> None:
        with self._lock:
            self._timers.pop(key, None)
        try:
            fn(path)
        except Exception:  # never let the observer thread die
            log.exception("watcher failed to process %s", path)

    def _index(self, path: str) -> None:
        if Path(path).exists():
            self.db.index_file(Path(path))

    def _remove(self, path: str) -> None:
        self.db.remove_path(Path(path))

    def _resync(self, _path: str) -> None:
        self.db.sync_vault()

    def cancel_all(self) -> None:
        with self._lock:
            for t in self._timers.values():
                t.cancel()
            self._timers.clear()

    # ------------------------------------------------------------------ events

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory and _is_md(event.src_path):
            self._schedule("index", str(event.src_path), self.debounce, self._index)

    def on_modified(self, event: FileSystemEvent) -> None:
        self.on_created(event)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            self._schedule("resync", "*", self.delete_grace, self._resync)
        elif _is_md(event.src_path):
            self._schedule("remove", str(event.src_path), self.delete_grace, self._remove)

    def on_moved(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            self._schedule("resync", "*", self.debounce, self._resync)
            return
        src, dest = str(event.src_path), str(event.dest_path)
        if _is_md(dest):
            # index_file recognises a known id at a new path and only updates `filepath`.
            self._schedule("index", dest, self.debounce, self._index)
        if _is_md(src):
            self._schedule("remove", src, self.delete_grace, self._remove)


class VaultWatcher:
    def __init__(self, db: Database, debounce: float = 0.3, delete_grace: float = 1.0):
        self.db = db
        self.handler = _Handler(db, debounce, delete_grace)
        self.observer = Observer()

    def start(self) -> "VaultWatcher":
        self.db.vault_dir.mkdir(parents=True, exist_ok=True)
        self.observer.schedule(self.handler, str(self.db.vault_dir), recursive=True)
        self.observer.daemon = True
        self.observer.start()
        log.info("watching %s", self.db.vault_dir)
        return self

    def stop(self) -> None:
        self.handler.cancel_all()
        self.observer.stop()
        self.observer.join(timeout=5)

    def __enter__(self) -> "VaultWatcher":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
