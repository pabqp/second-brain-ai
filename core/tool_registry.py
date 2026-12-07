"""Closed, validated Tool Registry for AI function calling."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from ai.context_manager import ContextManager
from core.permissions import PermissionLevel, PermissionManager
from memory.connections import ConnectionEngine
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.search import SearchEngine
from memory.vault_manager import VaultManager

logger = logging.getLogger("second_brain.tools")


class ToolValidationError(ValueError):
    """Raised when an AI tool call supplies invalid or unsafe arguments."""


@dataclass
class ToolDefinition:
    """Authorized tool specification with schema, permission level, and handler."""

    name: str
    description: str
    level: PermissionLevel
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]

    def to_openrouter_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Closed registry of authorized tools. Prevents arbitrary code execution."""

    def __init__(
        self,
        *,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        search_engine: SearchEngine,
        connections: ConnectionEngine,
        context_manager: ContextManager,
        permissions: PermissionManager,
        daily_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        canvas_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        web_search_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        web_research_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.search_engine = search_engine
        self.connections = connections
        self.context_manager = context_manager
        self.permissions = permissions
        self._daily_handler = daily_handler
        self._canvas_handler = canvas_handler
        self._web_search_handler = web_search_handler
        self._web_research_handler = web_research_handler
        self._tools: dict[str, ToolDefinition] = {}
        self._register_builtin_tools()

    def set_module_handlers(
        self,
        *,
        daily_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        canvas_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        if daily_handler:
            self._daily_handler = daily_handler
        if canvas_handler:
            self._canvas_handler = canvas_handler

    def get_openrouter_tools(self) -> list[dict[str, Any]]:
        return [t.to_openrouter_schema() for t in self._tools.values()]

    def list_tool_names(self) -> list[str]:
        return list(self._tools.keys())

    def get_tool(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        conversation_id: str = "",
        user_approved: bool = False,
    ) -> dict[str, Any]:
        """Validates arguments, checks permissions, and executes an authorized tool."""
        tool = self._tools.get(name)
        if not tool:
            raise ToolValidationError(f"Herramienta no autorizada o inexistente: '{name}'.")

        if not isinstance(arguments, dict):
            raise ToolValidationError("Los argumentos de la herramienta deben ser un objeto JSON.")

        self._validate_required(tool, arguments)

        decision = self.permissions.evaluate(name, arguments, tool.level, user_approved=user_approved)
        if not decision.allowed:
            if decision.requires_confirmation:
                pending = self.permissions.create_pending_confirmation(
                    conversation_id=conversation_id,
                    tool_name=name,
                    args=arguments,
                    level=tool.level,
                    description=decision.reason,
                    preview_diff=decision.preview_diff,
                )
                return {
                    "status": "pending_confirmation",
                    "requires_confirmation": True,
                    "confirmation": pending,
                    "message": decision.reason,
                }
            raise ToolValidationError(decision.reason)

        result = tool.handler(arguments)
        if tool.level >= PermissionLevel.WRITE:
            target = str(arguments.get("path") or arguments.get("folder") or arguments.get("topic") or "")
            self.db.log_audit(
                action=name,
                level=int(tool.level),
                target_path=target,
                backup_path=str(result.get("backup_path", "")),
                approved_by="user" if user_approved else "policy",
                details={"arguments_keys": list(arguments.keys())},
            )
        return {"status": "ok", "requires_confirmation": False, "data": result}

    @staticmethod
    def _validate_required(tool: ToolDefinition, args: dict[str, Any]) -> None:
        schema = tool.parameters
        required = schema.get("required") or []
        props = schema.get("properties") or {}
        for req in required:
            if req not in args or args[req] is None or (isinstance(args[req], str) and not args[req].strip()):
                raise ToolValidationError(f"Falta el parámetro requerido '{req}' para '{tool.name}'.")
        for key, val in args.items():
            if key not in props:
                continue
            expected_type = props[key].get("type")
            if expected_type == "string" and not isinstance(val, str):
                raise ToolValidationError(f"El parámetro '{key}' debe ser texto.")
            if expected_type == "integer" and not isinstance(val, int):
                raise ToolValidationError(f"El parámetro '{key}' debe ser un entero.")
            if expected_type == "boolean" and not isinstance(val, bool):
                raise ToolValidationError(f"El parámetro '{key}' debe ser booleano.")

    def _register_builtin_tools(self) -> None:
        tools = [
            ToolDefinition(
                name="search_notes",
                description="Busca notas en la bóveda de Obsidian usando búsqueda híbrida (FTS5 + semántica).",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Términos o pregunta a buscar."},
                        "folder": {"type": "string", "description": "Filtro opcional de carpeta."},
                        "tag": {"type": "string", "description": "Filtro opcional de etiqueta sin #."},
                        "limit": {"type": "integer", "description": "Máximo de resultados (1-20)."},
                    },
                    "required": ["query"],
                },
                handler=self._tool_search_notes,
            ),
            ToolDefinition(
                name="read_note",
                description="Lee el contenido completo y metadatos de una nota Markdown por su ruta relativa.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa en la bóveda, ej: Notas/Conceptos/Python.md"},
                    },
                    "required": ["path"],
                },
                handler=self._tool_read_note,
            ),
            ToolDefinition(
                name="create_note",
                description="Crea una nueva nota Markdown en la bóveda (recomendado en Notas/ o Ideas/).",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa donde crear la nota (.md)."},
                        "content": {"type": "string", "description": "Contenido Markdown completo (puede incluir frontmatter YAML)."},
                    },
                    "required": ["path", "content"],
                },
                handler=self._tool_create_note,
            ),
            ToolDefinition(
                name="update_note",
                description="Actualiza o añade contenido a una nota existente. Requiere confirmación del usuario.",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa de la nota existente."},
                        "content": {"type": "string", "description": "Nuevo contenido completo (si mode='replace')."},
                        "append_content": {"type": "string", "description": "Texto a añadir al final (si mode='append')."},
                        "mode": {"type": "string", "description": "'replace' o 'append'."},
                    },
                    "required": ["path"],
                },
                handler=self._tool_update_note,
            ),
            ToolDefinition(
                name="create_folder",
                description="Crea una carpeta dentro de la bóveda (nunca dentro de .obsidian).",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "Ruta relativa de la carpeta a crear."},
                    },
                    "required": ["folder"],
                },
                handler=self._tool_create_folder,
            ),
            ToolDefinition(
                name="list_notes",
                description="Lista notas de la bóveda, opcionalmente filtradas por carpeta o categoría.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "Carpeta opcional."},
                        "category": {"type": "string", "description": "Categoría PARA opcional."},
                        "limit": {"type": "integer", "description": "Máximo de notas (1-50)."},
                    },
                },
                handler=self._tool_list_notes,
            ),
            ToolDefinition(
                name="find_related_notes",
                description="Encuentra notas relacionadas con una nota concreta mediante enlaces, etiquetas y similitud.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa de la nota base."},
                        "limit": {"type": "integer", "description": "Máximo de resultados."},
                    },
                    "required": ["path"],
                },
                handler=self._tool_find_related_notes,
            ),
            ToolDefinition(
                name="search_by_tag",
                description="Busca todas las notas que contienen una etiqueta específica.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "tag": {"type": "string", "description": "Etiqueta sin # (ej: python, ia)."},
                    },
                    "required": ["tag"],
                },
                handler=self._tool_search_by_tag,
            ),
            ToolDefinition(
                name="get_backlinks",
                description="Obtiene todas las notas que enlazan hacia una nota determinada.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa de la nota destino."},
                    },
                    "required": ["path"],
                },
                handler=self._tool_get_backlinks,
            ),
            ToolDefinition(
                name="get_projects",
                description="Lista los proyectos registrados en la bóveda y su estado actual.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "description": "Filtro opcional: active, paused, completed, archived."},
                    },
                },
                handler=self._tool_get_projects,
            ),
            ToolDefinition(
                name="get_pending_tasks",
                description="Obtiene tareas Markdown pendientes (- [ ]) de toda la bóveda o de un proyecto/carpeta.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "Carpeta opcional."},
                        "limit": {"type": "integer", "description": "Máximo de tareas."},
                    },
                },
                handler=self._tool_get_pending_tasks,
            ),
            ToolDefinition(
                name="create_daily_note",
                description="Crea o abre la Daily Note de hoy con tareas pendientes, proyectos activos e inbox.",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "Fecha YYYY-MM-DD opcional (por defecto hoy)."},
                    },
                },
                handler=self._tool_create_daily_note,
            ),
            ToolDefinition(
                name="generate_summary",
                description="Recupera el texto y metadatos de una nota o conjunto de notas sobre un tema para resumirlo.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta específica de la nota (opcional)."},
                        "topic": {"type": "string", "description": "Tema o periodo a resumir si no se indica path."},
                    },
                },
                handler=self._tool_generate_summary,
            ),
            ToolDefinition(
                name="suggest_connections",
                description="Analiza notas para detectar posibles conexiones, duplicados y notas huérfanas.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "description": "Máximo de sugerencias a devolver."},
                    },
                },
                handler=self._tool_suggest_connections,
            ),
            ToolDefinition(
                name="generate_canvas",
                description="Genera un archivo .canvas compatible con Obsidian sobre un tema o conjunto de notas.",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "description": "Tema central del mapa conceptual."},
                        "path": {"type": "string", "description": "Ruta destino opcional en Mapas/."},
                    },
                    "required": ["topic"],
                },
                handler=self._tool_generate_canvas,
            ),
            ToolDefinition(
                name="delete_note",
                description="Elimina una nota de la bóveda (Nivel 3: siempre pide confirmación explícita y crea copia de seguridad).",
                level=PermissionLevel.DESTRUCTIVE,
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Ruta relativa de la nota a eliminar."},
                    },
                    "required": ["path"],
                },
                handler=self._tool_delete_note,
            ),
            ToolDefinition(
                name="search_conversations",
                description="Consulta conversaciones anteriores guardadas en la memoria conversacional SQLite.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Texto a buscar en conversaciones previas."},
                    },
                    "required": ["query"],
                },
                handler=self._tool_search_conversations,
            ),
            ToolDefinition(
                name="web_search",
                description="Busca información pública en Internet (gratis) y devuelve títulos, URLs y resúmenes.",
                level=PermissionLevel.READ,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Tema o consulta a buscar en Internet."},
                        "max_results": {"type": "integer", "description": "Número máximo de resultados (1-8)."},
                    },
                    "required": ["query"],
                },
                handler=self._tool_web_search,
            ),
            ToolDefinition(
                name="web_research_and_save",
                description="Investiga un tema en Internet, lee las fuentes principales, sintetiza el conocimiento y lo guarda en Notas/Web/.",
                level=PermissionLevel.WRITE,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Tema a investigar en la web."},
                        "max_sources": {"type": "integer", "description": "Número de fuentes web a leer (1-5)."},
                    },
                    "required": ["query"],
                },
                handler=self._tool_web_research_and_save,
            ),
        ]
        for t in tools:
            self._tools[t.name] = t

    # ---- Handlers ----

    def _tool_search_notes(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(20, int(args.get("limit", 10))))
        results = self.search_engine.search(
            query=str(args["query"]),
            folder=str(args.get("folder", "")),
            tag=str(args.get("tag", "")),
            limit=limit,
        )
        return {
            "count": len(results),
            "results": [
                {
                    "title": r["title"],
                    "path": r["path"],
                    "wikilink": r["wikilink"],
                    "tags": r["tags"],
                    "snippet": r["match_snippet"],
                    "score": r["score"],
                }
                for r in results
            ],
        }

    def _tool_read_note(self, args: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(args["path"])
        parsed = self.vault.parse_note(rel_path)
        return {
            "path": parsed.rel_path,
            "title": parsed.title,
            "wikilink": f"[[{parsed.stem}]]",
            "category": parsed.category,
            "tags": [t for t, _ in parsed.tags],
            "frontmatter": parsed.frontmatter,
            "content": parsed.raw_content[:12000],
            "truncated": len(parsed.raw_content) > 12000,
        }

    def _tool_create_note(self, args: dict[str, Any]) -> dict[str, Any]:
        written_path, backup_path = self.vault.write_note(
            str(args["path"]),
            str(args["content"]),
            overwrite=False,
        )
        self.indexer.index_single_file(written_path)
        return {"path": written_path, "backup_path": backup_path, "created": True}

    def _tool_update_note(self, args: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(args["path"])
        mode = str(args.get("mode") or "replace").lower()
        if mode == "append":
            current = self.vault.read_raw(rel_path)
            extra = str(args.get("append_content") or args.get("content") or "")
            new_content = current.rstrip() + "\n\n" + extra.strip() + "\n"
        else:
            new_content = str(args.get("content") or "")
            if not new_content.strip():
                raise ToolValidationError("Se requiere 'content' para reemplazar el contenido de la nota.")
        written_path, backup_path = self.vault.write_note(rel_path, new_content, overwrite=True, create_backup=True)
        self.indexer.index_single_file(written_path)
        return {"path": written_path, "backup_path": backup_path, "updated": True}

    def _tool_create_folder(self, args: dict[str, Any]) -> dict[str, Any]:
        created = self.vault.create_folder(str(args["folder"]))
        return {"folder": created, "created": True}

    def _tool_list_notes(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(50, int(args.get("limit", 25))))
        results = self.search_engine.search(
            query="",
            folder=str(args.get("folder", "")),
            category=str(args.get("category", "")),
            use_semantic=False,
            limit=limit,
        )
        return {
            "count": len(results),
            "notes": [
                {"title": r["title"], "path": r["path"], "category": r["category"], "updated_at": r["updated_at"]}
                for r in results
            ],
        }

    def _tool_find_related_notes(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(15, int(args.get("limit", 8))))
        related = self.connections.find_related_notes(str(args["path"]), limit=limit)
        return {"path": str(args["path"]), "related": related}

    def _tool_search_by_tag(self, args: dict[str, Any]) -> dict[str, Any]:
        results = self.search_engine.search(query="", tag=str(args["tag"]), use_semantic=False, limit=30)
        return {
            "tag": str(args["tag"]).lstrip("#"),
            "count": len(results),
            "notes": [{"title": r["title"], "path": r["path"], "wikilink": r["wikilink"]} for r in results],
        }

    def _tool_get_backlinks(self, args: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(args["path"])
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT l.source_path, n.title, n.stem, l.context_snippet
                FROM links l
                JOIN notes n ON n.id = l.source_note_id
                WHERE l.target_path = ?
                """,
                (rel_path,),
            ).fetchall()
        return {
            "path": rel_path,
            "backlinks": [
                {
                    "path": str(r["source_path"]),
                    "title": str(r["title"]),
                    "wikilink": f"[[{r['stem']}]]",
                    "context": str(r["context_snippet"]),
                }
                for r in rows
            ],
        }

    def _tool_get_projects(self, args: dict[str, Any]) -> dict[str, Any]:
        status = str(args.get("status") or "").strip().lower()
        with self.db.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE LOWER(status) = ? ORDER BY updated_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        projects = []
        for r in rows:
            projects.append(
                {
                    "name": str(r["name"]),
                    "note_path": str(r["note_path"]),
                    "status": str(r["status"]),
                    "description": str(r["description"]),
                    "last_activity_at": str(r["last_activity_at"]),
                }
            )
        return {"count": len(projects), "projects": projects}

    def _tool_get_pending_tasks(self, args: dict[str, Any]) -> dict[str, Any]:
        folder = str(args.get("folder") or "").strip().lower()
        limit = max(1, min(50, int(args.get("limit", 25))))
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT t.path, t.line_number, t.text, t.due_date, t.project_name, n.title
                FROM tasks t
                JOIN notes n ON n.id = t.note_id
                WHERE t.completed = 0
                ORDER BY n.updated_at DESC, t.line_number ASC
                LIMIT ?
                """,
                (limit * 2,),
            ).fetchall()
        tasks = []
        for r in rows:
            p = str(r["path"])
            if folder and not p.lower().startswith(folder):
                continue
            tasks.append(
                {
                    "path": p,
                    "note_title": str(r["title"]),
                    "line": int(r["line_number"]),
                    "text": str(r["text"]),
                    "due_date": str(r["due_date"]),
                    "project": str(r["project_name"]),
                }
            )
            if len(tasks) >= limit:
                break
        return {"count": len(tasks), "tasks": tasks}

    def _tool_create_daily_note(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._daily_handler is None:
            raise RuntimeError("El módulo Daily Brain no está inicializado.")
        return self._daily_handler(args)

    def _tool_generate_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        path = str(args.get("path") or "").strip()
        topic = str(args.get("topic") or "").strip()
        if path:
            parsed = self.vault.parse_note(path)
            return {
                "mode": "single_note",
                "path": parsed.rel_path,
                "title": parsed.title,
                "content": parsed.body[:10000],
            }
        if topic:
            hits = self.search_engine.search(query=topic, limit=6)
            notes_data = []
            for h in hits:
                try:
                    raw = self.vault.read_raw(h["path"])
                except Exception:
                    raw = h["excerpt"]
                notes_data.append({"path": h["path"], "title": h["title"], "excerpt": raw[:1800]})
            return {"mode": "topic", "topic": topic, "notes": notes_data}
        raise ToolValidationError("Debes proporcionar 'path' o 'topic' para resumir.")

    def _tool_suggest_connections(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(30, int(args.get("limit", 12))))
        suggestions = self.connections.scan_and_generate_suggestions(max_suggestions=limit)
        return {"count": len(suggestions), "suggestions": suggestions[:limit]}

    def _tool_generate_canvas(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._canvas_handler is None:
            raise RuntimeError("El módulo Canvas no está inicializado.")
        return self._canvas_handler(args)

    def _tool_delete_note(self, args: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(args["path"])
        backup_path = self.vault.delete_note(rel_path)
        self.indexer.remove_single_file(rel_path)
        return {"path": rel_path, "deleted": True, "backup_path": backup_path}

    def _tool_search_conversations(self, args: dict[str, Any]) -> dict[str, Any]:
        hits = self.context_manager.search_past_conversations(str(args["query"]), limit=8)
        return {"count": len(hits), "matches": hits}

    def _tool_web_search(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._web_search_handler is None:
            raise RuntimeError("El buscador web no está inicializado.")
        return self._web_search_handler(args)

    def _tool_web_research_and_save(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._web_research_handler is None:
            raise RuntimeError("El investigador web no está inicializado.")
        return self._web_research_handler(args)
