"""Weekly Review generator grounded strictly in real vault activity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from config import Config
from memory.connections import ConnectionEngine
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.vault_manager import VaultManager
from modules.projects import ProjectBrainModule


class WeeklyReviewGenerator:
    """Generates weekly review Markdown reports from real vault activity over the last 7 days."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        connections: ConnectionEngine,
        projects: ProjectBrainModule,
        openrouter: OpenRouterClient,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.connections = connections
        self.projects = projects
        self.openrouter = openrouter

    def generate(self, *, use_ai: bool = True, save_report: bool = True) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        week_ago = (now - timedelta(days=7)).replace(microsecond=0).isoformat()
        iso_year, iso_week, _ = datetime.now().isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
        today = datetime.now().strftime("%Y-%m-%d")

        with self.db.connection() as conn:
            new_notes = conn.execute(
                """
                SELECT path, stem, title, category, created_at
                FROM notes
                WHERE created_at >= ? AND category NOT IN ('templates', 'ai')
                ORDER BY created_at DESC LIMIT 25
                """,
                (week_ago,),
            ).fetchall()

            modified_notes = conn.execute(
                """
                SELECT path, stem, title, category, updated_at
                FROM notes
                WHERE updated_at >= ? AND category NOT IN ('templates')
                ORDER BY updated_at DESC LIMIT 25
                """,
                (week_ago,),
            ).fetchall()

            pending_tasks = conn.execute(
                "SELECT text, path FROM tasks WHERE completed = 0 ORDER BY id DESC LIMIT 20"
            ).fetchall()

            completed_tasks = conn.execute(
                "SELECT text, path FROM tasks WHERE completed = 1 ORDER BY id DESC LIMIT 15"
            ).fetchall()

            inbox_items = conn.execute(
                "SELECT path, stem, title, category FROM notes WHERE category = 'inbox' ORDER BY updated_at DESC LIMIT 15"
            ).fetchall()

            top_linked = conn.execute(
                """
                SELECT n.stem, n.title, COUNT(DISTINCT l.source_path) AS refs
                FROM links l JOIN notes n ON n.path = l.target_path
                GROUP BY n.path ORDER BY refs DESC LIMIT 8
                """
            ).fetchall()

        all_projects = self.projects.list_projects()
        active_projects = [p for p in all_projects if p["status"] == "active" and not p["is_inactive"]]
        inactive_projects = [p for p in all_projects if p["is_inactive"]]

        new_list = [dict(r) for r in new_notes]
        mod_list = [dict(r) for r in modified_notes]
        pending_list = [dict(r) for r in pending_tasks]
        done_list = [dict(r) for r in completed_tasks]
        inbox_list = [dict(r) for r in inbox_items]
        linked_list = [dict(r) for r in top_linked]

        ai_synthesis = ""
        ai_used = False
        ai_warning = ""
        if use_ai and self.config.has_api_key() and (new_list or mod_list or active_projects):
            try:
                facts_block = (
                    f"Semana: {week_label}\n"
                    f"Notas nuevas ({len(new_list)}): " + ", ".join(f"[[{n['stem']}]]" for n in new_list[:12]) + "\n"
                    f"Notas actualizadas ({len(mod_list)}): " + ", ".join(f"[[{n['stem']}]]" for n in mod_list[:12]) + "\n"
                    f"Proyectos activos: " + ", ".join(f"[[{p['name']}]]" for p in active_projects) + "\n"
                    f"Proyectos inactivos (>14 días): " + ", ".join(f"[[{p['name']}]] ({p['days_inactive']}d)" for p in inactive_projects) + "\n"
                    f"Tareas pendientes: {len(pending_list)} | Capturas en Inbox: {len(inbox_list)}\n"
                    f"Temas más enlazados: " + ", ".join(f"[[{t['stem']}]] ({t['refs']})" for t in linked_list)
                )
                res = self.openrouter.chat_completion(
                    [
                        {
                            "role": "system",
                            "content": "Genera una reflexión ejecutiva breve para una Weekly Review basada SOLO en los datos reales proporcionados. No inventes eventos.",
                        },
                        {"role": "user", "content": facts_block},
                    ],
                    use_cache=True,
                    cache_operation="weekly_review",
                    task_type="fast",
                )
                ai_synthesis = res.content.strip()
                ai_used = True
            except OpenRouterError as exc:
                ai_warning = str(exc)

        def fmt_notes(items: list[dict[str, Any]], empty_msg: str) -> str:
            if not items:
                return f"- {empty_msg}"
            return "\n".join(f"- [[{n['stem']}]] (`{n['path']}`)" for n in items)

        projects_adv = "\n".join(
            f"- [[{p['note_path'].rsplit('/', 1)[-1].removesuffix('.md')}|{p['name']}]] — {p['completed_tasks']}/{p['completed_tasks']+p['pending_tasks']} tareas"
            for p in active_projects
        ) or "- Sin proyectos activos."

        projects_stale = "\n".join(
            f"- [[{p['note_path'].rsplit('/', 1)[-1].removesuffix('.md')}|{p['name']}]] (inactivo desde hace {p['days_inactive']} días)"
            for p in inactive_projects
        ) or "- Ningún proyecto activo estancado."

        pending_md = "\n".join(
            f"- [ ] {t['text']} *(en [[{t['path'].rsplit('/', 1)[-1].removesuffix('.md')}]])*"
            for t in pending_list[:15]
        ) or "- Sin tareas pendientes."

        done_md = "\n".join(
            f"- [x] {t['text']} *(en [[{t['path'].rsplit('/', 1)[-1].removesuffix('.md')}]])*"
            for t in done_list[:10]
        ) or "- Sin tareas completadas registradas."

        top_topics_md = "\n".join(
            f"- [[{t['stem']}]] ({t['refs']} referencias)"
            for t in linked_list
        ) or "- Sin suficientes enlaces aún."

        synthesis_block = f"## Síntesis inteligente\n\n{ai_synthesis}\n\n" if ai_synthesis else ""

        body = (
            f"# Weekly Review — {week_label}\n\n"
            f"*Generado el {today} a partir de registros reales de la bóveda.*\n\n"
            f"{synthesis_block}"
            f"## Qué he aprendido / Notas creadas ({len(new_list)})\n\n{fmt_notes(new_list, 'Sin notas nuevas esta semana.')}\n\n"
            f"## Notas modificadas recientemente ({len(mod_list)})\n\n{fmt_notes(mod_list, 'Sin modificaciones registradas.')}\n\n"
            f"## Qué proyectos han avanzado\n\n{projects_adv}\n\n"
            f"## Qué proyectos debería retomar\n\n{projects_stale}\n\n"
            f"## Tareas completadas\n\n{done_md}\n\n"
            f"## Tareas que siguen pendientes\n\n{pending_md}\n\n"
            f"## Información pendiente de procesar (Inbox)\n\n{fmt_notes(inbox_list, 'Inbox vacío.')}\n\n"
            f"## Temas más consultados / conectados\n\n{top_topics_md}\n"
        )

        fm = {"type": "weekly-review", "week": week_label, "created": today, "tags": ["weekly-review"]}
        markdown = self.vault.render_markdown(fm, body)

        saved_path = ""
        if save_report:
            report_rel = f"Diario/Resumen Semanal {week_label}.md"
            saved_path, _ = self.vault.write_note(report_rel, markdown, overwrite=True, create_backup=True)
            self.indexer.index_single_file(saved_path)

        return {
            "ok": True,
            "week": week_label,
            "path": saved_path,
            "markdown": markdown,
            "stats": {
                "new_notes": len(new_list),
                "modified_notes": len(mod_list),
                "pending_tasks": len(pending_list),
                "inbox_count": len(inbox_list),
                "inactive_projects": len(inactive_projects),
            },
            "ai_used": ai_used,
            "ai_warning": ai_warning,
        }
