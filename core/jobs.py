"""Durable SQLite-backed background job runner for long-running UI tasks."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from memory.database import Database, utc_now_iso

logger = logging.getLogger("second_brain.jobs")


class BackgroundJobManager:
    """Executes AI/web/ingest operations asynchronously so tab switches or reloads never lose work."""

    def __init__(
        self,
        db: Database,
        *,
        cancel_chat_cb: Callable[[str], bool] | None = None,
    ) -> None:
        self.db = db
        self._cancel_chat_cb = cancel_chat_cb
        self._lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cleanup_stale_running()

    def _cleanup_stale_running(self) -> None:
        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                UPDATE background_jobs
                SET status = 'error',
                    error = 'Proceso interrumpido por reinicio del servidor.',
                    updated_at = ?,
                    finished_at = ?
                WHERE status = 'running'
                """,
                (now, now),
            )

    @staticmethod
    def _row_to_dict(row: Any, *, include_result: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}

        out: dict[str, Any] = {
            "id": row["id"],
            "kind": row["kind"],
            "label": row["label"],
            "status": row["status"],
            "request_id": row["request_id"],
            "payload": payload,
            "error": row["error"],
            "acknowledged": bool(row["acknowledged"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }
        if include_result:
            try:
                out["result"] = json.loads(row["result_json"] or "{}")
            except Exception:
                out["result"] = {}
        return out

    def start_job(
        self,
        *,
        kind: str,
        label: str,
        fn: Callable[[Callable[[str], None], threading.Event], dict[str, Any]],
        request_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Registers a job in SQLite, launches a daemon worker, and returns immediately."""
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        payload_str = json.dumps(payload or {}, ensure_ascii=False)

        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO background_jobs (
                    id, kind, label, status, request_id, payload_json, result_json,
                    error, acknowledged, created_at, updated_at, finished_at
                )
                VALUES (?, ?, ?, 'running', ?, ?, '{}', '', 0, ?, ?, '')
                """,
                (job_id, kind, label, request_id, payload_str, now, now),
            )
            # Keep finished job history bounded
            conn.execute(
                """
                DELETE FROM background_jobs
                WHERE status != 'running'
                  AND id NOT IN (
                      SELECT id FROM background_jobs ORDER BY updated_at DESC LIMIT 80
                  )
                """
            )

        cancel_ev = threading.Event()

        def update_label(next_label: str) -> None:
            if cancel_ev.is_set():
                return
            try:
                with self.db.connection(write=True) as conn:
                    conn.execute(
                        "UPDATE background_jobs SET label = ?, updated_at = ? WHERE id = ? AND status = 'running'",
                        (next_label, utc_now_iso(), job_id),
                    )
            except Exception:
                pass

        def _worker() -> None:
            try:
                result = fn(update_label, cancel_ev) or {}
                done_at = utc_now_iso()
                with self.db.connection(write=True) as conn:
                    cur = conn.execute("SELECT status FROM background_jobs WHERE id = ?", (job_id,)).fetchone()
                    if cancel_ev.is_set() or (cur and cur["status"] == "cancelled") or result.get("cancelled"):
                        conn.execute(
                            """
                            UPDATE background_jobs
                            SET status = 'cancelled', acknowledged = 1, updated_at = ?, finished_at = ?
                            WHERE id = ?
                            """,
                            (done_at, done_at, job_id),
                        )
                    elif isinstance(result, dict) and result.get("ok") is False:
                        conn.execute(
                            """
                            UPDATE background_jobs
                            SET status = 'error', error = ?, result_json = ?, updated_at = ?, finished_at = ?
                            WHERE id = ?
                            """,
                            (
                                str(result.get("error") or "Error al ejecutar la tarea."),
                                json.dumps(result, ensure_ascii=False),
                                done_at,
                                done_at,
                                job_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE background_jobs
                            SET status = 'done', result_json = ?, updated_at = ?, finished_at = ?
                            WHERE id = ?
                            """,
                            (json.dumps(result, ensure_ascii=False), done_at, done_at, job_id),
                        )
            except Exception as exc:
                done_at = utc_now_iso()
                logger.warning("Background job %s (%s) failed: %s", job_id, kind, exc)
                try:
                    with self.db.connection(write=True) as conn:
                        if cancel_ev.is_set():
                            conn.execute(
                                """
                                UPDATE background_jobs
                                SET status = 'cancelled', acknowledged = 1, updated_at = ?, finished_at = ?
                                WHERE id = ?
                                """,
                                (done_at, done_at, job_id),
                            )
                        else:
                            conn.execute(
                                """
                                UPDATE background_jobs
                                SET status = 'error', error = ?, updated_at = ?, finished_at = ?
                                WHERE id = ?
                                """,
                                (str(exc), done_at, done_at, job_id),
                            )
                except Exception:
                    pass
            finally:
                with self._lock:
                    self._cancel_events.pop(job_id, None)
                    self._threads.pop(job_id, None)

        thread = threading.Thread(target=_worker, name=f"sb-{job_id}", daemon=True)
        with self._lock:
            self._cancel_events[job_id] = cancel_ev
            self._threads[job_id] = thread
        thread.start()

        created = self.get_job(job_id)
        return created or {"id": job_id, "kind": kind, "label": label, "status": "running"}

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM background_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row, include_result=True) if row else None

    def list_jobs(self, *, status: str | None = None, limit: int = 12) -> list[dict[str, Any]]:
        limit = max(1, min(50, int(limit)))
        with self.db.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM background_jobs WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM background_jobs ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_dict(r, include_result=False) for r in rows]

    def get_resume_summary(self, max_age_minutes: int = 20) -> list[dict[str, Any]]:
        """Fast lightweight list of running jobs + most recent unacknowledged finished job."""
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)).replace(microsecond=0).isoformat()
        with self.db.connection() as conn:
            running = conn.execute(
                """
                SELECT id, kind, label, status, request_id, payload_json, error, acknowledged, created_at, updated_at, finished_at
                FROM background_jobs
                WHERE status = 'running'
                ORDER BY updated_at DESC
                LIMIT 5
                """
            ).fetchall()
            recent_done = conn.execute(
                """
                SELECT id, kind, label, status, request_id, payload_json, error, acknowledged, created_at, updated_at, finished_at
                FROM background_jobs
                WHERE status IN ('done', 'error') AND acknowledged = 0 AND updated_at >= ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (cutoff,),
            ).fetchall()

        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in [*running, *recent_done]:
            jid = row["id"]
            if jid in seen:
                continue
            seen.add(jid)
            payload: dict[str, Any] = {}
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except Exception:
                payload = {}
            out.append(
                {
                    "id": jid,
                    "kind": row["kind"],
                    "label": row["label"],
                    "status": row["status"],
                    "error": row["error"],
                    "payload": payload,
                    "updated_at": row["updated_at"],
                    "finished_at": row["finished_at"],
                }
            )
        return out

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
        job = self.get_job(job_id)
        if not job:
            return None
        rid = str(job.get("request_id") or "").strip()
        if rid and self._cancel_chat_cb:
            self._cancel_chat_cb(rid)

        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                UPDATE background_jobs
                SET status = 'cancelled', acknowledged = 1, updated_at = ?, finished_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (now, now, job_id),
            )
        return self.get_job(job_id)

    def acknowledge_job(self, job_id: str) -> bool:
        with self.db.connection(write=True) as conn:
            cur = conn.execute(
                "UPDATE background_jobs SET acknowledged = 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), job_id),
            )
            return cur.rowcount > 0

    def shutdown(self, wait_timeout: float = 1.5) -> None:
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            threads = list(self._threads.values())
        for t in threads:
            if t.is_alive():
                t.join(timeout=wait_timeout)
