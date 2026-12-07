"""Main AI Agent & RAG Knowledge Chat controller for SECOND BRAIN AI."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from typing import Any

from ai.context_manager import ContextManager
from ai.model_manager import ModelManager
from ai.openrouter import (
    OpenRouterCancelledError,
    OpenRouterClient,
    OpenRouterError,
    OpenRouterToolUnsupportedError,
)
from ai.prompts import AGENT_SYSTEM_PROMPT, RAG_SYSTEM_PROMPT
from ai.tool_calling import normalize_tool_calls
from config import Config
from core.permissions import PermissionManager
from core.tool_registry import ToolRegistry, ToolValidationError
from memory.database import Database
from memory.retrieval import RetrievalEngine

logger = logging.getLogger("second_brain.agent")


class SecondBrainAgent:
    """Coordinates conversational AI, function calling, RAG grounding, and permission gates."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        openrouter: OpenRouterClient,
        model_manager: ModelManager,
        context_manager: ContextManager,
        retrieval: RetrievalEngine,
        tool_registry: ToolRegistry,
        permissions: PermissionManager,
    ) -> None:
        self.config = config
        self.db = db
        self.openrouter = openrouter
        self.model_manager = model_manager
        self.context_manager = context_manager
        self.retrieval = retrieval
        self.tool_registry = tool_registry
        self.permissions = permissions
        self._cancel_events: dict[str, threading.Event] = {}
        self._cancel_lock = threading.Lock()

    def register_request(self, request_id: str | None = None) -> tuple[str, threading.Event]:
        rid = request_id or uuid.uuid4().hex[:12]
        ev = threading.Event()
        with self._cancel_lock:
            self._cancel_events[rid] = ev
        return rid, ev

    def cancel_request(self, request_id: str) -> bool:
        with self._cancel_lock:
            ev = self._cancel_events.get(request_id)
            if ev:
                ev.set()
                return True
        return False

    def _clear_request(self, request_id: str) -> None:
        with self._cancel_lock:
            self._cancel_events.pop(request_id, None)

    def handle_message(
        self,
        *,
        message: str,
        conversation_id: str | None = None,
        mode: str = "agent",
        model: str | None = None,
        request_id: str | None = None,
        save_user_message: bool = True,
    ) -> dict[str, Any]:
        """Processes a user message in 'agent' or 'rag' mode."""
        rid, cancel_event = self.register_request(request_id)
        try:
            primary_model, fallback_model = self.model_manager.select_models_for_task(
                "rag" if mode == "rag" else "agent",
                model,
            )

            conv_id = conversation_id
            if not conv_id or not self.context_manager.get_conversation(conv_id):
                conv = self.context_manager.create_conversation(
                    title="Nuevo chat",
                    mode=mode,
                    model=primary_model,
                )
                conv_id = conv["id"]

            if save_user_message:
                self.context_manager.add_message(conv_id, "user", message)

            if mode == "rag":
                return self._run_rag_chat(
                    conv_id=conv_id,
                    user_message=message,
                    primary_model=primary_model,
                    fallback_model=fallback_model,
                    cancel_event=cancel_event,
                    request_id=rid,
                )
            return self._run_agent_loop(
                conv_id=conv_id,
                user_message=message,
                primary_model=primary_model,
                fallback_model=fallback_model,
                cancel_event=cancel_event,
                request_id=rid,
            )
        finally:
            self._clear_request(rid)

    def _run_rag_chat(
        self,
        *,
        conv_id: str,
        user_message: str,
        primary_model: str,
        fallback_model: str,
        cancel_event: threading.Event,
        request_id: str,
    ) -> dict[str, Any]:
        search_prefs = self.db.get_setting("search", {}) or {}
        rag = self.retrieval.retrieve(
            user_message,
            max_chunks=int(search_prefs.get("max_rag_chunks", 8)),
            max_chars=int(search_prefs.get("max_rag_chars", 12000)),
            use_semantic=bool(search_prefs.get("enable_semantic", True)),
        )

        if not rag.chunks:
            answer = (
                "No he encontrado fragmentos en tu bóveda de Obsidian que respalden esta consulta. "
                "Prueba a reformular los términos o verifica que las notas relevantes estén indexadas."
            )
            self.context_manager.add_message(
                conv_id,
                "assistant",
                answer,
                sources=[],
                model="local-retrieval",
            )
            return {
                "ok": True,
                "request_id": request_id,
                "conversation_id": conv_id,
                "mode": "rag",
                "answer": answer,
                "sources": [],
                "tool_calls": [],
                "pending_confirmations": [],
                "model_used": "local-retrieval",
            }

        history = self.context_manager.build_model_history(conv_id, max_messages=8, max_chars=4500)
        # Exclude duplicate trailing user message because we enrich it with RAG context
        if history and history[-1]["role"] == "user":
            history = history[:-1]

        messages: list[dict[str, Any]] = [{"role": "system", "content": RAG_SYSTEM_PROMPT}]
        messages.extend(history)
        messages.append(
            {
                "role": "user",
                "content": (
                    f"Pregunta del usuario:\n{user_message}\n\n"
                    f"Fragmentos recuperados de la bóveda:\n\n{rag.context_text}"
                ),
            }
        )

        try:
            res = self.openrouter.chat_completion(
                messages,
                model=primary_model,
                fallback_model=fallback_model,
                use_cache=True,
                cache_operation="rag_chat",
                related_paths=[s["path"] for s in rag.sources],
                cancel_event=cancel_event,
                task_type="rag",
            )
        except OpenRouterCancelledError as exc:
            return {"ok": False, "cancelled": True, "error": str(exc), "conversation_id": conv_id}
        except OpenRouterError as exc:
            self.model_manager.mark_cooldown(primary_model, 60)
            return {
                "ok": False,
                "error": str(exc),
                "error_code": exc.code,
                "conversation_id": conv_id,
                "sources": rag.sources,
            }

        self.context_manager.add_message(
            conv_id,
            "assistant",
            res.content,
            sources=rag.sources,
            model=res.model_used,
            tokens_used=res.tokens_used,
        )
        return {
            "ok": True,
            "request_id": request_id,
            "conversation_id": conv_id,
            "mode": "rag",
            "answer": res.content,
            "sources": rag.sources,
            "tool_calls": [],
            "pending_confirmations": [],
            "model_used": res.model_used,
            "tokens_used": res.tokens_used,
            "cached": res.cached,
        }

    def _run_agent_loop(
        self,
        *,
        conv_id: str,
        user_message: str,
        primary_model: str,
        fallback_model: str,
        cancel_event: threading.Event,
        request_id: str,
    ) -> dict[str, Any]:
        search_prefs = self.db.get_setting("search", {}) or {}
        # Lightweight initial retrieval to ground the agent without wasting tool round-trips
        initial_rag = self.retrieval.retrieve(
            user_message,
            max_chunks=4,
            max_chars=3800,
            use_semantic=bool(search_prefs.get("enable_semantic", True)),
        )

        history = self.context_manager.build_model_history(conv_id, max_messages=10, max_chars=6000)
        messages: list[dict[str, Any]] = [{"role": "system", "content": AGENT_SYSTEM_PROMPT}]
        if initial_rag.context_text:
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "Contexto inicial relevante de la bóveda (usa herramientas si necesitas más detalle o actuar):\n"
                        + initial_rag.context_text
                    ),
                }
            )
        messages.extend(history)

        tools_schema = self.tool_registry.get_openrouter_tools()
        use_tools = self.model_manager.supports_tools(primary_model)
        executed_tools: list[dict[str, Any]] = []
        pending_confirmations: list[dict[str, Any]] = []
        collected_sources: dict[str, dict[str, Any]] = {s["path"]: s for s in initial_rag.sources}
        total_tokens = 0
        final_answer = ""
        model_used = primary_model

        for step in range(6):
            if cancel_event.is_set():
                return {"ok": False, "cancelled": True, "error": "Petición cancelada.", "conversation_id": conv_id}

            try:
                res = self.openrouter.chat_completion(
                    messages,
                    model=primary_model,
                    fallback_model=fallback_model,
                    tools=tools_schema if use_tools else None,
                    cancel_event=cancel_event,
                    task_type="agent",
                )
            except OpenRouterToolUnsupportedError:
                # Retry seamlessly without tools using retrieved vault context
                use_tools = False
                continue
            except OpenRouterCancelledError as exc:
                return {"ok": False, "cancelled": True, "error": str(exc), "conversation_id": conv_id}
            except OpenRouterError as exc:
                self.model_manager.mark_cooldown(primary_model, 60)
                return {
                    "ok": False,
                    "error": str(exc),
                    "error_code": exc.code,
                    "conversation_id": conv_id,
                    "sources": list(collected_sources.values()),
                    "tool_calls": executed_tools,
                }

            model_used = res.model_used
            total_tokens += res.tokens_used

            if not res.tool_calls:
                final_answer = res.content
                break

            normalized_calls = normalize_tool_calls(res.tool_calls)
            if not normalized_calls:
                final_answer = res.content
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": res.content or "",
                "tool_calls": res.tool_calls,
            }
            messages.append(assistant_msg)

            for call in normalized_calls:
                tool_name = call["name"]
                tool_args = call["arguments"]
                try:
                    outcome = self.tool_registry.execute(
                        tool_name,
                        tool_args,
                        conversation_id=conv_id,
                    )
                    if outcome.get("requires_confirmation"):
                        conf = outcome["confirmation"]
                        pending_confirmations.append(conf)
                        tool_payload = {
                            "status": "awaiting_user_approval",
                            "confirmation_id": conf["id"],
                            "message": outcome["message"],
                        }
                    else:
                        tool_payload = outcome["data"]
                        self._extract_sources_from_tool(tool_name, tool_payload, collected_sources)
                    executed_tools.append(
                        {
                            "name": tool_name,
                            "arguments": tool_args,
                            "status": outcome["status"],
                        }
                    )
                except (ToolValidationError, Exception) as exc:
                    tool_payload = {"error": str(exc)}
                    executed_tools.append(
                        {
                            "name": tool_name,
                            "arguments": tool_args,
                            "status": "error",
                            "error": str(exc),
                        }
                    )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": tool_name,
                        "content": json.dumps(tool_payload, ensure_ascii=False, default=str)[:9000],
                    }
                )

            if pending_confirmations:
                # Let the model produce a clear summary of what awaits approval, or build one directly
                if step == 5:
                    break
        else:
            if not final_answer:
                final_answer = "He completado las consultas en tu bóveda. Revisa los resultados y acciones propuestas."

        if not final_answer and pending_confirmations:
            lines = ["He preparado los siguientes cambios que requieren tu autorización antes de aplicarse:"]
            for c in pending_confirmations:
                lines.append(f"- **{c['tool_name']}**: {c['description']}")
            final_answer = "\n".join(lines)

        sources_list = list(collected_sources.values())[:10]
        self.context_manager.add_message(
            conv_id,
            "assistant",
            final_answer,
            sources=sources_list,
            tool_calls=executed_tools,
            model=model_used,
            tokens_used=total_tokens,
        )

        return {
            "ok": True,
            "request_id": request_id,
            "conversation_id": conv_id,
            "mode": "agent",
            "answer": final_answer,
            "sources": sources_list,
            "tool_calls": executed_tools,
            "pending_confirmations": pending_confirmations,
            "model_used": model_used,
            "tokens_used": total_tokens,
        }

    def resolve_confirmation(self, conf_id: str, approved: bool) -> dict[str, Any]:
        """Executes or rejects a pending Level 2/3 tool confirmation."""
        conf = self.permissions.get_confirmation(conf_id)
        if not conf:
            raise ValueError("Confirmación no encontrada.")
        if conf["status"] != "pending":
            raise ValueError(f"La confirmación ya fue procesada ({conf['status']}).")

        if not approved:
            self.permissions.mark_confirmation(conf_id, "rejected", {"rejected": True})
            if conf["conversation_id"] and self.context_manager.get_conversation(conf["conversation_id"]):
                self.context_manager.add_message(
                    conf["conversation_id"],
                    "assistant",
                    f"Operación `{conf['tool_name']}` cancelada por el usuario. No se modificó ningún archivo.",
                    model="permission-gate",
                )
            return {"ok": True, "status": "rejected", "id": conf_id}

        outcome = self.tool_registry.execute(
            conf["tool_name"],
            conf["args"],
            conversation_id=conf["conversation_id"],
            user_approved=True,
        )
        self.permissions.mark_confirmation(conf_id, "executed", outcome["data"])
        if conf["conversation_id"] and self.context_manager.get_conversation(conf["conversation_id"]):
            self.context_manager.add_message(
                conf["conversation_id"],
                "assistant",
                f"Operación aprobada y ejecutada: `{conf['tool_name']}`.\n\n```json\n{json.dumps(outcome['data'], ensure_ascii=False, indent=2)}\n```",
                model="permission-gate",
            )
        return {"ok": True, "status": "executed", "id": conf_id, "result": outcome["data"]}

    @staticmethod
    def _extract_sources_from_tool(
        tool_name: str,
        payload: dict[str, Any],
        collected: dict[str, dict[str, Any]],
    ) -> None:
        if tool_name == "read_note" and "path" in payload:
            p = str(payload["path"])
            collected[p] = {
                "note": payload.get("title", p),
                "path": p,
                "wikilink": payload.get("wikilink", ""),
                "heading": "",
                "excerpt": str(payload.get("content", ""))[:260],
                "method": "tool:read_note",
            }
        elif tool_name == "search_notes":
            for r in payload.get("results", []):
                p = str(r.get("path", ""))
                if p and p not in collected:
                    collected[p] = {
                        "note": r.get("title", p),
                        "path": p,
                        "wikilink": r.get("wikilink", ""),
                        "heading": "",
                        "excerpt": str(r.get("snippet", ""))[:260],
                        "method": "tool:search_notes",
                    }
        elif tool_name == "find_related_notes":
            for r in payload.get("related", []):
                p = str(r.get("path", ""))
                if p and p not in collected:
                    collected[p] = {
                        "note": r.get("title", p),
                        "path": p,
                        "wikilink": r.get("wikilink", ""),
                        "heading": "",
                        "excerpt": str(r.get("excerpt", ""))[:260],
                        "method": "tool:related",
                    }
