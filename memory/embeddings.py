"""Optional local semantic embeddings engine.

Supports sentence-transformers when installed and configured, and provides
a zero-dependency local hashed TF/char-ngram vector fallback so semantic
similarity works completely offline without external API calls.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
from functools import lru_cache
from typing import Any

import numpy as np

from memory.database import Database, utc_now_iso

logger = logging.getLogger("second_brain.embeddings")

_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_]{2,}", re.UNICODE)
_FALLBACK_DIM = 256


def _normalize_text(text: str) -> list[str]:
    lowered = text.lower()
    words = _TOKEN_RE.findall(lowered)
    # Include character 3-grams for partial/morphological Spanish matching
    grams: list[str] = list(words)
    for w in words:
        if len(w) >= 4:
            for i in range(len(w) - 2):
                grams.append(f"~{w[i:i+3]}")
    return grams


@lru_cache(maxsize=8192)
def _token_bucket(tok: str, dim: int = _FALLBACK_DIM) -> tuple[int, float]:
    digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
    idx = int.from_bytes(digest[:4], "little") % dim
    sign = 1.0 if (digest[4] & 1) == 0 else -1.0
    weight = 1.4 if not tok.startswith("~") else 0.55
    return idx, sign * weight


def _hash_embed(text: str, dim: int = _FALLBACK_DIM) -> list[float]:
    vec = [0.0] * dim
    tokens = _normalize_text(text)
    if not tokens:
        return vec
    for tok in tokens:
        idx, delta = _token_bucket(tok, dim)
        vec[idx] += delta
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        inv = 1.0 / norm
        vec = [v * inv for v in vec]
    return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


class LocalEmbeddingEngine:
    """Computes and queries local text embeddings without sending vault data externally."""

    def __init__(self, db: Database, backend: str = "auto", model_name: str = "all-MiniLM-L6-v2") -> None:
        self.db = db
        self.backend_pref = backend
        self.model_name = model_name
        self._st_model: Any = None
        self._st_checked = False
        self._active_backend = "local-tfidf-hash"
        self._cache_lock = threading.Lock()
        self._matrix_cache: dict[str, tuple[tuple[int, str], np.ndarray, list[dict[str, Any]]]] = {}
        self._needs_sync = True

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._matrix_cache.clear()
            self._needs_sync = True

    def _try_load_sentence_transformer(self) -> Any:
        if self._st_checked:
            return self._st_model
        self._st_checked = True
        if self.backend_pref == "hash":
            return None
        try:
            from sentence_transformers import SentenceTransformer

            # Prefer cached local model first so offline mode never hangs
            self._st_model = SentenceTransformer(self.model_name, local_files_only=True)
            self._active_backend = f"sentence-transformers:{self.model_name}"
            logger.info("Loaded local SentenceTransformer model: %s", self.model_name)
        except Exception:
            self._st_model = None
            self._active_backend = "local-tfidf-hash"
        return self._st_model

    @property
    def active_backend(self) -> str:
        if self.backend_pref == "sentence-transformers":
            self._try_load_sentence_transformer()
        return self._active_backend

    def embed_text(self, text: str) -> tuple[list[float], str]:
        if self.backend_pref == "sentence-transformers":
            model = self._try_load_sentence_transformer()
            if model is not None:
                vec = model.encode(text, normalize_embeddings=True).tolist()
                return [float(x) for x in vec], self._active_backend
        return _hash_embed(text), "local-tfidf-hash"

    def sync_chunk_embeddings(self, limit: int = 400) -> int:
        """Computes embeddings in batches for indexed chunks without vectors."""
        if not self._needs_sync:
            return 0
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.heading, c.content
                FROM chunks c
                LEFT JOIN embeddings e ON e.chunk_id = c.id
                WHERE e.chunk_id IS NULL
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        if not rows:
            self._needs_sync = False
            return 0

        now = utc_now_iso()
        batch_params = []
        for row in rows:
            text = f"{row['heading']}\n{row['content']}"
            vec, model_used = self.embed_text(text)
            batch_params.append((row["id"], model_used, json.dumps(vec), now))

        with self.db.connection(write=True) as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO embeddings(chunk_id, model_name, vector_json, norm, updated_at)
                VALUES (?, ?, ?, 1.0, ?)
                """,
                batch_params,
            )
        self.invalidate_cache()
        if len(rows) < limit:
            self._needs_sync = False
        return len(rows)

    def semantic_search_chunks(self, query: str, top_k: int = 8) -> list[dict[str, Any]]:
        """Ranks chunks semantically using a vectorized NumPy matrix cache."""
        if not query.strip():
            return []
        self.sync_chunk_embeddings(limit=500)
        q_vec, q_model = self.embed_text(query)

        with self.db.connection() as conn:
            sig_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(MAX(updated_at), '') AS mx FROM embeddings WHERE model_name = ?",
                (q_model,),
            ).fetchone()
            sig = (int(sig_row["cnt"]), str(sig_row["mx"]))
            if sig[0] == 0:
                return []

            cached = None
            with self._cache_lock:
                entry = self._matrix_cache.get(q_model)
                if entry and entry[0] == sig:
                    cached = entry

            if cached is None:
                rows = conn.execute(
                    """
                    SELECT c.id AS chunk_id, c.note_id, c.path, c.heading, c.content,
                           n.title, n.folder, n.category, e.vector_json
                    FROM embeddings e
                    JOIN chunks c ON c.id = e.chunk_id
                    JOIN notes n ON n.id = c.note_id
                    WHERE e.model_name = ?
                    """,
                    (q_model,),
                ).fetchall()

                meta_list: list[dict[str, Any]] = []
                vecs: list[list[float]] = []
                for row in rows:
                    try:
                        vec = json.loads(row["vector_json"])
                    except Exception:
                        continue
                    vecs.append(vec)
                    meta_list.append(
                        {
                            "chunk_id": int(row["chunk_id"]),
                            "note_id": int(row["note_id"]),
                            "path": str(row["path"]),
                            "title": str(row["title"]),
                            "folder": str(row["folder"]),
                            "category": str(row["category"]),
                            "heading": str(row["heading"]),
                            "content": str(row["content"]),
                        }
                    )
                if not vecs:
                    return []
                mat = np.asarray(vecs, dtype=np.float32)
                with self._cache_lock:
                    self._matrix_cache[q_model] = (sig, mat, meta_list)
            else:
                _, mat, meta_list = cached

        q_arr = np.asarray(q_vec, dtype=np.float32)
        if mat.shape[1] != q_arr.shape[0]:
            return []

        sims = mat @ q_arr
        min_sim = 0.22 if q_model == "local-tfidf-hash" else 0.18
        indices = np.where(sims >= min_sim)[0]
        if len(indices) == 0:
            return []

        # Fast top-k ordering
        top_order = indices[np.argsort(-sims[indices])[:top_k]]
        scored: list[dict[str, Any]] = []
        for idx in top_order:
            item = dict(meta_list[int(idx)])
            item["score"] = round(float(sims[int(idx)]), 4)
            scored.append(item)
        return scored
