"""Knowledge Analytics (Module 12): 100% real metrics calculated from SQLite & Obsidian."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from memory.connections import ConnectionEngine
from memory.database import Database, utc_now_iso


class AnalyticsModule:
    """Computes real vault metrics, distributions, and historical snapshots."""

    def __init__(self, db: Database, connections: ConnectionEngine) -> None:
        self.db = db
        self.connections = connections
        self._cache: tuple[tuple[Any, ...], dict[str, Any]] | None = None

    def get_dashboard_and_analytics(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        week_ago = (now - timedelta(days=7)).replace(microsecond=0).isoformat()
        day_key = now.strftime("%Y-%m-%d")

        with self.db.connection() as conn:
            sig_row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM notes) AS n_cnt,
                    (SELECT COALESCE(MAX(indexed_at), '') FROM notes) AS n_idx,
                    (SELECT COUNT(*) FROM links) AS l_cnt,
                    (SELECT COUNT(*) FROM tasks) AS t_cnt,
                    (SELECT COUNT(*) FROM suggestions WHERE status = 'pending') AS s_cnt,
                    (SELECT COUNT(*) FROM pending_confirmations WHERE status = 'pending') AS c_cnt,
                    (SELECT COUNT(*) FROM ai_relations) AS a_cnt,
                    (SELECT COUNT(*) FROM vault_snapshots) AS v_cnt
                """
            ).fetchone()
            sig = (day_key, tuple(sig_row))
            if self._cache and self._cache[0] == sig:
                return self._cache[1]

            core_counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_notes,
                    COALESCE(SUM(word_count), 0) AS total_words,
                    COALESCE(SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END), 0) AS new_7d,
                    COALESCE(SUM(CASE WHEN updated_at >= ? THEN 1 ELSE 0 END), 0) AS mod_7d,
                    COALESCE(SUM(CASE WHEN category = 'inbox' THEN 1 ELSE 0 END), 0) AS inbox_count,
                    COALESCE(SUM(CASE WHEN LOWER(folder) LIKE '90_ai/drafts%' OR LOWER(folder) LIKE 'borradores%' THEN 1 ELSE 0 END), 0) AS drafts_count,
                    COALESCE(SUM(CASE WHEN status = 'processed' OR category = 'knowledge' THEN 1 ELSE 0 END), 0) AS processed_notes
                FROM notes
                """,
                (week_ago, week_ago),
            ).fetchone()

            aux_counts = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM links WHERE target_path IS NOT NULL) AS total_links,
                    (SELECT COUNT(*) FROM links WHERE target_path IS NULL) AS unresolved_links,
                    (SELECT COUNT(*) FROM projects WHERE LOWER(status) = 'active') AS active_projects,
                    (SELECT COUNT(*) FROM tasks WHERE completed = 0) AS pending_tasks,
                    (SELECT COUNT(*) FROM tasks WHERE completed = 1) AS completed_tasks,
                    (SELECT COUNT(*) FROM suggestions WHERE status = 'pending') AS pending_suggestions,
                    (SELECT COUNT(*) FROM pending_confirmations WHERE status = 'pending') AS pending_confirmations,
                    (SELECT COUNT(*) FROM ai_relations) AS ai_rel_count,
                    (SELECT COUNT(DISTINCT note_id) FROM tags) AS tagged_notes
                """
            ).fetchone()

            totals = {"total_notes": core_counts["total_notes"], "total_words": core_counts["total_words"]}
            new_7d = core_counts["new_7d"]
            mod_7d = core_counts["mod_7d"]
            inbox_count = core_counts["inbox_count"]
            drafts_count = core_counts["drafts_count"]
            processed_notes = int(core_counts["processed_notes"])
            total_links = aux_counts["total_links"]
            unresolved_links = aux_counts["unresolved_links"]
            active_projects = aux_counts["active_projects"]
            pending_tasks = aux_counts["pending_tasks"]
            completed_tasks = aux_counts["completed_tasks"]
            pending_suggestions = aux_counts["pending_suggestions"]
            pending_confirmations = aux_counts["pending_confirmations"]
            ai_rel_count = int(aux_counts["ai_rel_count"])
            tagged_notes = int(aux_counts["tagged_notes"])

            top_tags = conn.execute(
                """
                SELECT tag, COUNT(DISTINCT note_id) AS count
                FROM tags
                GROUP BY LOWER(tag)
                ORDER BY count DESC, tag ASC
                LIMIT 12
                """
            ).fetchall()

            top_concepts = conn.execute(
                """
                SELECT n.title, n.path, n.stem, COUNT(DISTINCT l.source_path) AS backlinks
                FROM links l
                JOIN notes n ON n.path = l.target_path
                GROUP BY n.path
                ORDER BY backlinks DESC
                LIMIT 10
                """
            ).fetchall()

            categories = conn.execute(
                """
                SELECT category, COUNT(*) AS count, COALESCE(SUM(word_count), 0) AS words
                FROM notes
                GROUP BY category
                ORDER BY count DESC
                """
            ).fetchall()

            recent_notes = conn.execute(
                """
                SELECT path, stem, title, category, word_count, updated_at
                FROM notes
                ORDER BY updated_at DESC
                LIMIT 8
                """
            ).fetchall()

            snapshots = conn.execute(
                """
                SELECT snapshot_date, total_notes, total_words, orphan_count, link_count, inbox_count, active_projects_count
                FROM vault_snapshots
                ORDER BY snapshot_date ASC
                LIMIT 30
                """
            ).fetchall()

            recent_activity = conn.execute(
                """
                SELECT job_name, trigger_type, status, summary, created_at
                FROM automation_logs
                ORDER BY id DESC
                LIMIT 10
                """
            ).fetchall()

            media_rows = conn.execute(
                """
                SELECT LOWER(note_type) AS kind, COUNT(*) AS count
                FROM notes
                GROUP BY LOWER(note_type)
                ORDER BY count DESC
                """
            ).fetchall()

            # Real 84-day activity heatmap from note updated_at / created_at timestamps
            since_84 = (now - timedelta(days=83)).strftime("%Y-%m-%d")
            day_rows = conn.execute(
                """
                SELECT substr(updated_at, 1, 10) AS day, COUNT(*) AS cnt
                FROM notes
                WHERE substr(updated_at, 1, 10) >= ?
                GROUP BY substr(updated_at, 1, 10)
                """,
                (since_84,),
            ).fetchall()
            day_map = {str(r["day"]): int(r["cnt"]) for r in day_rows}

        heatmap: list[dict[str, Any]] = []
        for offset in range(83, -1, -1):
            d_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
            heatmap.append({"date": d_str, "count": day_map.get(d_str, 0)})

        orphans = self.connections.find_orphan_notes()
        total_n = int(totals["total_notes"])
        total_t = int(pending_tasks) + int(completed_tasks)

        def _pct(num: float, den: float) -> int:
            return min(100, round((num / den) * 100)) if den > 0 else 0

        code_radar = [
            {"axis": "Captura", "value": min(100, total_n * 8) if total_n else 0},
            {"axis": "Organización", "value": _pct(tagged_notes, max(1, total_n))},
            {"axis": "Destilación", "value": _pct(processed_notes, max(1, total_n))},
            {"axis": "Conexión", "value": _pct(max(0, total_n - len(orphans)), max(1, total_n))},
            {
                "axis": "Acción",
                "value": _pct(int(completed_tasks), total_t)
                if total_t > 0
                else min(100, int(active_projects) * 25),
            },
        ]

        result = {
            "summary": {
                "total_notes": total_n,
                "total_words": int(totals["total_words"]),
                "new_notes_7d": int(new_7d),
                "modified_notes_7d": int(mod_7d),
                "inbox_unprocessed": int(inbox_count),
                "ai_drafts": int(drafts_count),
                "orphan_notes": len(orphans),
                "total_links": int(total_links),
                "ai_relations": ai_rel_count,
                "unresolved_links": int(unresolved_links),
                "active_projects": int(active_projects),
                "pending_tasks": int(pending_tasks),
                "completed_tasks": int(completed_tasks),
                "pending_suggestions": int(pending_suggestions),
                "pending_confirmations": int(pending_confirmations),
            },
            "top_tags": [dict(r) for r in top_tags],
            "top_concepts": [dict(r) for r in top_concepts],
            "categories": [dict(r) for r in categories],
            "media_breakdown": [dict(r) for r in media_rows],
            "activity_heatmap": heatmap,
            "code_radar": code_radar,
            "recent_notes": [dict(r) for r in recent_notes],
            "orphans_preview": orphans[:8],
            "timeline": [dict(r) for r in snapshots],
            "recent_activity": [dict(r) for r in recent_activity],
        }
        self._cache = (sig, result)
        return result

    def record_snapshot(self) -> dict[str, Any]:
        """Saves today's real vault snapshot for historical evolution charts."""
        today = datetime.now().strftime("%Y-%m-%d")
        data = self.get_dashboard_and_analytics()["summary"]
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO vault_snapshots(
                    snapshot_date, total_notes, total_words, orphan_count,
                    link_count, inbox_count, active_projects_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_date) DO UPDATE SET
                    total_notes = excluded.total_notes,
                    total_words = excluded.total_words,
                    orphan_count = excluded.orphan_count,
                    link_count = excluded.link_count,
                    inbox_count = excluded.inbox_count,
                    active_projects_count = excluded.active_projects_count
                """,
                (
                    today,
                    data["total_notes"],
                    data["total_words"],
                    data["orphan_notes"],
                    data["total_links"],
                    data["inbox_unprocessed"],
                    data["active_projects"],
                    utc_now_iso(),
                ),
            )
        return {"snapshot_date": today, **data}
