"""Incremental vault indexer with heading-aware chunking and FTS5 sync."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from memory.database import Database, utc_now_iso
from memory.vault_manager import ParsedNote, VaultManager

logger = logging.getLogger("second_brain.indexer")

_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


@dataclass
class IndexStats:
    """Summary of an indexing pass."""

    total_files: int = 0
    added: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    errors: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_files": self.total_files,
            "added": self.added,
            "updated": self.updated,
            "deleted": self.deleted,
            "unchanged": self.unchanged,
            "errors": self.errors or [],
        }


def chunk_markdown(body: str, title: str, max_chars: int = 900, overlap_chars: int = 120) -> list[dict[str, Any]]:
    """Splits Markdown body into heading-aware chunks for precise RAG retrieval."""
    if not body.strip():
        return [
            {
                "chunk_index": 0,
                "heading": title,
                "content": title,
                "char_start": 0,
                "char_end": len(title),
                "token_estimate": max(1, len(title) // 4),
            }
        ]

    sections: list[tuple[str, str, int]] = []
    current_heading = title
    current_lines: list[str] = []
    section_start = 0
    cursor = 0

    for line in body.splitlines(keepends=True):
        h_match = _HEADING_LINE_RE.match(line.strip())
        if h_match:
            section_text = "".join(current_lines).strip()
            if section_text:
                sections.append((current_heading, section_text, section_start))
            current_heading = h_match.group(2).strip()
            current_lines = [line]
            section_start = cursor
        else:
            current_lines.append(line)
        cursor += len(line)

    trailing = "".join(current_lines).strip()
    if trailing:
        sections.append((current_heading, trailing, section_start))

    chunks: list[dict[str, Any]] = []
    chunk_idx = 0
    for heading, sec_text, sec_offset in sections:
        if len(sec_text) <= max_chars:
            chunks.append(
                {
                    "chunk_index": chunk_idx,
                    "heading": heading,
                    "content": sec_text,
                    "char_start": sec_offset,
                    "char_end": sec_offset + len(sec_text),
                    "token_estimate": max(1, len(sec_text) // 4),
                }
            )
            chunk_idx += 1
            continue

        # Split oversized section by paragraph or sliding window
        start = 0
        while start < len(sec_text):
            end = min(len(sec_text), start + max_chars)
            if end < len(sec_text):
                split_pos = sec_text.rfind("\n\n", start + max_chars // 2, end)
                if split_pos == -1:
                    split_pos = sec_text.rfind("\n", start + max_chars // 2, end)
                if split_pos == -1:
                    split_pos = sec_text.rfind(" ", start + max_chars // 2, end)
                if split_pos > start:
                    end = split_pos
            piece = sec_text[start:end].strip()
            if piece:
                chunks.append(
                    {
                        "chunk_index": chunk_idx,
                        "heading": heading,
                        "content": piece,
                        "char_start": sec_offset + start,
                        "char_end": sec_offset + end,
                        "token_estimate": max(1, len(piece) // 4),
                    }
                )
                chunk_idx += 1
            if end >= len(sec_text):
                break
            start = max(end - overlap_chars, start + 1)

    return chunks


class VaultIndexer:
    """Maintains incremental synchronization between Obsidian files and SQLite index."""

    def __init__(self, vault: VaultManager, db: Database, on_change: Any = None) -> None:
        self.vault = vault
        self.db = db
        self.on_change = on_change
        self.revision = 0

    def sync_incremental(self) -> IndexStats:
        """Scans the vault and updates only new, modified, or deleted Markdown files."""
        stats = IndexStats(errors=[])
        if not self.vault.is_configured():
            return stats

        disk_files = self.vault.iter_note_files()
        stats.total_files = len(disk_files)
        disk_map: dict[str, Path] = {self.vault.to_rel_path(p): p for p in disk_files}

        with self.db.connection() as conn:
            existing_rows = conn.execute(
                "SELECT id, path, mtime, size, content_hash FROM notes"
            ).fetchall()
        existing_map = {row["path"]: dict(row) for row in existing_rows}

        deleted_paths = [p for p in existing_map if p not in disk_map]
        changed_paths: list[str] = []

        for rel_path, file_path in disk_map.items():
            prev = existing_map.get(rel_path)
            if not prev:
                changed_paths.append(rel_path)
                continue
            try:
                st = file_path.stat()
            except OSError as exc:
                stats.errors.append(f"{rel_path}: {exc}")
                continue
            if abs(float(prev["mtime"]) - st.st_mtime) > 1e-4 or int(prev["size"]) != st.st_size:
                changed_paths.append(rel_path)
            else:
                stats.unchanged += 1

        if not deleted_paths and not changed_paths:
            return stats

        with self.db.connection(write=True) as conn:
            for rel_path in deleted_paths:
                self._delete_note_record(conn, rel_path)
                stats.deleted += 1

            for rel_path in changed_paths:
                try:
                    parsed = self.vault.parse_note(rel_path)
                except Exception as exc:
                    stats.errors.append(f"{rel_path}: {exc}")
                    continue

                prev = existing_map.get(rel_path)
                if prev and prev["content_hash"] == parsed.content_hash:
                    # Only timestamp/size changed, content identical
                    conn.execute(
                        "UPDATE notes SET mtime = ?, size = ?, indexed_at = ? WHERE id = ?",
                        (parsed.mtime, parsed.size, utc_now_iso(), prev["id"]),
                    )
                    stats.unchanged += 1
                    continue

                was_existing = prev is not None
                self._upsert_parsed_note(conn, parsed)
                if was_existing:
                    stats.updated += 1
                    conn.execute(
                        "DELETE FROM ai_cache WHERE related_paths_json LIKE ?",
                        (f'%"{rel_path}"%',),
                    )
                else:
                    stats.added += 1

            self._resolve_wikilinks(conn)
            self._sync_projects_table(conn)

        if stats.added or stats.updated or stats.deleted:
            self.revision += 1
            if self.on_change:
                self.on_change()

        logger.info(
            "Incremental sync: total=%d added=%d updated=%d deleted=%d unchanged=%d",
            stats.total_files,
            stats.added,
            stats.updated,
            stats.deleted,
            stats.unchanged,
        )
        return stats

    def index_single_file(self, rel_path: str) -> None:
        """Indexes or refreshes a single note file immediately."""
        if not self.vault.is_configured():
            return
        try:
            target = self.vault.resolve_safe_path(rel_path, allow_missing=True)
        except Exception as exc:
            logger.warning("Skipping invalid path in index_single_file(%s): %s", rel_path, exc)
            return

        norm = rel_path.replace("\\", "/").strip().lstrip("/")
        with self.db.connection(write=True) as conn:
            if not target.exists():
                self._delete_note_record(conn, norm)
            elif target.suffix.lower() in {".md", ".markdown"}:
                parsed = self.vault.parse_note(norm)
                self._upsert_parsed_note(conn, parsed)
                conn.execute(
                    "DELETE FROM ai_cache WHERE related_paths_json LIKE ?",
                    (f'%"{parsed.rel_path}"%',),
                )
            self._resolve_wikilinks(conn)
            self._sync_projects_table(conn)

        self._mark_changed()

    def remove_single_file(self, rel_path: str) -> None:
        """Removes a deleted note from the SQLite index."""
        norm = rel_path.replace("\\", "/").strip().lstrip("/")
        with self.db.connection(write=True) as conn:
            self._delete_note_record(conn, norm)
            self._resolve_wikilinks(conn)
            self._sync_projects_table(conn)

        self._mark_changed()

    def _mark_changed(self) -> None:
        self.revision += 1
        if self.on_change:
            self.on_change()

    def rebuild_index(self) -> IndexStats:
        """Completely rebuilds the SQLite knowledge index from the Obsidian vault."""
        with self.db.connection(write=True) as conn:
            conn.execute("DELETE FROM chunks_fts")
            conn.execute("DELETE FROM notes_fts")
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM tags")
            conn.execute("DELETE FROM links")
            conn.execute("DELETE FROM tasks")
            conn.execute("DELETE FROM notes")
        res = self.sync_incremental()
        self._mark_changed()
        return res

    def _delete_note_record(self, conn: sqlite3.Connection, rel_path: str) -> None:
        row = conn.execute("SELECT id FROM notes WHERE path = ?", (rel_path,)).fetchone()
        if not row:
            return
        note_id = row["id"]
        conn.execute("DELETE FROM notes_fts WHERE rowid = ?", (note_id,))
        chunk_ids = conn.execute("SELECT id FROM chunks WHERE note_id = ?", (note_id,)).fetchall()
        for c in chunk_ids:
            conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (c["id"],))
        conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))

    def _upsert_parsed_note(self, conn: sqlite3.Connection, note: ParsedNote) -> int:
        now = utc_now_iso()
        existing = conn.execute("SELECT id FROM notes WHERE path = ?", (note.rel_path,)).fetchone()

        if existing:
            note_id = int(existing["id"])
            conn.execute(
                """
                UPDATE notes SET
                    stem = ?, title = ?, folder = ?, category = ?, note_type = ?, status = ?,
                    frontmatter_json = ?, excerpt = ?, word_count = ?, char_count = ?,
                    mtime = ?, size = ?, content_hash = ?, created_at = ?, updated_at = ?, indexed_at = ?
                WHERE id = ?
                """,
                (
                    note.stem,
                    note.title,
                    note.folder,
                    note.category,
                    note.note_type,
                    note.status,
                    json.dumps(note.frontmatter, ensure_ascii=False, default=str),
                    note.excerpt,
                    note.word_count,
                    note.char_count,
                    note.mtime,
                    note.size,
                    note.content_hash,
                    note.created_at,
                    note.updated_at,
                    now,
                    note_id,
                ),
            )
            conn.execute("DELETE FROM notes_fts WHERE rowid = ?", (note_id,))
            old_chunks = conn.execute("SELECT id FROM chunks WHERE note_id = ?", (note_id,)).fetchall()
            for c in old_chunks:
                conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (c["id"],))
            conn.execute("DELETE FROM chunks WHERE note_id = ?", (note_id,))
            conn.execute("DELETE FROM tags WHERE note_id = ?", (note_id,))
            conn.execute("DELETE FROM links WHERE source_note_id = ?", (note_id,))
            conn.execute("DELETE FROM tasks WHERE note_id = ?", (note_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO notes(
                    path, stem, title, folder, category, note_type, status, frontmatter_json,
                    excerpt, word_count, char_count, mtime, size, content_hash,
                    created_at, updated_at, indexed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note.rel_path,
                    note.stem,
                    note.title,
                    note.folder,
                    note.category,
                    note.note_type,
                    note.status,
                    json.dumps(note.frontmatter, ensure_ascii=False, default=str),
                    note.excerpt,
                    note.word_count,
                    note.char_count,
                    note.mtime,
                    note.size,
                    note.content_hash,
                    note.created_at,
                    note.updated_at,
                    now,
                ),
            )
            note_id = int(cur.lastrowid)

        tags_list = [t for t, _ in note.tags]
        fm_extra_terms: list[str] = []
        for k in ("description", "aliases", "keywords"):
            val = note.frontmatter.get(k)
            if isinstance(val, list):
                fm_extra_terms.extend(str(x) for x in val)
            elif val:
                fm_extra_terms.append(str(val))
        tags_text = " ".join(tags_list + fm_extra_terms)
        conn.execute(
            "INSERT INTO notes_fts(rowid, path, title, tags_text, content) VALUES (?, ?, ?, ?, ?)",
            (note_id, note.rel_path, note.title, tags_text, note.body),
        )

        # Insert chunks + FTS5
        for chunk in chunk_markdown(note.body, note.title):
            c_cur = conn.execute(
                """
                INSERT INTO chunks(note_id, path, chunk_index, heading, content, char_start, char_end, token_estimate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note_id,
                    note.rel_path,
                    chunk["chunk_index"],
                    chunk["heading"],
                    chunk["content"],
                    chunk["char_start"],
                    chunk["char_end"],
                    chunk["token_estimate"],
                ),
            )
            chunk_id = int(c_cur.lastrowid)
            conn.execute(
                "INSERT INTO chunks_fts(rowid, path, heading, content) VALUES (?, ?, ?, ?)",
                (chunk_id, note.rel_path, chunk["heading"], chunk["content"]),
            )

        # Insert tags, wikilinks, and tasks in bulk executemany batches
        if note.tags:
            conn.executemany(
                "INSERT INTO tags(note_id, tag, source) VALUES (?, ?, ?)",
                [(note_id, tag, src) for tag, src in note.tags],
            )

        if note.wikilinks:
            conn.executemany(
                """
                INSERT INTO links(source_note_id, source_path, target_name, target_path, alias, context_snippet)
                VALUES (?, ?, ?, NULL, ?, ?)
                """,
                [(note_id, note.rel_path, wl["target_name"], wl["alias"], wl["context_snippet"]) for wl in note.wikilinks],
            )

        if note.tasks:
            project_name = note.title if note.category == "projects" else ""
            conn.executemany(
                """
                INSERT INTO tasks(note_id, path, line_number, text, completed, due_date, project_name)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        note_id,
                        note.rel_path,
                        task["line_number"],
                        task["text"],
                        1 if task["completed"] else 0,
                        task["due_date"],
                        project_name,
                    )
                    for task in note.tasks
                ],
            )

        return note_id

    def _resolve_wikilinks(self, conn: sqlite3.Connection) -> None:
        """Resolves [[target]] names against indexed notes (only updating changed target_paths)."""
        all_notes = conn.execute("SELECT path, stem, title FROM notes").fetchall()
        by_path_no_ext: dict[str, str] = {}
        by_stem: dict[str, str] = {}
        by_title: dict[str, str] = {}

        for row in all_notes:
            path = str(row["path"])
            no_ext = path[:-3] if path.lower().endswith(".md") else path
            by_path_no_ext[no_ext.lower()] = path
            by_stem.setdefault(str(row["stem"]).lower(), path)
            by_title.setdefault(str(row["title"]).lower(), path)

        links = conn.execute("SELECT id, target_name, target_path FROM links").fetchall()
        updates: list[tuple[str | None, int]] = []
        for lnk in links:
            raw_target = str(lnk["target_name"]).replace("\\", "/").strip()
            no_ext = raw_target[:-3] if raw_target.lower().endswith(".md") else raw_target
            key = no_ext.lower()
            resolved = by_path_no_ext.get(key) or by_stem.get(key.rsplit("/", 1)[-1]) or by_title.get(key)
            if resolved != lnk["target_path"]:
                updates.append((resolved, int(lnk["id"])))
        if updates:
            conn.executemany("UPDATE links SET target_path = ? WHERE id = ?", updates)

    def _sync_projects_table(self, conn: sqlite3.Connection) -> None:
        """Synchronizes project notes into the projects table without overwriting Markdown truth."""
        rows = conn.execute(
            """
            SELECT DISTINCT n.path, n.title, n.status, n.excerpt, n.frontmatter_json, n.created_at, n.updated_at
            FROM notes n
            LEFT JOIN tags t ON t.note_id = n.id
            WHERE n.category = 'projects'
               OR LOWER(n.note_type) IN ('project', 'proyecto')
               OR LOWER(COALESCE(t.tag, '')) IN ('proyecto', 'project')
            """
        ).fetchall()

        active_paths: set[str] = set()
        for row in rows:
            path = str(row["path"])
            active_paths.add(path)
            try:
                fm = json.loads(row["frontmatter_json"])
            except Exception:
                fm = {}
            description = str(fm.get("description") or row["excerpt"] or "").strip()
            status = str(fm.get("status") or row["status"] or "active").strip().lower()
            objectives = fm.get("objectives") if isinstance(fm.get("objectives"), list) else []
            decisions = fm.get("decisions") if isinstance(fm.get("decisions"), list) else []
            progress = fm.get("progress") if isinstance(fm.get("progress"), list) else []

            conn.execute(
                """
                INSERT INTO projects(
                    note_path, name, description, status, objectives_json, decisions_json,
                    progress_log_json, last_activity_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(note_path) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    status = excluded.status,
                    objectives_json = excluded.objectives_json,
                    decisions_json = excluded.decisions_json,
                    progress_log_json = excluded.progress_log_json,
                    last_activity_at = excluded.last_activity_at,
                    updated_at = excluded.updated_at
                """,
                (
                    path,
                    row["title"],
                    description,
                    status,
                    json.dumps(objectives, ensure_ascii=False, default=str),
                    json.dumps(decisions, ensure_ascii=False, default=str),
                    json.dumps(progress, ensure_ascii=False, default=str),
                    row["updated_at"],
                    row["created_at"],
                    row["updated_at"],
                ),
            )

        if active_paths:
            placeholders = ",".join("?" for _ in active_paths)
            conn.execute(
                f"DELETE FROM projects WHERE note_path NOT IN ({placeholders})",
                tuple(active_paths),
            )
        else:
            conn.execute("DELETE FROM projects")
