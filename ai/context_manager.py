"""Conversational memory stored in SQLite (distinct from Obsidian knowledge notes)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from memory.database import Database, utc_now_iso


class ContextManager:
    """Manages local conversation threads, message history, and context window budgeting."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create_conversation(self, title: str = "Nueva conversación", mode: str = "agent", model: str = "") -> dict[str, Any]:
        conv_id = uuid.uuid4().hex[:16]
        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO conversations(id, title, mode, model, summary, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', ?, ?)
                """,
                (conv_id, title[:120], mode, model, now, now),
            )
        return {
            "id": conv_id,
            "title": title[:120],
            "mode": mode,
            "model": model,
            "summary": "",
            "created_at": now,
            "updated_at": now,
        }

    def list_conversations(self, limit: int = 40) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.title, c.mode, c.model, c.summary, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
                FROM conversations c
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if not row:
                return None
            msgs = conn.execute(
                """
                SELECT id, role, content, sources_json, tool_calls_json, model, tokens_used, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()

        formatted_msgs = []
        for m in msgs:
            try:
                sources = json.loads(m["sources_json"])
            except Exception:
                sources = []
            try:
                tool_calls = json.loads(m["tool_calls_json"])
            except Exception:
                tool_calls = []
            formatted_msgs.append(
                {
                    "id": int(m["id"]),
                    "role": str(m["role"]),
                    "content": str(m["content"]),
                    "sources": sources,
                    "tool_calls": tool_calls,
                    "model": str(m["model"]),
                    "tokens_used": int(m["tokens_used"]),
                    "created_at": str(m["created_at"]),
                }
            )
        conv = dict(row)
        conv["messages"] = formatted_msgs
        return conv

    def delete_conversation(self, conversation_id: str) -> bool:
        with self.db.connection(write=True) as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            return cur.rowcount > 0

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        sources: list[dict[str, Any]] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        model: str = "",
        tokens_used: int = 0,
    ) -> int:
        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO messages(
                    conversation_id, role, content, sources_json, tool_calls_json,
                    model, tokens_used, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    role,
                    content,
                    json.dumps(sources or [], ensure_ascii=False),
                    json.dumps(tool_calls or [], ensure_ascii=False),
                    model,
                    tokens_used,
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ?, model = COALESCE(NULLIF(?, ''), model) WHERE id = ?",
                (now, model, conversation_id),
            )
            # Auto-title new conversations from first user message
            if role == "user":
                row = conn.execute("SELECT title FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
                if row and row["title"] in {"Nueva conversación", "Nuevo chat"}:
                    short_title = " ".join(content.strip().split())[:65]
                    if short_title:
                        conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (short_title, conversation_id))
            return int(cur.lastrowid)

    def build_model_history(self, conversation_id: str, max_messages: int = 12, max_chars: int = 9000) -> list[dict[str, str]]:
        """Builds recent conversation history bounded by message count and character budget."""
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT role, content FROM messages
                WHERE conversation_id = ? AND role IN ('user', 'assistant')
                ORDER BY id DESC
                LIMIT ?
                """,
                (conversation_id, max_messages),
            ).fetchall()

        history: list[dict[str, str]] = []
        used = 0
        for row in rows:
            txt = str(row["content"])
            if used + len(txt) > max_chars and history:
                break
            history.append({"role": str(row["role"]), "content": txt})
            used += len(txt)
        history.reverse()
        return history

    def search_past_conversations(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Allows the agent to consult prior local conversations without mixing them into Obsidian."""
        like = f"%{query.strip()}%"
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.title, m.role, m.content, m.created_at
                FROM messages m
                JOIN conversations c ON c.id = m.conversation_id
                WHERE m.content LIKE ? OR c.title LIKE ?
                ORDER BY m.id DESC
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
        return [
            {
                "conversation_id": str(r["id"]),
                "title": str(r["title"]),
                "role": str(r["role"]),
                "excerpt": str(r["content"])[:260],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]
