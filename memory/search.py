"""Hybrid Personal Search Engine (SQLite FTS5 + tags + properties + links + semantic)."""

from __future__ import annotations

import json
import re
from typing import Any

from memory.database import Database
from memory.embeddings import LocalEmbeddingEngine

_QUERY_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_-]{2,}", re.UNICODE)

SPANISH_STOPWORDS = {
    "de", "la", "que", "el", "en", "y", "a", "los", "del", "se", "las", "por", "un",
    "para", "con", "no", "una", "su", "al", "lo", "como", "mas", "más", "pero", "sus",
    "le", "ya", "o", "este", "sí", "si", "porque", "esta", "entre", "cuando", "muy",
    "sin", "sobre", "también", "me", "hasta", "hay", "donde", "quien", "desde", "todo",
    "nos", "durante", "todos", "uno", "les", "ni", "contra", "otros", "ese", "eso",
    "ante", "ellos", "e", "esto", "mí", "antes", "algunos", "qué", "unos", "yo", "otro",
    "otras", "otra", "él", "tanto", "esa", "estos", "mucho", "quienes", "nada", "muchos",
    "cual", "poco", "ella", "estar", "estas", "algunas", "algo", "nosotros", "mi", "mis",
    "tengo", "nota", "notas", "busca", "buscar", "encuentra", "encontrar", "donde", "dónde",
    "hablaba", "sobre", "acerca", "cuales", "cuáles", "cómo", "cuándo", "cuán", "quién", "quiénes",
    "the", "and", "for", "with", "about",
}


def extract_search_terms(query: str) -> list[str]:
    """Extracts meaningful keywords from a natural-language query."""
    words = _QUERY_WORD_RE.findall(query.lower())
    filtered = [w for w in words if w not in SPANISH_STOPWORDS and len(w) >= 2]
    return filtered or words


def build_fts_query(query: str, mode: str = "or") -> str:
    """Safely converts user input into a valid FTS5 MATCH expression."""
    terms = extract_search_terms(query)
    if not terms:
        return ""
    safe_terms = [f'"{t.replace(chr(34), "")}"*' for t in terms[:10]]
    joiner = " AND " if mode == "and" else " OR "
    return joiner.join(safe_terms)


class SearchEngine:
    """Combines FTS5 full-text search, tag/folder/property filters, and optional semantic ranking."""

    def __init__(self, db: Database, embeddings: LocalEmbeddingEngine | None = None) -> None:
        self.db = db
        self.embeddings = embeddings

    def search(
        self,
        query: str = "",
        *,
        tag: str = "",
        folder: str = "",
        category: str = "",
        property_key: str = "",
        property_value: str = "",
        use_semantic: bool = True,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Executes hybrid multi-criteria search across the Obsidian index."""
        scores: dict[str, dict[str, Any]] = {}
        raw_q = query.strip()
        hash_tokens = [m.lower() for m in re.findall(r"(?<![A-Za-z0-9_/#&])#([A-Za-zÀ-ÿ0-9_-]+(?:/[A-Za-zÀ-ÿ0-9_-]+)*)", raw_q)]
        effective_q = re.sub(r"(?<![A-Za-z0-9_/#&])#[A-Za-zÀ-ÿ0-9_-]+(?:/[A-Za-zÀ-ÿ0-9_-]+)*", " ", raw_q).strip()
        tag_only_query = bool(hash_tokens and not effective_q and not tag.strip())
        search_q = raw_q.lstrip("#") if tag_only_query else raw_q

        with self.db.connection() as conn:
            # 1. Exact & prefix match against Obsidian tags table whenever query references tags or keywords
            if raw_q:
                tag_candidates = list(dict.fromkeys(hash_tokens + ([t.lower() for t in extract_search_terms(raw_q)[:5]] if not tag_only_query else [])))
                for tc in tag_candidates:
                    if not tc:
                        continue
                    try:
                        tag_rows = conn.execute(
                            """
                            SELECT DISTINCT n.id, n.path, n.stem, n.title, n.folder, n.category,
                                   n.note_type, n.status, n.excerpt, n.word_count, n.updated_at,
                                   n.frontmatter_json, t.tag
                            FROM tags t
                            JOIN notes n ON n.id = t.note_id
                            WHERE LOWER(t.tag) = ? OR LOWER(t.tag) LIKE ? OR LOWER(t.tag) LIKE ?
                            LIMIT ?
                            """,
                            (tc, f"{tc}/%", f"%{tc}%", limit * 2),
                        ).fetchall()
                        for trow in tag_rows:
                            p = str(trow["path"])
                            exact = str(trow["tag"]).lower() == tc or str(trow["tag"]).lower().startswith(f"{tc}/")
                            boost_val = 2.0 if exact else 1.15
                            entry = scores.setdefault(
                                p,
                                self._row_to_result(conn, trow, match_snippet=f"#{trow['tag']}"),
                            )
                            entry["fts_score"] = max(entry.get("fts_score", 0.0), boost_val)
                    except Exception:
                        pass

            # 2. FTS5 search on notes
            if search_q:
                fts_or = build_fts_query(search_q, mode="or")
                fts_and = build_fts_query(search_q, mode="and")
                for boost, fts_expr in [(1.5, fts_and), (1.0, fts_or)]:
                    if not fts_expr:
                        continue
                    try:
                        rows = conn.execute(
                            """
                            SELECT n.id, n.path, n.stem, n.title, n.folder, n.category,
                                   n.note_type, n.status, n.excerpt, n.word_count, n.updated_at,
                                   n.frontmatter_json,
                                   snippet(notes_fts, 3, '[[', ']]', '...', 24) AS match_snippet,
                                   bm25(notes_fts, 1.5, 4.0, 2.5, 1.0) AS rank_score
                            FROM notes_fts
                            JOIN notes n ON n.id = notes_fts.rowid
                            WHERE notes_fts MATCH ?
                            ORDER BY rank_score
                            LIMIT ?
                            """,
                            (fts_expr, limit * 2),
                        ).fetchall()
                        for idx, row in enumerate(rows):
                            p = str(row["path"])
                            recency_or_rank = boost / (1.0 + idx * 0.25)
                            entry = scores.setdefault(
                                p,
                                self._row_to_result(conn, row, match_snippet=row["match_snippet"]),
                            )
                            entry["fts_score"] = max(entry.get("fts_score", 0.0), recency_or_rank)
                            if row["match_snippet"] and not entry.get("match_snippet"):
                                entry["match_snippet"] = row["match_snippet"]
                    except Exception:
                        pass

                # Direct LIKE fallback for exact substrings / punctuation
                like_term = f"%{search_q}%"
                like_rows = conn.execute(
                    """
                    SELECT id, path, stem, title, folder, category, note_type, status,
                           excerpt, word_count, updated_at, frontmatter_json
                    FROM notes
                    WHERE title LIKE ? OR path LIKE ? OR excerpt LIKE ?
                    LIMIT ?
                    """,
                    (like_term, like_term, like_term, limit),
                ).fetchall()
                for row in like_rows:
                    p = str(row["path"])
                    entry = scores.setdefault(p, self._row_to_result(conn, row))
                    entry["fts_score"] = max(entry.get("fts_score", 0.0), 0.7)

            else:
                # Filter-only listing when query is empty
                rows = conn.execute(
                    """
                    SELECT id, path, stem, title, folder, category, note_type, status,
                           excerpt, word_count, updated_at, frontmatter_json
                    FROM notes
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (limit * 3,),
                ).fetchall()
                for row in rows:
                    p = str(row["path"])
                    scores[p] = self._row_to_result(conn, row)
                    scores[p]["fts_score"] = 0.5

        # 3. Optional local semantic search (skipped for pure explicit #tag filter queries)
        if search_q and not tag_only_query and use_semantic and self.embeddings is not None:
            sem_hits = self.embeddings.semantic_search_chunks(query, top_k=limit * 2)
            with self.db.connection() as conn:
                for hit in sem_hits:
                    p = hit["path"]
                    if p not in scores:
                        row = conn.execute(
                            """
                            SELECT id, path, stem, title, folder, category, note_type, status,
                                   excerpt, word_count, updated_at, frontmatter_json
                            FROM notes WHERE path = ?
                            """,
                            (p,),
                        ).fetchone()
                        if not row:
                            continue
                        scores[p] = self._row_to_result(conn, row, match_snippet=hit["content"][:220])
                    scores[p]["semantic_score"] = max(scores[p].get("semantic_score", 0.0), hit["score"])

        # 3. Batch-populate tags and backlinks once for all matched results
        if scores:
            with self.db.connection() as conn:
                id_map = {item["id"]: item for item in scores.values()}
                path_map = {item["path"]: item for item in scores.values()}
                id_ph = ",".join("?" for _ in id_map)
                path_ph = ",".join("?" for _ in path_map)
                for tr in conn.execute(
                    f"SELECT note_id, tag FROM tags WHERE note_id IN ({id_ph})",
                    tuple(id_map.keys()),
                ).fetchall():
                    id_map[int(tr["note_id"])]["tags"].append(str(tr["tag"]))
                for br in conn.execute(
                    f"SELECT target_path, COUNT(DISTINCT source_path) AS c FROM links WHERE target_path IN ({path_ph}) GROUP BY target_path",
                    tuple(path_map.keys()),
                ).fetchall():
                    if str(br["target_path"]) in path_map:
                        path_map[str(br["target_path"])]["backlink_count"] = int(br["c"])

        # 4. Apply structural filters (tag, folder, category, frontmatter property)
        filtered_results: list[dict[str, Any]] = []
        tag_norm = tag.lstrip("#").strip().lower()
        folder_norm = folder.replace("\\", "/").strip().strip("/").lower()
        cat_norm = category.strip().lower()
        prop_k = property_key.strip().lower()
        prop_v = property_value.strip().lower()

        for item in scores.values():
            if tag_norm and not any(t.lower() == tag_norm or t.lower().startswith(f"{tag_norm}/") for t in item["tags"]):
                continue
            if folder_norm and not item["folder"].lower().startswith(folder_norm):
                continue
            if cat_norm and item["category"].lower() != cat_norm:
                continue
            if prop_k:
                fm_lower = {str(k).lower(): v for k, v in item["frontmatter"].items()}
                if prop_k not in fm_lower:
                    continue
                if prop_v and prop_v not in str(fm_lower[prop_k]).lower():
                    continue

            combined = item.get("fts_score", 0.0) * 0.65 + item.get("semantic_score", 0.0) * 0.35
            item["score"] = round(combined, 4)
            filtered_results.append(item)

        filtered_results.sort(key=lambda r: (r["score"], r["updated_at"]), reverse=True)
        return filtered_results[:limit]

    def _row_to_result(self, _conn: Any, row: Any, match_snippet: str = "") -> dict[str, Any]:
        note_id = int(row["id"])
        try:
            fm = json.loads(row["frontmatter_json"]) if row["frontmatter_json"] else {}
        except Exception:
            fm = {}
        return {
            "id": note_id,
            "path": str(row["path"]),
            "stem": str(row["stem"]),
            "title": str(row["title"]),
            "wikilink": f"[[{row['stem']}]]",
            "folder": str(row["folder"]),
            "category": str(row["category"]),
            "note_type": str(row["note_type"]),
            "status": str(row["status"]),
            "excerpt": str(row["excerpt"]),
            "match_snippet": str(match_snippet or row["excerpt"]),
            "word_count": int(row["word_count"]),
            "updated_at": str(row["updated_at"]),
            "tags": [],
            "backlink_count": 0,
            "frontmatter": fm,
            "fts_score": 0.0,
            "semantic_score": 0.0,
            "score": 0.0,
        }
