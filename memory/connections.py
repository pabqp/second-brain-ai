"""Connection Engine: discovers relationships, unlinked mentions, duplicates, and orphan notes."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from memory.database import Database, utc_now_iso
from memory.embeddings import LocalEmbeddingEngine, cosine_similarity
from memory.vault_manager import VaultManager, strip_code_blocks


class ConnectionEngine:
    """Detects meaningful knowledge relationships without creating artificial spam links."""

    def __init__(
        self,
        db: Database,
        vault: VaultManager,
        embeddings: LocalEmbeddingEngine | None = None,
    ) -> None:
        self.db = db
        self.vault = vault
        self.embeddings = embeddings

    def find_orphan_notes(self) -> list[dict[str, Any]]:
        """Finds notes with zero incoming links and zero resolved outgoing links."""
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT n.id, n.path, n.stem, n.title, n.folder, n.category, n.word_count, n.updated_at,
                       (SELECT COUNT(*) FROM links l_in WHERE l_in.target_path = n.path) AS in_count,
                       (SELECT COUNT(*) FROM links l_out WHERE l_out.source_note_id = n.id AND l_out.target_path IS NOT NULL) AS out_count
                FROM notes n
                WHERE n.category NOT IN ('templates', 'daily')
                ORDER BY n.updated_at DESC
                """
            ).fetchall()

        orphans = []
        for r in rows:
            if int(r["in_count"]) == 0 and int(r["out_count"]) == 0:
                orphans.append(
                    {
                        "id": int(r["id"]),
                        "path": str(r["path"]),
                        "stem": str(r["stem"]),
                        "title": str(r["title"]),
                        "wikilink": f"[[{r['stem']}]]",
                        "folder": str(r["folder"]),
                        "category": str(r["category"]),
                        "word_count": int(r["word_count"]),
                        "updated_at": str(r["updated_at"]),
                    }
                )
        return orphans

    def find_related_notes(self, rel_path: str, limit: int = 8) -> list[dict[str, Any]]:
        """Finds related notes via backlinks, outgoing links, shared tags, and local similarity."""
        with self.db.connection() as conn:
            src = conn.execute("SELECT id, path, stem, title, excerpt FROM notes WHERE path = ?", (rel_path,)).fetchone()
            if not src:
                return []

            src_id = int(src["id"])
            scores: dict[str, dict[str, Any]] = {}

            # Outgoing & incoming links
            linked = conn.execute(
                """
                SELECT n.path, n.stem, n.title, n.category, n.excerpt, 'outgoing' AS rel
                FROM links l JOIN notes n ON n.path = l.target_path
                WHERE l.source_note_id = ?
                UNION ALL
                SELECT n.path, n.stem, n.title, n.category, n.excerpt, 'backlink' AS rel
                FROM links l JOIN notes n ON n.id = l.source_note_id
                WHERE l.target_path = ?
                """,
                (src_id, rel_path),
            ).fetchall()

            for row in linked:
                p = str(row["path"])
                if p == rel_path:
                    continue
                entry = scores.setdefault(
                    p,
                    {
                        "path": p,
                        "stem": str(row["stem"]),
                        "title": str(row["title"]),
                        "wikilink": f"[[{row['stem']}]]",
                        "category": str(row["category"]),
                        "excerpt": str(row["excerpt"]),
                        "reasons": [],
                        "score": 0.0,
                    },
                )
                reason = "Enlace directo" if row["rel"] == "outgoing" else "Backlink"
                if reason not in entry["reasons"]:
                    entry["reasons"].append(reason)
                entry["score"] += 0.55

            # Shared tags
            shared = conn.execute(
                """
                SELECT n.path, n.stem, n.title, n.category, n.excerpt, GROUP_CONCAT(DISTINCT t2.tag) AS shared_tags,
                       COUNT(DISTINCT t2.tag) AS tag_count
                FROM tags t1
                JOIN tags t2 ON LOWER(t1.tag) = LOWER(t2.tag) AND t1.note_id != t2.note_id
                JOIN notes n ON n.id = t2.note_id
                WHERE t1.note_id = ?
                GROUP BY n.id
                """,
                (src_id,),
            ).fetchall()
            for row in shared:
                p = str(row["path"])
                entry = scores.setdefault(
                    p,
                    {
                        "path": p,
                        "stem": str(row["stem"]),
                        "title": str(row["title"]),
                        "wikilink": f"[[{row['stem']}]]",
                        "category": str(row["category"]),
                        "excerpt": str(row["excerpt"]),
                        "reasons": [],
                        "score": 0.0,
                    },
                )
                entry["reasons"].append(f"Etiquetas compartidas: {row['shared_tags']}")
                entry["score"] += min(0.6, 0.25 * int(row["tag_count"]))

        # Local semantic similarity across notes
        if self.embeddings is not None and self.vault.is_configured():
            try:
                src_text = self.vault.read_raw(rel_path)
                hits = self.embeddings.semantic_search_chunks(f"{src['title']}\n{src_text[:1500]}", top_k=12)
                for h in hits:
                    p = h["path"]
                    if p == rel_path:
                        continue
                    entry = scores.setdefault(
                        p,
                        {
                            "path": p,
                            "stem": p.rsplit("/", 1)[-1].removesuffix(".md"),
                            "title": h["title"],
                            "wikilink": f"[[{p.rsplit('/', 1)[-1].removesuffix('.md')}]]",
                            "category": h["category"],
                            "excerpt": h["content"][:220],
                            "reasons": [],
                            "score": 0.0,
                        },
                    )
                    if "Similitud semántica" not in entry["reasons"]:
                        entry["reasons"].append("Similitud semántica")
                    entry["score"] += h["score"] * 0.7
            except Exception:
                pass

        results = sorted(scores.values(), key=lambda x: x["score"], reverse=True)
        for item in results:
            item["score"] = round(min(1.0, item["score"]), 3)
        return results[:limit]

    def scan_and_generate_suggestions(self, max_suggestions: int = 25) -> list[dict[str, Any]]:
        """Runs deterministic connection analysis across the vault and stores pending suggestions."""
        if not self.vault.is_configured():
            return []

        with self.db.connection() as conn:
            notes = conn.execute(
                """
                SELECT id, path, stem, title, category, excerpt, word_count
                FROM notes
                WHERE category NOT IN ('templates')
                ORDER BY updated_at DESC
                """
            ).fetchall()
            existing_links = conn.execute(
                "SELECT source_path, target_path FROM links WHERE target_path IS NOT NULL"
            ).fetchall()
            tag_rows = conn.execute(
                "SELECT note_id, tag FROM tags"
            ).fetchall()
            existing_suggestions = conn.execute(
                "SELECT kind, source_path, target_path, status FROM suggestions"
            ).fetchall()

        linked_pairs: set[tuple[str, str]] = set()
        for l in existing_links:
            linked_pairs.add((str(l["source_path"]), str(l["target_path"])))

        seen_suggestions: set[tuple[str, str, str]] = set()
        for s in existing_suggestions:
            seen_suggestions.add((str(s["kind"]), str(s["source_path"]), str(s["target_path"])))

        tags_by_note: dict[int, set[str]] = defaultdict(set)
        notes_by_tag: dict[str, list[dict[str, Any]]] = defaultdict(list)
        note_by_id = {int(n["id"]): dict(n) for n in notes}

        for tr in tag_rows:
            nid = int(tr["note_id"])
            tag = str(tr["tag"]).lower()
            tags_by_note[nid].add(tag)
            if nid in note_by_id:
                notes_by_tag[tag].append(note_by_id[nid])

        candidates: list[dict[str, Any]] = []

        # 1. Unlinked direct mentions (high confidence)
        mention_targets = [n for n in notes if len(str(n["stem"]).strip()) >= 4]
        for src in notes[:120]:
            try:
                raw_body = strip_code_blocks(self.vault.read_raw(src["path"]))
            except Exception:
                continue
            for tgt in mention_targets:
                if src["path"] == tgt["path"]:
                    continue
                if (src["path"], tgt["path"]) in linked_pairs:
                    continue
                pattern = re.compile(rf"(?<!\[\[)\b{re.escape(str(tgt['stem']))}\b(?!\]\])", re.IGNORECASE)
                if pattern.search(raw_body):
                    candidates.append(
                        {
                            "kind": "unlinked_mention",
                            "source_path": src["path"],
                            "target_path": tgt["path"],
                            "reason": (
                                f"[[{src['stem']}]] menciona explícitamente «{tgt['title']}», "
                                f"pero aún no enlaza a [[{tgt['stem']}]]."
                            ),
                            "confidence": 0.88,
                            "proposed_action": f"Añadir enlace [[{tgt['stem']}]] en {src['path']}",
                            "payload": {"source_stem": src["stem"], "target_stem": tgt["stem"]},
                        }
                    )

        # 2. Semantic + shared-tag complementary notes & potential duplicates
        if self.embeddings is not None and len(notes) >= 2:
            vectors: dict[str, tuple[dict[str, Any], list[float]]] = {}
            for n in notes[:150]:
                text = f"{n['title']}\n{n['excerpt']}"
                vec, _ = self.embeddings.embed_text(text)
                vectors[n["path"]] = (dict(n), vec)

            paths = list(vectors.keys())
            for i in range(len(paths)):
                n1, v1 = vectors[paths[i]]
                t1 = tags_by_note.get(int(n1["id"]), set())
                for j in range(i + 1, len(paths)):
                    n2, v2 = vectors[paths[j]]
                    if (n1["path"], n2["path"]) in linked_pairs or (n2["path"], n1["path"]) in linked_pairs:
                        continue
                    sim = cosine_similarity(v1, v2)
                    shared_tags = t1 & tags_by_note.get(int(n2["id"]), set())
                    if sim >= 0.78 and n1["stem"].lower() != n2["stem"].lower():
                        candidates.append(
                            {
                                "kind": "potential_duplicate",
                                "source_path": n1["path"],
                                "target_path": n2["path"],
                                "reason": (
                                    f"[[{n1['stem']}]] y [[{n2['stem']}]] presentan contenido muy similar "
                                    f"(similitud {int(sim * 100)}%). Revisa si conviene fusionarlas o diferenciarlas."
                                ),
                                "confidence": round(min(0.95, sim), 2),
                                "proposed_action": f"Revisar posible duplicado entre [[{n1['stem']}]] y [[{n2['stem']}]]",
                                "payload": {"similarity": round(sim, 3)},
                            }
                        )
                    elif sim >= 0.42 or (shared_tags and sim >= 0.25):
                        tag_hint = f" y comparten #{', #'.join(sorted(shared_tags)[:3])}" if shared_tags else ""
                        conf = round(min(0.86, 0.35 + sim * 0.5 + (0.15 if shared_tags else 0.0)), 2)
                        candidates.append(
                            {
                                "kind": "related_concept",
                                "source_path": n1["path"],
                                "target_path": n2["path"],
                                "reason": (
                                    f"Posible relación entre [[{n1['stem']}]] y [[{n2['stem']}]] "
                                    f"por afinidad temática{tag_hint}."
                                ),
                                "confidence": conf,
                                "proposed_action": f"Enlazar [[{n1['stem']}]] <-> [[{n2['stem']}]]",
                                "payload": {"shared_tags": sorted(shared_tags), "similarity": round(sim, 3)},
                            }
                        )

        # 3. Dispersed topics (tags used in >= 5 notes without a Map of Content)
        map_stems = {str(n["stem"]).lower() for n in notes if n["category"] == "maps"}
        for tag, tagged_notes in notes_by_tag.items():
            if len(tagged_notes) >= 5 and tag not in map_stems:
                candidates.append(
                    {
                        "kind": "dispersed_topic",
                        "source_path": f"tag:#{tag}",
                        "target_path": f"Mapas/MOC - {tag.title()}.md",
                        "reason": (
                            f"El tema #{tag} aparece disperso en {len(tagged_notes)} notas "
                            f"sin un Mapa de Contenido (MOC) dedicado."
                        ),
                        "confidence": 0.78,
                        "proposed_action": f"Crear MOC en Mapas/MOC - {tag.title()}.md",
                        "payload": {"tag": tag, "count": len(tagged_notes)},
                    }
                )

        # 4. Orphan suggestions
        for orph in self.find_orphan_notes()[:10]:
            related = self.find_related_notes(orph["path"], limit=2)
            hint = f" Posible puente: [[{related[0]['stem']}]]." if related else ""
            candidates.append(
                {
                    "kind": "orphan_note",
                    "source_path": orph["path"],
                    "target_path": related[0]["path"] if related else "",
                    "reason": f"La nota huérfana [[{orph['stem']}]] no tiene enlaces entrantes ni salientes.{hint}",
                    "confidence": 0.72,
                    "proposed_action": f"Conectar nota huérfana [[{orph['stem']}]]",
                    "payload": {"orphan": orph["path"]},
                }
            )

        candidates.sort(key=lambda c: c["confidence"], reverse=True)
        inserted: list[dict[str, Any]] = []
        now = utc_now_iso()

        with self.db.connection(write=True) as conn:
            for cand in candidates:
                if len(inserted) >= max_suggestions:
                    break
                key = (cand["kind"], cand["source_path"], cand["target_path"])
                if key in seen_suggestions:
                    continue
                seen_suggestions.add(key)
                cur = conn.execute(
                    """
                    INSERT INTO suggestions(
                        kind, source_path, target_path, reason, confidence,
                        proposed_action, status, payload_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        cand["kind"],
                        cand["source_path"],
                        cand["target_path"],
                        cand["reason"],
                        cand["confidence"],
                        cand["proposed_action"],
                        json.dumps(cand["payload"], ensure_ascii=False),
                        now,
                    ),
                )
                cand["id"] = int(cur.lastrowid)
                cand["status"] = "pending"
                cand["created_at"] = now
                inserted.append(cand)

        return self.list_suggestions(status="pending", limit=max_suggestions)

    def list_suggestions(self, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if status == "all":
                rows = conn.execute(
                    "SELECT * FROM suggestions ORDER BY created_at DESC, confidence DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM suggestions WHERE status = ? ORDER BY confidence DESC, created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()

        result = []
        for r in rows:
            try:
                payload = json.loads(r["payload_json"])
            except Exception:
                payload = {}
            result.append(
                {
                    "id": int(r["id"]),
                    "kind": str(r["kind"]),
                    "source_path": str(r["source_path"]),
                    "target_path": str(r["target_path"]),
                    "reason": str(r["reason"]),
                    "confidence": float(r["confidence"]),
                    "proposed_action": str(r["proposed_action"]),
                    "status": str(r["status"]),
                    "payload": payload,
                    "created_at": str(r["created_at"]),
                    "resolved_at": str(r["resolved_at"]),
                }
            )
        return result

    def resolve_suggestion(self, suggestion_id: int, action: str) -> dict[str, Any]:
        """Accepts (and optionally links two notes safely) or dismisses a suggestion."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM suggestions WHERE id = ?", (suggestion_id,)).fetchone()
        if not row:
            raise ValueError(f"Sugerencia no encontrada: {suggestion_id}")

        status = "accepted" if action == "accept" else "dismissed"
        backup_path = ""
        note_updated = ""

        if action == "accept" and row["kind"] in {"unlinked_mention", "related_concept", "orphan_note"}:
            src_path = str(row["source_path"])
            tgt_path = str(row["target_path"])
            if src_path and tgt_path and not src_path.startswith("tag:"):
                tgt_stem = tgt_path.rsplit("/", 1)[-1].removesuffix(".md")
                wikilink_str = f"[[{tgt_stem}]]"
                content = self.vault.read_raw(src_path)
                if wikilink_str not in content:
                    if "## Relaciones" in content:
                        updated = content.rstrip() + f"\n- {wikilink_str}\n"
                    else:
                        updated = content.rstrip() + f"\n\n## Relaciones\n\n- {wikilink_str}\n"
                    note_updated, backup_path = self.vault.write_note(src_path, updated, overwrite=True, create_backup=True)

        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute(
                "UPDATE suggestions SET status = ?, resolved_at = ? WHERE id = ?",
                (status, now, suggestion_id),
            )

        return {
            "id": suggestion_id,
            "status": status,
            "note_updated": note_updated,
            "backup_path": backup_path,
        }
