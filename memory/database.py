"""SQLite auxiliary index and storage manager for SECOND BRAIN AI.

Obsidian remains the single source of truth for knowledge notes.
SQLite stores the FTS5 index, metadata, links, tasks, conversations,
suggestions, AI response cache, automation logs, and settings.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Returns current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    """Thread-safe SQLite database wrapper with thread-local connection pooling and FTS5."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()
        self._init_schema()

    def _get_thread_conn(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.execute("SELECT 1")
                return conn
            except sqlite3.Error:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
                conn = None

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16000;")
        conn.execute("PRAGMA mmap_size=67108864;")
        self._local.conn = conn
        with self._conn_lock:
            self._connections.append(conn)
        return conn

    def close_all(self) -> None:
        with self._conn_lock:
            for c in self._connections:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._connections.clear()
        self._local = threading.local()

    @contextmanager
    def connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Yields a persistent thread-local SQLite connection, serializing writes cleanly."""
        if write:
            with self._write_lock:
                conn = self._get_thread_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    yield conn
                    if conn.in_transaction:
                        conn.execute("COMMIT;")
                except Exception:
                    try:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                    raise
        else:
            conn = self._get_thread_conn()
            yield conn

    def _init_schema(self) -> None:
        with self.connection(write=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    stem TEXT NOT NULL,
                    title TEXT NOT NULL,
                    folder TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    note_type TEXT NOT NULL DEFAULT 'note',
                    status TEXT NOT NULL DEFAULT 'active',
                    frontmatter_json TEXT NOT NULL DEFAULT '{}',
                    excerpt TEXT NOT NULL DEFAULT '',
                    word_count INTEGER NOT NULL DEFAULT 0,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    mtime REAL NOT NULL DEFAULT 0,
                    size INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    indexed_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_notes_stem ON notes(stem COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_notes_folder ON notes(folder);
                CREATE INDEX IF NOT EXISTS idx_notes_category ON notes(category);
                CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    path,
                    title,
                    tags_text,
                    content,
                    tokenize = 'unicode61 remove_diacritics 2'
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    heading TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    char_start INTEGER NOT NULL DEFAULT 0,
                    char_end INTEGER NOT NULL DEFAULT 0,
                    token_estimate INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_note_id ON chunks(note_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    path,
                    heading,
                    content,
                    tokenize = 'unicode61 remove_diacritics 2'
                );

                CREATE TABLE IF NOT EXISTS tags (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id INTEGER NOT NULL,
                    tag TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'inline',
                    FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_tags_tag ON tags(tag COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_tags_note_id ON tags(note_id);

                CREATE TABLE IF NOT EXISTS links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_note_id INTEGER NOT NULL,
                    source_path TEXT NOT NULL,
                    target_name TEXT NOT NULL,
                    target_path TEXT,
                    alias TEXT NOT NULL DEFAULT '',
                    context_snippet TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (source_note_id) REFERENCES notes(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_note_id);
                CREATE INDEX IF NOT EXISTS idx_links_target_path ON links(target_path);
                CREATE INDEX IF NOT EXISTS idx_links_target_name ON links(target_name COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    line_number INTEGER NOT NULL DEFAULT 1,
                    text TEXT NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0,
                    due_date TEXT NOT NULL DEFAULT '',
                    project_name TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_completed ON tasks(completed);
                CREATE INDEX IF NOT EXISTS idx_tasks_note_id ON tasks(note_id);

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'agent',
                    model TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    tool_calls_json TEXT NOT NULL DEFAULT '[]',
                    model TEXT NOT NULL DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);

                CREATE TABLE IF NOT EXISTS suggestions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    target_path TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.5,
                    proposed_action TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_suggestions_status ON suggestions(status);

                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_path TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    objectives_json TEXT NOT NULL DEFAULT '[]',
                    decisions_json TEXT NOT NULL DEFAULT '[]',
                    progress_log_json TEXT NOT NULL DEFAULT '[]',
                    last_activity_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_cache (
                    cache_key TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    operation TEXT NOT NULL DEFAULT 'chat',
                    prompt_hash TEXT NOT NULL,
                    related_paths_json TEXT NOT NULL DEFAULT '[]',
                    response_text TEXT NOT NULL,
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS automation_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_name TEXT NOT NULL,
                    trigger_type TEXT NOT NULL DEFAULT 'manual',
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    target_path TEXT NOT NULL,
                    backup_path TEXT NOT NULL DEFAULT '',
                    approved_by TEXT NOT NULL DEFAULT 'system',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_confirmations (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    description TEXT NOT NULL,
                    preview_diff TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vault_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_date TEXT NOT NULL UNIQUE,
                    total_notes INTEGER NOT NULL DEFAULT 0,
                    total_words INTEGER NOT NULL DEFAULT 0,
                    orphan_count INTEGER NOT NULL DEFAULT 0,
                    link_count INTEGER NOT NULL DEFAULT 0,
                    inbox_count INTEGER NOT NULL DEFAULT 0,
                    active_projects_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS embeddings (
                    chunk_id INTEGER PRIMARY KEY,
                    model_name TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    norm REAL NOT NULL DEFAULT 1.0,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (chunk_id) REFERENCES chunks(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS ai_relations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    relation_type TEXT NOT NULL DEFAULT 'relacionado',
                    reason TEXT NOT NULL DEFAULT '',
                    strength REAL NOT NULL DEFAULT 0.7,
                    model_used TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(source_path, target_path, relation_type)
                );

                CREATE INDEX IF NOT EXISTS idx_ai_rel_source ON ai_relations(source_path);
                CREATE INDEX IF NOT EXISTS idx_ai_rel_target ON ai_relations(target_path);

                CREATE TABLE IF NOT EXISTS background_jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    request_id TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status_updated ON background_jobs(status, updated_at DESC);
                """
            )
            self._seed_default_settings(conn)

    def _seed_default_settings(self, conn: sqlite3.Connection) -> None:
        defaults = {
            "automations": {
                "auto_index_on_change": True,
                "auto_daily_note": False,
                "auto_weekly_review": False,
                "auto_connection_scan": True,
                "auto_snapshot": True,
            },
            "search": {
                "enable_semantic": True,
                "hybrid_weight_fts": 0.65,
                "hybrid_weight_semantic": 0.35,
                "max_rag_chunks": 8,
                "max_rag_chars": 12000,
            },
            "permissions": {
                "auto_allow_safe_drafts": True,
                "require_confirm_overwrite": True,
                "require_confirm_destructive": True,
            },
            "daily_template": {
                "folder": "Diario",
                "template_path": "Plantillas/Daily Note.md",
            },
        }
        now = utc_now_iso()
        for key, value in defaults.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO settings(key, value_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )
        # Upgrade legacy untouched daily_template default so background jobs use Diario/ instead of recreating 04_DAILY/
        row = conn.execute("SELECT value_json FROM settings WHERE key = 'daily_template'").fetchone()
        if row:
            try:
                cur = json.loads(row["value_json"])
                if cur.get("folder") == "04_DAILY" and cur.get("template_path") in ("99_TEMPLATES/Daily Note.md", ""):
                    conn.execute(
                        "UPDATE settings SET value_json = ?, updated_at = ? WHERE key = 'daily_template'",
                        (json.dumps(defaults["daily_template"], ensure_ascii=False), now),
                    )
            except json.JSONDecodeError:
                pass

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connection() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        now = utc_now_iso()
        with self.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO settings(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )

    def log_automation(
        self,
        job_name: str,
        status: str,
        summary: str,
        trigger_type: str = "manual",
        details: dict[str, Any] | None = None,
    ) -> None:
        with self.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO automation_logs(job_name, trigger_type, status, summary, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job_name,
                    trigger_type,
                    status,
                    summary,
                    json.dumps(details or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def log_audit(
        self,
        action: str,
        level: int,
        target_path: str,
        backup_path: str = "",
        approved_by: str = "user",
        details: dict[str, Any] | None = None,
    ) -> None:
        with self.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO audit_logs(action, level, target_path, backup_path, approved_by, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action,
                    level,
                    target_path,
                    backup_path,
                    approved_by,
                    json.dumps(details or {}, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def get_cached_ai(self, cache_key: str) -> str | None:
        now = utc_now_iso()
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT response_text, expires_at FROM ai_cache
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] and row["expires_at"] < now:
                return None
            return str(row["response_text"])

    def set_cached_ai(
        self,
        cache_key: str,
        model: str,
        operation: str,
        prompt_hash: str,
        response_text: str,
        related_paths: list[str] | None = None,
        tokens_used: int = 0,
        expires_at: str = "",
    ) -> None:
        with self.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO ai_cache(
                    cache_key, model, operation, prompt_hash, related_paths_json,
                    response_text, tokens_used, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    response_text=excluded.response_text,
                    tokens_used=excluded.tokens_used,
                    created_at=excluded.created_at,
                    expires_at=excluded.expires_at
                """,
                (
                    cache_key,
                    model,
                    operation,
                    prompt_hash,
                    json.dumps(related_paths or [], ensure_ascii=False),
                    response_text,
                    tokens_used,
                    utc_now_iso(),
                    expires_at,
                ),
            )

    def invalidate_cache_for_path(self, rel_path: str) -> int:
        """Removes cached AI responses that depended on a modified note path."""
        pattern = f'%"{rel_path}"%'
        with self.connection(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM ai_cache WHERE related_paths_json LIKE ?",
                (pattern,),
            )
            return cur.rowcount

    def clear_ai_cache(self) -> int:
        with self.connection(write=True) as conn:
            cur = conn.execute("DELETE FROM ai_cache")
            return cur.rowcount
