"""Project Brain (Module 8): Markdown-integrated project tracking and AI guidance."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from config import Config
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.search import SearchEngine
from memory.vault_manager import VaultManager


class ProjectBrainModule:
    """Manages Obsidian-backed projects, tasks, decisions, and AI project analysis."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        search_engine: SearchEngine,
        openrouter: OpenRouterClient,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.search_engine = search_engine
        self.openrouter = openrouter

    def list_projects(self, status_filter: str = "", *, include_related: bool = False) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if status_filter:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(status) = ? ORDER BY updated_at DESC",
                    (status_filter.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()

            note_rows = conn.execute("SELECT id, path, stem FROM notes").fetchall()
            note_by_path = {str(n["path"]): n for n in note_rows}
            tasks_by_note: dict[int, list[dict[str, Any]]] = {}
            for tr in conn.execute(
                "SELECT note_id, line_number, text, completed, due_date FROM tasks ORDER BY line_number"
            ).fetchall():
                tasks_by_note.setdefault(int(tr["note_id"]), []).append(
                    {
                        "line_number": int(tr["line_number"]),
                        "text": str(tr["text"]),
                        "completed": bool(tr["completed"]),
                        "due_date": str(tr["due_date"]),
                    }
                )

            now = datetime.now(timezone.utc)
            projects: list[dict[str, Any]] = []
            for r in rows:
                path = str(r["note_path"])
                note_row = note_by_path.get(path)
                tasks = tasks_by_note.get(int(note_row["id"]), []) if note_row else []
                done = sum(1 for t in tasks if t["completed"])
                pending = len(tasks) - done

                days_inactive = 0
                try:
                    dt = datetime.fromisoformat(str(r["last_activity_at"]).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    days_inactive = max(0, (now - dt).days)
                except Exception:
                    pass

                related_filtered: list[dict[str, Any]] = []
                if include_related:
                    related = self.search_engine.search(query=str(r["name"]), use_semantic=False, limit=5)
                    related_filtered = [x for x in related if x["path"] != path][:4]

                try:
                    objectives = json.loads(r["objectives_json"])
                except Exception:
                    objectives = []
                try:
                    decisions = json.loads(r["decisions_json"])
                except Exception:
                    decisions = []

                projects.append(
                    {
                        "id": int(r["id"]),
                        "name": str(r["name"]),
                        "note_path": path,
                        "wikilink": f"[[{note_row['stem']}]]" if note_row else f"[[{r['name']}]]",
                        "description": str(r["description"]),
                        "status": str(r["status"]),
                        "objectives": objectives,
                        "decisions": decisions,
                        "tasks": tasks,
                        "pending_tasks": pending,
                        "completed_tasks": done,
                        "days_inactive": days_inactive,
                        "is_inactive": days_inactive >= 14 and str(r["status"]).lower() == "active",
                        "related_notes": related_filtered,
                        "created_at": str(r["created_at"]),
                        "updated_at": str(r["updated_at"]),
                    }
                )
        return projects

    def create_project(
        self,
        *,
        name: str,
        description: str = "",
        objectives: list[str] | None = None,
        initial_tasks: list[str] | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        clean_name = re.sub(r'[<>:"/\\|?*]+', "", name).strip()
        if not clean_name:
            raise ValueError("El nombre del proyecto es obligatorio.")

        today = datetime.now().strftime("%Y-%m-%d")
        objs = [o.strip() for o in (objectives or []) if o.strip()]
        t_list = [t.strip() for t in (initial_tasks or []) if t.strip()]

        fm = {
            "type": "project",
            "status": status,
            "created": today,
            "description": description.strip(),
            "objectives": objs,
            "decisions": [],
            "tags": ["proyecto"],
        }

        objs_md = "\n".join(f"- {o}" for o in objs) or "- Definir objetivo principal."
        tasks_md = "\n".join(f"- [ ] {t}" for t in t_list) or "- [ ] Definir primeros pasos"

        body = (
            f"# {clean_name}\n\n"
            f"## Descripción\n\n{description.strip() or 'Descripción pendiente.'}\n\n"
            f"## Objetivos\n\n{objs_md}\n\n"
            f"## Tareas\n\n{tasks_md}\n\n"
            f"## Decisiones importantes\n\n- ({today}) Proyecto creado.\n\n"
            f"## Historial de avances\n\n- {today}: Inicio del proyecto.\n\n"
            f"## Ideas pendientes\n\n- \n\n"
            f"## Notas relacionadas\n\n- \n"
        )
        md = self.vault.render_markdown(fm, body)
        rel_path = f"Proyectos/{clean_name}.md"
        written_path, _ = self.vault.write_note(rel_path, md, overwrite=False)
        self.indexer.index_single_file(written_path)
        return {"ok": True, "path": written_path, "name": clean_name}

    def toggle_task(self, note_path: str, line_number: int) -> dict[str, Any]:
        """Toggles a Markdown checkbox directly in the Obsidian file with backup."""
        raw = self.vault.read_raw(note_path)
        lines = raw.splitlines(keepends=True)
        idx = line_number - 1
        if idx < 0 or idx >= len(lines):
            raise ValueError("Número de línea fuera de rango.")

        line = lines[idx]
        if "- [ ]" in line:
            lines[idx] = line.replace("- [ ]", "- [x]", 1)
            new_state = True
        elif "- [x]" in line or "- [X]" in line:
            lines[idx] = re.sub(r"- \[[xX]\]", "- [ ]", line, count=1)
            new_state = False
        elif "* [ ]" in line:
            lines[idx] = line.replace("* [ ]", "* [x]", 1)
            new_state = True
        elif "* [x]" in line or "* [X]" in line:
            lines[idx] = re.sub(r"\* \[[xX]\]", "* [ ]", line, count=1)
            new_state = False
        else:
            raise ValueError("La línea indicada no contiene una tarea Markdown válida.")

        updated = "".join(lines)
        written, backup_path = self.vault.write_note(note_path, updated, overwrite=True, create_backup=True)
        self.indexer.index_single_file(written)
        return {"ok": True, "path": written, "line_number": line_number, "completed": new_state, "backup_path": backup_path}

    def analyze_project(self, note_path: str, action: str = "next_steps") -> dict[str, Any]:
        """Generates a project summary, next steps, or work plan from real note content."""
        parsed = self.vault.parse_note(note_path)
        related = self.search_engine.search(query=parsed.title, limit=6)
        related_ctx = "\n".join(
            f"- [[{r['stem']}]] (`{r['path']}`): {r['excerpt'][:160]}"
            for r in related
            if r["path"] != parsed.rel_path
        )

        ai_used = False
        ai_warning = ""
        output = ""
        if self.config.has_api_key():
            try:
                action_label = {
                    "summary": "Resume el estado actual, decisiones y bloqueos del proyecto.",
                    "next_steps": "Propón los 3-5 próximos pasos más concretos y priorizados.",
                    "work_plan": "Genera un plan de trabajo estructurado por fases con entregables claros.",
                }.get(action, "Analiza el proyecto y propón próximos pasos.")
                prompt = (
                    f"Acción solicitada: {action_label}\n\n"
                    f"Proyecto ({parsed.rel_path}):\n{parsed.raw_content[:7000]}\n\n"
                    f"Conocimiento relacionado encontrado en la bóveda:\n{related_ctx or 'Ninguno'}\n\n"
                    "Básate únicamente en lo escrito y en el conocimiento enlazado."
                )
                res = self.openrouter.chat_completion(
                    [
                        {"role": "system", "content": "Eres el gestor estratégico de proyectos de SECOND BRAIN AI. Responde en español claro y accionable."},
                        {"role": "user", "content": prompt},
                    ],
                    use_cache=True,
                    cache_operation=f"project_{action}",
                    related_paths=[parsed.rel_path],
                    task_type="agent",
                )
                output = res.content.strip()
                ai_used = True
            except OpenRouterError as exc:
                ai_warning = str(exc)

        if not output:
            pending = [t["text"] for t in parsed.tasks if not t["completed"]]
            done = [t["text"] for t in parsed.tasks if t["completed"]]
            output = (
                f"### Análisis local de [[{parsed.stem}]]\n"
                f"- **Estado:** {parsed.status}\n"
                f"- **Tareas completadas:** {len(done)}\n"
                f"- **Tareas pendientes:** {len(pending)}\n"
                + ("\n**Próximas tareas registradas:**\n" + "\n".join(f"- {t}" for t in pending[:6]) if pending else "")
            )

        return {
            "ok": True,
            "path": parsed.rel_path,
            "action": action,
            "analysis": output,
            "related_notes": related[:5],
            "ai_used": ai_used,
            "ai_warning": ai_warning,
        }
