"""Low-overhead automation scheduler with individual toggles and manual execution."""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable

from automation.maintenance import MaintenanceRunner
from automation.watcher import VaultWatcher
from automation.weekly_review import WeeklyReviewGenerator
from memory.connections import ConnectionEngine
from memory.database import Database
from memory.indexer import VaultIndexer
from modules.analytics import AnalyticsModule
from modules.daily import DailyBrainModule

logger = logging.getLogger("second_brain.scheduler")


class AutomationScheduler:
    """Runs configurable daily, weekly, and maintenance automations without busy polling."""

    def __init__(
        self,
        *,
        db: Database,
        indexer: VaultIndexer,
        connections: ConnectionEngine,
        daily: DailyBrainModule,
        weekly: WeeklyReviewGenerator,
        analytics: AnalyticsModule,
        maintenance: MaintenanceRunner,
        watcher: VaultWatcher,
    ) -> None:
        self.db = db
        self.indexer = indexer
        self.connections = connections
        self.daily = daily
        self.weekly = weekly
        self.analytics = analytics
        self.maintenance = maintenance
        self.watcher = watcher

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run_markers: dict[str, str] = {}

    def get_toggles(self) -> dict[str, bool]:
        raw = self.db.get_setting("automations", {}) or {}
        return {
            "auto_index_on_change": bool(raw.get("auto_index_on_change", True)),
            "auto_daily_note": bool(raw.get("auto_daily_note", True)),
            "auto_weekly_review": bool(raw.get("auto_weekly_review", True)),
            "auto_connection_scan": bool(raw.get("auto_connection_scan", True)),
            "auto_snapshot": bool(raw.get("auto_snapshot", True)),
        }

    def update_toggles(self, updates: dict[str, bool]) -> dict[str, bool]:
        current = self.get_toggles()
        for k in current:
            if k in updates:
                current[k] = bool(updates[k])
        self.db.set_setting("automations", current)

        if current["auto_index_on_change"] and not self.watcher.is_running:
            self.watcher.start()
        elif not current["auto_index_on_change"] and self.watcher.is_running:
            self.watcher.stop()
        return current

    def start(self) -> None:
        toggles = self.get_toggles()
        if toggles["auto_index_on_change"]:
            self.watcher.start()

        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="second-brain-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.watcher.stop()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        # Initial brief delay so server startup stays snappy
        if self._stop_event.wait(3.0):
            return
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as exc:
                logger.warning("Scheduler tick error: %s", exc)
            if self._stop_event.wait(60.0):
                break

    def _tick(self) -> None:
        toggles = self.get_toggles()
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        iso_year, iso_week, iso_weekday = now.isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"

        if toggles["auto_daily_note"] and self._last_run_markers.get("daily_note") != today:
            self.run_job("daily_note", trigger_type="scheduled")
            self._last_run_markers["daily_note"] = today

        if toggles["auto_snapshot"] and self._last_run_markers.get("snapshot") != today:
            self.run_job("snapshot", trigger_type="scheduled")
            self._last_run_markers["snapshot"] = today

        if toggles["auto_connection_scan"] and self._last_run_markers.get("connection_scan") != today:
            self.run_job("connection_scan", trigger_type="scheduled")
            self._last_run_markers["connection_scan"] = today

        # Run weekly review automatically on Sundays or Mondays if not yet generated for the week
        if toggles["auto_weekly_review"] and iso_weekday in (1, 7) and self._last_run_markers.get("weekly_review") != week_key:
            self.run_job("weekly_review", trigger_type="scheduled")
            self._last_run_markers["weekly_review"] = week_key

    def run_job(self, job_name: str, trigger_type: str = "manual") -> dict[str, Any]:
        jobs: dict[str, Callable[[], dict[str, Any]]] = {
            "incremental_index": lambda: self.indexer.sync_incremental().to_dict(),
            "daily_note": lambda: self.daily.create_or_get_daily_note(),
            "weekly_review": lambda: self.weekly.generate(use_ai=(trigger_type == "manual"), save_report=True),
            "connection_scan": lambda: {
                "pending_count": len(self.connections.scan_and_generate_suggestions(max_suggestions=20))
            },
            "snapshot": lambda: self.analytics.record_snapshot(),
            "maintenance": lambda: self.maintenance.run(),
        }
        fn = jobs.get(job_name)
        if not fn:
            raise ValueError(f"Automatización desconocida: {job_name}")

        try:
            res = fn()
            self.db.log_automation(
                job_name=job_name,
                trigger_type=trigger_type,
                status="ok",
                summary=f"Ejecutado '{job_name}' ({trigger_type})",
                details=res if isinstance(res, dict) else {},
            )
            return {"ok": True, "job": job_name, "result": res}
        except Exception as exc:
            self.db.log_automation(
                job_name=job_name,
                trigger_type=trigger_type,
                status="error",
                summary=f"Error en '{job_name}': {exc}",
            )
            return {"ok": False, "job": job_name, "error": str(exc)}

    def get_status_and_logs(self, limit: int = 25) -> dict[str, Any]:
        with self.db.connection() as conn:
            logs = conn.execute(
                "SELECT id, job_name, trigger_type, status, summary, created_at FROM automation_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return {
            "toggles": self.get_toggles(),
            "watcher_running": self.watcher.is_running,
            "logs": [dict(r) for r in logs],
        }
