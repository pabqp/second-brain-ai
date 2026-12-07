"""Database, cache, and backup maintenance routines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from memory.database import Database, utc_now_iso


class MaintenanceRunner:
    """Performs safe local index integrity checks, cache cleanup, and backup pruning."""

    def __init__(self, db: Database, backups_dir: Path) -> None:
        self.db = db
        self.backups_dir = Path(backups_dir)

    def run(self, keep_backups: int = 120) -> dict[str, Any]:
        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM ai_cache WHERE expires_at != '' AND expires_at < ?",
                (now,),
            )
            expired_deleted = cur.rowcount

        with self.db.connection() as conn:
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]

        pruned_backups = 0
        if self.backups_dir.exists():
            files = sorted(
                (p for p in self.backups_dir.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[keep_backups:]:
                try:
                    old.unlink()
                    pruned_backups += 1
                except OSError:
                    pass

        return {
            "ok": integrity == "ok",
            "db_integrity": str(integrity),
            "expired_cache_removed": int(expired_deleted),
            "backups_pruned": pruned_backups,
        }
