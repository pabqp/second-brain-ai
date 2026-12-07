"""Debounced Obsidian vault filesystem watcher using watchdog."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from memory.vault_manager import FORBIDDEN_TOP_DIRS, VaultManager

logger = logging.getLogger("second_brain.watcher")


class _VaultEventHandler(FileSystemEventHandler):
    """Debounces file events and ignores .obsidian, .git, .trash, and temporary files."""

    def __init__(
        self,
        vault: VaultManager,
        on_upsert: Callable[[str], None],
        on_delete: Callable[[str], None],
        debounce_seconds: float = 1.5,
    ) -> None:
        super().__init__()
        self.vault = vault
        self.on_upsert = on_upsert
        self.on_delete = on_delete
        self.debounce_seconds = debounce_seconds
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def _should_ignore(self, abs_path: str) -> str | None:
        if not self.vault.is_configured():
            return None
        try:
            p = Path(abs_path).resolve()
            rel = p.relative_to(self.vault.vault_root)
        except Exception:
            return None
        parts = rel.parts
        if not parts or any(part.lower() in FORBIDDEN_TOP_DIRS for part in parts):
            return None
        name = p.name
        if name.startswith(".") or name.startswith("~") or name.endswith((".tmp", ".swp", ".bak")):
            return None
        if p.suffix.lower() not in {".md", ".markdown"}:
            return None
        return rel.as_posix()

    def _schedule(self, rel_path: str, action: str) -> None:
        with self._lock:
            existing = self._timers.pop(rel_path, None)
            if existing:
                existing.cancel()

            def _run() -> None:
                with self._lock:
                    self._timers.pop(rel_path, None)
                try:
                    if action == "delete":
                        self.on_delete(rel_path)
                    else:
                        self.on_upsert(rel_path)
                except Exception as exc:
                    logger.warning("Watcher error processing %s (%s): %s", rel_path, action, exc)

            timer = threading.Timer(self.debounce_seconds, _run)
            timer.daemon = True
            self._timers[rel_path] = timer
            timer.start()

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        rel = self._should_ignore(event.src_path)
        if rel:
            self._schedule(rel, "upsert")

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        rel = self._should_ignore(event.src_path)
        if rel:
            self._schedule(rel, "upsert")

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        rel = self._should_ignore(event.src_path)
        if rel:
            self._schedule(rel, "delete")

    def on_moved(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        src_rel = self._should_ignore(event.src_path)
        if src_rel:
            self._schedule(src_rel, "delete")
        dest = getattr(event, "dest_path", "")
        if dest:
            dst_rel = self._should_ignore(dest)
            if dst_rel:
                self._schedule(dst_rel, "upsert")

    def cancel_all(self) -> None:
        with self._lock:
            for t in self._timers.values():
                t.cancel()
            self._timers.clear()


class VaultWatcher:
    """Manages lifecycle of the watchdog observer on the Obsidian vault."""

    def __init__(
        self,
        vault: VaultManager,
        on_upsert: Callable[[str], None],
        on_delete: Callable[[str], None],
    ) -> None:
        self.vault = vault
        self.on_upsert = on_upsert
        self.on_delete = on_delete
        self._observer: Observer | None = None
        self._handler: _VaultEventHandler | None = None
        self._lock = threading.Lock()
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> bool:
        with self._lock:
            self.stop_unlocked()
            if not self.vault.is_configured():
                return False
            handler = _VaultEventHandler(self.vault, self.on_upsert, self.on_delete)
            observer = Observer()
            observer.schedule(handler, str(self.vault.vault_root), recursive=True)
            observer.daemon = True
            observer.start()
            self._handler = handler
            self._observer = observer
            self._running = True
            logger.info("VaultWatcher started on %s", self.vault.vault_root)
            return True

    def stop(self) -> None:
        with self._lock:
            self.stop_unlocked()

    def stop_unlocked(self) -> None:
        if self._handler:
            self._handler.cancel_all()
            self._handler = None
        if self._observer:
            try:
                self._observer.stop()
                self._observer.join(timeout=3.0)
            except Exception:
                pass
            self._observer = None
        self._running = False
