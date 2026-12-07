"""Daily Brain (Module 6): configurable daily notes and grounded daily summaries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from config import Config
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.vault_manager import VaultManager

DEFAULT_DAILY_TEMPLATE = """---
type: daily
date: {{date}}
tags:
  - daily
---

# {{date}} — Memoria Diaria

## Enfoque del día
- 

## Proyectos activos
{{active_projects}}

## Tareas pendientes
{{pending_tasks}}

## Capturas e Inbox por procesar
{{inbox_pending}}

## Notas consultadas o modificadas recientemente
{{recent_notes}}

## Actividades e ideas capturadas hoy
- 

## Resumen del día
*(Generado al finalizar el día o bajo demanda)*
"""


class DailyBrainModule:
    """Manages Obsidian daily notes and AI-assisted daily summaries."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        openrouter: OpenRouterClient,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.openrouter = openrouter

    def _get_daily_config(self) -> tuple[str, str]:
        prefs = self.db.get_setting("daily_template", {}) or {}
        folder = str(prefs.get("folder") or "Diario").strip("/")
        template_path = str(prefs.get("template_path") or "Plantillas/Daily Note.md").strip("/")
        # Respect .obsidian/daily-notes.json if configured by user and present
        try:
            obs_meta = self.vault.get_obsidian_metadata()
            if obs_meta.get("daily_folder"):
                folder = str(obs_meta["daily_folder"]).strip("/")
            if obs_meta.get("daily_template"):
                tpl = str(obs_meta["daily_template"]).strip("/")
                template_path = tpl if tpl.endswith(".md") else f"{tpl}.md"
        except Exception:
            pass
        return folder, template_path

    def create_or_get_daily_note(self, date_str: str | None = None) -> dict[str, Any]:
        target_date = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
        folder, template_path = self._get_daily_config()
        daily_rel = f"{folder}/{target_date}.md" if folder else f"{target_date}.md"

        abs_target = self.vault.resolve_safe_path(daily_rel, allow_missing=True)
        existed = abs_target.exists()
        if existed:
            parsed = self.vault.parse_note(daily_rel)
            return {
                "ok": True,
                "created": False,
                "date": target_date,
                "path": parsed.rel_path,
                "content": parsed.raw_content,
            }

        template = DEFAULT_DAILY_TEMPLATE
        try:
            tpl_abs = self.vault.resolve_safe_path(template_path, allow_missing=True)
            if tpl_abs.is_file():
                template = tpl_abs.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass

        with self.db.connection() as conn:
            proj_rows = conn.execute(
                "SELECT name, note_path, status FROM projects WHERE LOWER(status) = 'active' ORDER BY updated_at DESC LIMIT 8"
            ).fetchall()
            task_rows = conn.execute(
                "SELECT text, path FROM tasks WHERE completed = 0 ORDER BY id DESC LIMIT 12"
            ).fetchall()
            inbox_rows = conn.execute(
                "SELECT title, stem, path FROM notes WHERE category = 'inbox' ORDER BY updated_at DESC LIMIT 8"
            ).fetchall()
            recent_rows = conn.execute(
                "SELECT title, stem, path, updated_at FROM notes WHERE category != 'daily' ORDER BY updated_at DESC LIMIT 8"
            ).fetchall()

        active_projects_md = (
            "\n".join(f"- [[{r['note_path'].rsplit('/', 1)[-1].removesuffix('.md')}|{r['name']}]]" for r in proj_rows)
            or "- No hay proyectos activos registrados."
        )
        pending_tasks_md = (
            "\n".join(f"- [ ] {r['text']} *(en [[{r['path'].rsplit('/', 1)[-1].removesuffix('.md')}]])*" for r in task_rows)
            or "- Sin tareas pendientes registradas."
        )
        inbox_md = (
            "\n".join(f"- [[{r['stem']}]] (`{r['path']}`)" for r in inbox_rows)
            or "- Inbox al día."
        )
        recent_md = (
            "\n".join(f"- [[{r['stem']}]] ({str(r['updated_at'])[:10]})" for r in recent_rows)
            or "- Sin actividad reciente indexada."
        )

        rendered = (
            template.replace("{{date}}", target_date)
            .replace("{{title}}", target_date)
            .replace("{{active_projects}}", active_projects_md)
            .replace("{{pending_tasks}}", pending_tasks_md)
            .replace("{{inbox_pending}}", inbox_md)
            .replace("{{recent_notes}}", recent_md)
        )

        written_path, _ = self.vault.write_note(daily_rel, rendered, overwrite=False)
        self.indexer.index_single_file(written_path)
        return {
            "ok": True,
            "created": True,
            "date": target_date,
            "path": written_path,
            "content": rendered,
        }

    def list_daily_notes(self, limit: int = 30) -> list[dict[str, Any]]:
        folder, _ = self._get_daily_config()
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT path, stem, title, word_count, excerpt, updated_at
                FROM notes
                WHERE category = 'daily' OR LOWER(folder) = ?
                ORDER BY stem DESC
                LIMIT ?
                """,
                (folder.lower(), limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def generate_daily_summary(self, date_str: str | None = None) -> dict[str, Any]:
        """Summarizes real logged activities and modified notes for the selected date."""
        target_date = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
        daily = self.create_or_get_daily_note(target_date)

        with self.db.connection() as conn:
            touched = conn.execute(
                """
                SELECT path, stem, title, excerpt, updated_at
                FROM notes
                WHERE updated_at LIKE ? OR created_at LIKE ?
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                (f"{target_date}%", f"{target_date}%"),
            ).fetchall()

        touched_list = [dict(r) for r in touched]
        ai_used = False
        ai_warning = ""
        summary_text = ""

        if self.config.has_api_key():
            try:
                notes_desc = "\n".join(
                    f"- [[{n['stem']}]] (`{n['path']}`): {n['excerpt'][:160]}" for n in touched_list
                ) or "- Ninguna otra nota modificada."
                prompt = (
                    f"Fecha: {target_date}\n\n"
                    f"Contenido de la Daily Note:\n{daily['content'][:5000]}\n\n"
                    f"Notas creadas o modificadas en la fecha:\n{notes_desc}\n\n"
                    "Genera un resumen conciso del día basado EXCLUSIVAMENTE en los datos reales anteriores. "
                    "No inventes actividades ni avances que no aparezcan."
                )
                res = self.openrouter.chat_completion(
                    [
                        {
                            "role": "system",
                            "content": "Eres el asistente de memoria diaria. Resume exclusivamente los hechos registrados en las notas del día sin inventar nada.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    use_cache=True,
                    cache_operation="daily_summary",
                    related_paths=[daily["path"]] + [n["path"] for n in touched_list],
                    task_type="fast",
                )
                summary_text = res.content.strip()
                ai_used = True
            except OpenRouterError as exc:
                ai_warning = str(exc)

        if not summary_text:
            lines = [
                f"### Resumen del {target_date}",
                f"- **Nota diaria:** [[{target_date}]]",
                f"- **Notas modificadas o creadas en la fecha:** {len(touched_list)}",
            ]
            for n in touched_list[:10]:
                lines.append(f"  - [[{n['stem']}]] (`{n['path']}`)")
            summary_text = "\n".join(lines)

        return {
            "ok": True,
            "date": target_date,
            "daily_path": daily["path"],
            "touched_notes": touched_list,
            "summary": summary_text,
            "ai_used": ai_used,
            "ai_warning": ai_warning,
        }
