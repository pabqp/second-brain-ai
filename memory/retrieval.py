"""RAG Retrieval Engine: selects relevant note chunks and formats grounded source context."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from memory.database import Database
from memory.embeddings import LocalEmbeddingEngine
from memory.search import build_fts_query, extract_search_terms


@dataclass
class RetrievedChunk:
    """A grounded knowledge chunk returned by local retrieval."""

    note_id: int
    path: str
    title: str
    wikilink: str
    heading: str
    content: str
    score: float
    method: str

    def to_source_dict(self) -> dict[str, Any]:
        return {
            "note": self.title,
            "path": self.path,
            "wikilink": self.wikilink,
            "heading": self.heading,
            "excerpt": self.content[:280].strip(),
            "score": round(self.score, 4),
            "method": self.method,
        }


@dataclass
class RetrievalResult:
    """Bundled retrieval output ready for OpenRouter context injection and UI source display."""

    query: str
    terms: list[str] = field(default_factory=list)
    chunks: list[RetrievedChunk] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    context_text: str = ""
    total_chars: int = 0


class RetrievalEngine:
    """Performs two-level retrieval (FTS5 + optional local semantic search) for RAG."""

    def __init__(self, db: Database, embeddings: LocalEmbeddingEngine | None = None) -> None:
        self.db = db
        self.embeddings = embeddings

    def retrieve(
        self,
        query: str,
        *,
        max_chunks: int = 6,
        max_chars: int = 8500,
        use_semantic: bool = True,
    ) -> RetrievalResult:
        """Finds the most relevant chunks from SQLite without sending the entire vault."""
        terms = extract_search_terms(query)
        candidates: dict[int, RetrievedChunk] = {}

        with self.db.connection() as conn:
            # Level 1: FTS5 chunk matching
            for boost, mode in [(1.5, "and"), (1.0, "or")]:
                fts_expr = build_fts_query(query, mode=mode)
                if not fts_expr:
                    continue
                try:
                    rows = conn.execute(
                        """
                        SELECT c.id AS chunk_id, c.note_id, c.path, c.heading, c.content,
                               n.title, n.stem, bm25(chunks_fts, 1.0, 2.5, 1.0) AS rank_score
                        FROM chunks_fts
                        JOIN chunks c ON c.id = chunks_fts.rowid
                        JOIN notes n ON n.id = c.note_id
                        WHERE chunks_fts MATCH ?
                        ORDER BY rank_score
                        LIMIT ?
                        """,
                        (fts_expr, max_chunks * 2),
                    ).fetchall()
                    for idx, row in enumerate(rows):
                        cid = int(row["chunk_id"])
                        score = boost / (1.0 + idx * 0.2)
                        existing = candidates.get(cid)
                        if not existing or score > existing.score:
                            candidates[cid] = RetrievedChunk(
                                note_id=int(row["note_id"]),
                                path=str(row["path"]),
                                title=str(row["title"]),
                                wikilink=f"[[{row['stem']}]]",
                                heading=str(row["heading"]),
                                content=str(row["content"]),
                                score=score,
                                method="fts5",
                            )
                except Exception:
                    pass

            # Fallback title/path match when query matches a specific note title cleanly
            if len(candidates) < max_chunks and terms:
                for term in terms[:3]:
                    rows = conn.execute(
                        """
                        SELECT c.id AS chunk_id, c.note_id, c.path, c.heading, c.content, n.title, n.stem
                        FROM notes n
                        JOIN chunks c ON c.note_id = n.id
                        WHERE LOWER(n.title) LIKE ? OR LOWER(n.path) LIKE ?
                        ORDER BY c.chunk_index ASC
                        LIMIT 4
                        """,
                        (f"%{term}%", f"%{term}%"),
                    ).fetchall()
                    for row in rows:
                        cid = int(row["chunk_id"])
                        if cid not in candidates:
                            candidates[cid] = RetrievedChunk(
                                note_id=int(row["note_id"]),
                                path=str(row["path"]),
                                title=str(row["title"]),
                                wikilink=f"[[{row['stem']}]]",
                                heading=str(row["heading"]),
                                content=str(row["content"]),
                                score=0.75,
                                method="title",
                            )

        # Level 2: Local semantic search
        if use_semantic and self.embeddings is not None and query.strip():
            sem_hits = self.embeddings.semantic_search_chunks(query, top_k=max_chunks * 2)
            with self.db.connection() as conn:
                for hit in sem_hits:
                    cid = hit["chunk_id"]
                    stem_row = conn.execute("SELECT stem FROM notes WHERE id = ?", (hit["note_id"],)).fetchone()
                    stem = str(stem_row["stem"]) if stem_row else hit["title"]
                    if cid in candidates:
                        candidates[cid].score += hit["score"] * 0.65
                        candidates[cid].method = "hybrid"
                    else:
                        candidates[cid] = RetrievedChunk(
                            note_id=hit["note_id"],
                            path=hit["path"],
                            title=hit["title"],
                            wikilink=f"[[{stem}]]",
                            heading=hit["heading"],
                            content=hit["content"],
                            score=hit["score"] * 0.85,
                            method="semantic",
                        )

        ranked = sorted(candidates.values(), key=lambda c: c.score, reverse=True)

        # Limit max 2 chunks per single note so context covers diverse sources
        per_note_counts: dict[str, int] = {}
        selected: list[RetrievedChunk] = []
        context_blocks: list[str] = []
        used_chars = 0

        for ch in ranked:
            if len(selected) >= max_chunks:
                break
            if per_note_counts.get(ch.path, 0) >= 2:
                continue
            block = (
                f"### Fuente: {ch.title} ({ch.wikilink})\n"
                f"Ruta: `{ch.path}` | Sección: {ch.heading}\n"
                f"{ch.content}\n"
            )
            if used_chars + len(block) > max_chars and selected:
                continue
            selected.append(ch)
            per_note_counts[ch.path] = per_note_counts.get(ch.path, 0) + 1
            context_blocks.append(block)
            used_chars += len(block)

        # Deduplicate sources list by note path (preserving highest score)
        seen_paths: set[str] = set()
        sources: list[dict[str, Any]] = []
        for ch in selected:
            if ch.path not in seen_paths:
                seen_paths.add(ch.path)
                sources.append(ch.to_source_dict())

        return RetrievalResult(
            query=query,
            terms=terms,
            chunks=selected,
            sources=sources,
            context_text="\n---\n".join(context_blocks),
            total_chars=used_chars,
        )
