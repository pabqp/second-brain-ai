"""Obsidian .canvas generator, Knowledge Graph, and AI Semantic Relation Network."""

from __future__ import annotations

import json
import math
import re
import uuid
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from config import Config
from memory.connections import ConnectionEngine
from memory.database import Database, utc_now_iso
from memory.embeddings import cosine_similarity
from memory.search import SearchEngine
from memory.vault_manager import VaultManager

TYPE_COLOR_MAP = {
    "concept": "6",
    "project": "4",
    "projects": "4",
    "tool": "5",
    "person": "3",
    "people": "3",
    "source": "2",
    "sources": "2",
    "method": "1",
    "idea": "3",
}

AI_NETWORK_PROMPT = """Eres el arquitecto de conocimiento de SECOND BRAIN AI.
Analiza la lista de elementos guardados en el Segundo Cerebro del usuario (ruta, título, descripción, etiquetas y extracto) y construye una RED DE RELACIONES SEMÁNTICAS real y útil entre ellos.

Reglas estrictas:
1. Usa ÚNICAMENTE las rutas exactas (`path`) proporcionadas en la lista de entrada. Nunca inventes rutas.
2. No crees relaciones artificiales ni conectes todo con todo; selecciona solo conexiones conceptuales genuinas.
3. Devuelve ÚNICAMENTE un JSON array válido con objetos de este formato:
[
  {
    "source": "ruta/exacta/origen.md",
    "target": "ruta/exacta/destino.md",
    "relation_type": "complementa | fundamenta | aplica_en | relacionado | inspira | prerequisito",
    "reason": "Explicación concisa de 1 frase sobre por qué están conectados.",
    "strength": 0.85
  }
]"""


def _canvas_id() -> str:
    return uuid.uuid4().hex[:16]


def _pick_side(dx: float, dy: float) -> tuple[str, str]:
    if abs(dx) >= abs(dy):
        return ("right", "left") if dx >= 0 else ("left", "right")
    return ("bottom", "top") if dy >= 0 else ("top", "bottom")


def _extract_json_array(text: str) -> list[dict[str, Any]]:
    cleaned = text.strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
    except json.JSONDecodeError:
        pass
    match = re.search(r"\[.*\]", cleaned, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except json.JSONDecodeError:
            pass
    return []


class CanvasModule:
    """Generates Obsidian .canvas maps, interactive graph datasets, and AI semantic relation networks."""

    def __init__(
        self,
        *,
        db: Database,
        vault: VaultManager,
        search_engine: SearchEngine,
        connections: ConnectionEngine,
        openrouter: OpenRouterClient | None = None,
        config: Config | None = None,
    ) -> None:
        self.db = db
        self.vault = vault
        self.search_engine = search_engine
        self.connections = connections
        self.openrouter = openrouter
        self.config = config
        self._graph_cache: tuple[tuple[Any, ...], dict[str, Any]] | None = None

    def get_graph_overview(self, limit_nodes: int = 140) -> dict[str, Any]:
        """Returns nodes, direct wikilink edges, and AI-discovered semantic edges."""
        canvases = self.list_canvases()
        with self.db.connection() as conn:
            sig_row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM notes) AS n_cnt,
                    (SELECT COALESCE(MAX(indexed_at), '') FROM notes) AS n_idx,
                    (SELECT COUNT(*) FROM links WHERE target_path IS NOT NULL) AS l_cnt,
                    (SELECT COUNT(*) FROM ai_relations) AS a_cnt
                """
            ).fetchone()
            sig = (int(sig_row["n_cnt"]), str(sig_row["n_idx"]), int(sig_row["l_cnt"]), int(sig_row["a_cnt"]), limit_nodes, tuple(canvases))
            if self._graph_cache and self._graph_cache[0] == sig:
                return self._graph_cache[1]

            note_rows = conn.execute(
                """
                SELECT id, path, stem, title, category, note_type, word_count, excerpt, frontmatter_json
                FROM notes
                WHERE category NOT IN ('templates')
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit_nodes,),
            ).fetchall()
            link_rows = conn.execute(
                """
                SELECT DISTINCT source_path, target_path, target_name
                FROM links
                WHERE target_path IS NOT NULL
                """
            ).fetchall()
            ai_rows = conn.execute(
                """
                SELECT id, source_path, target_path, relation_type, reason, strength, model_used, created_at
                FROM ai_relations
                ORDER BY strength DESC, id DESC
                LIMIT 200
                """
            ).fetchall()

            note_ids = [int(r["id"]) for r in note_rows]
            tags_map: dict[int, list[str]] = {nid: [] for nid in note_ids}
            if note_ids:
                ph = ",".join("?" for _ in note_ids)
                for tr in conn.execute(f"SELECT note_id, tag FROM tags WHERE note_id IN ({ph})", tuple(note_ids)).fetchall():
                    tags_map.setdefault(int(tr["note_id"]), []).append(str(tr["tag"]))

        node_paths = {str(r["path"]) for r in note_rows}
        degree: dict[str, int] = {p: 0 for p in node_paths}
        edges: list[dict[str, Any]] = []
        ai_edges: list[dict[str, Any]] = []

        for l in link_rows:
            s = str(l["source_path"])
            t = str(l["target_path"])
            if s in node_paths and t in node_paths and s != t:
                edges.append({"source": s, "target": t, "label": str(l["target_name"]), "kind": "wikilink"})
                degree[s] = degree.get(s, 0) + 1
                degree[t] = degree.get(t, 0) + 1

        for ar in ai_rows:
            s = str(ar["source_path"])
            t = str(ar["target_path"])
            if s in node_paths and t in node_paths and s != t:
                ai_edges.append(
                    {
                        "id": int(ar["id"]),
                        "source": s,
                        "target": t,
                        "relation_type": str(ar["relation_type"]),
                        "reason": str(ar["reason"]),
                        "strength": float(ar["strength"]),
                        "model_used": str(ar["model_used"]),
                        "kind": "ai",
                    }
                )
                degree[s] = degree.get(s, 0) + 1
                degree[t] = degree.get(t, 0) + 1

        nodes = []
        for r in note_rows:
            try:
                fm = json.loads(r["frontmatter_json"]) if r["frontmatter_json"] else {}
            except Exception:
                fm = {}
            nodes.append(
                {
                    "id": str(r["path"]),
                    "title": str(r["title"]),
                    "stem": str(r["stem"]),
                    "category": str(r["category"]),
                    "note_type": str(r["note_type"]),
                    "degree": degree.get(str(r["path"]), 0),
                    "word_count": int(r["word_count"]),
                    "description": str(fm.get("description") or r["excerpt"] or "")[:200],
                    "tags": tags_map.get(int(r["id"]), [])[:6],
                }
            )
        out = {
            "nodes": nodes,
            "edges": edges,
            "ai_edges": ai_edges,
            "canvases": canvases,
        }
        self._graph_cache = (sig, out)
        return out

    def generate_ai_network(self, *, focus_topic: str = "", max_notes: int = 36, model: str | None = None) -> dict[str, Any]:
        """Uses OpenRouter (with local semantic fallback) to build a semantic relation network."""
        with self.db.connection() as conn:
            note_rows = conn.execute(
                """
                SELECT id, path, stem, title, category, note_type, excerpt, frontmatter_json
                FROM notes
                WHERE category NOT IN ('templates')
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (max_notes,),
            ).fetchall()

            if len(note_rows) < 2:
                return {
                    "ok": True,
                    "created_edges": 0,
                    "ai_used": False,
                    "message": "Necesitas al menos 2 notas guardadas para construir una red de relaciones.",
                    **self.get_graph_overview(),
                }

            note_ids = [int(r["id"]) for r in note_rows]
            ph = ",".join("?" for _ in note_ids)
            tags_map: dict[int, list[str]] = {nid: [] for nid in note_ids}
            for tr in conn.execute(f"SELECT note_id, tag FROM tags WHERE note_id IN ({ph})", tuple(note_ids)).fetchall():
                tags_map.setdefault(int(tr["note_id"]), []).append(str(tr["tag"]))

        valid_paths = {str(r["path"]) for r in note_rows}
        catalog: list[dict[str, Any]] = []
        for r in note_rows:
            try:
                fm = json.loads(r["frontmatter_json"]) if r["frontmatter_json"] else {}
            except Exception:
                fm = {}
            catalog.append(
                {
                    "path": str(r["path"]),
                    "title": str(r["title"]),
                    "category": str(r["category"]),
                    "tags": tags_map.get(int(r["id"]), [])[:6],
                    "description": str(fm.get("description") or r["excerpt"] or "")[:200],
                }
            )

        ai_used = False
        ai_warning = ""
        model_used = "local-semantic"
        discovered: list[dict[str, Any]] = []

        if self.openrouter and self.config and self.config.has_api_key():
            try:
                prompt = (
                    f"Enfoque opcional: {focus_topic or 'Red completa del conocimiento guardado'}\n\n"
                    f"Elementos guardados ({len(catalog)}):\n"
                    + json.dumps(catalog, ensure_ascii=False, indent=1)
                )
                res = self.openrouter.chat_completion(
                    [
                        {"role": "system", "content": AI_NETWORK_PROMPT},
                        {"role": "user", "content": prompt[:24000]},
                    ],
                    model=model or None,
                    max_tokens=2400,
                    use_cache=True,
                    cache_operation="ai_network_graph",
                    temperature=0.25,
                    task_type="graph",
                )
                raw_edges = _extract_json_array(res.content)
                model_used = res.model_used
                ai_used = bool(raw_edges)
                for edge in raw_edges:
                    src = str(edge.get("source") or "").strip()
                    tgt = str(edge.get("target") or "").strip()
                    if src in valid_paths and tgt in valid_paths and src != tgt:
                        discovered.append(
                            {
                                "source_path": src,
                                "target_path": tgt,
                                "relation_type": str(edge.get("relation_type") or "relacionado")[:32],
                                "reason": str(edge.get("reason") or "Relación conceptual detectada por IA.")[:240],
                                "strength": max(0.2, min(1.0, float(edge.get("strength") or 0.75))),
                            }
                        )
            except OpenRouterError as exc:
                ai_warning = str(exc)

        # Supplement / fallback with local semantic + shared tag connections so network always works offline
        if len(discovered) < 3 and self.connections.embeddings is not None:
            vecs: dict[str, tuple[dict[str, Any], list[float]]] = {}
            for item in catalog:
                txt = f"{item['title']} {' '.join(item['tags'])} {item['description']}"
                v, _ = self.connections.embeddings.embed_text(txt)
                vecs[item["path"]] = (item, v)
            paths = list(vecs.keys())
            existing_pairs = {(d["source_path"], d["target_path"]) for d in discovered} | {
                (d["target_path"], d["source_path"]) for d in discovered
            }
            for i in range(len(paths)):
                a_item, va = vecs[paths[i]]
                ta = set(t.lower() for t in a_item["tags"])
                for j in range(i + 1, len(paths)):
                    b_item, vb = vecs[paths[j]]
                    if (a_item["path"], b_item["path"]) in existing_pairs:
                        continue
                    sim = cosine_similarity(va, vb)
                    shared = ta & set(t.lower() for t in b_item["tags"])
                    if sim >= 0.30 or shared:
                        reason = (
                            f"Comparten #{', #'.join(sorted(shared)[:3])}."
                            if shared
                            else f"Afinidad semántica ({int(sim * 100)}%)."
                        )
                        discovered.append(
                            {
                                "source_path": a_item["path"],
                                "target_path": b_item["path"],
                                "relation_type": "afin_tematico" if shared else "similitud",
                                "reason": reason,
                                "strength": round(min(0.95, max(0.4, sim + (0.2 if shared else 0.0))), 2),
                            }
                        )
                        existing_pairs.add((a_item["path"], b_item["path"]))
                        if len(discovered) >= 24:
                            break
                if len(discovered) >= 24:
                    break

        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute("DELETE FROM ai_relations")
            for edge in discovered[:36]:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ai_relations(
                        source_path, target_path, relation_type, reason, strength, model_used, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edge["source_path"],
                        edge["target_path"],
                        edge["relation_type"],
                        edge["reason"],
                        edge["strength"],
                        model_used,
                        now,
                    ),
                )

        overview = self.get_graph_overview()
        return {
            "ok": True,
            "created_edges": len(overview["ai_edges"]),
            "ai_used": ai_used,
            "model_used": model_used,
            "ai_warning": ai_warning,
            **overview,
        }

    def materialize_ai_edge(self, edge_id: int) -> dict[str, Any]:
        """Converts an AI-discovered edge into a permanent [[wikilink]] inside the Obsidian source note."""
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM ai_relations WHERE id = ?", (edge_id,)).fetchone()
        if not row:
            raise ValueError("Relación IA no encontrada.")

        src_path = str(row["source_path"])
        tgt_path = str(row["target_path"])
        tgt_stem = tgt_path.rsplit("/", 1)[-1].removesuffix(".md")
        wikilink = f"[[{tgt_stem}]]"

        content = self.vault.read_raw(src_path)
        backup_path = ""
        if wikilink not in content:
            note_line = f"- {wikilink} *({row['relation_type']}: {row['reason']})*"
            if "## Relaciones" in content:
                updated = content.rstrip() + f"\n{note_line}\n"
            else:
                updated = content.rstrip() + f"\n\n## Relaciones\n\n{note_line}\n"
            _, backup_path = self.vault.write_note(src_path, updated, overwrite=True, create_backup=True)

        with self.db.connection(write=True) as conn:
            conn.execute("DELETE FROM ai_relations WHERE id = ?", (edge_id,))

        return {"ok": True, "source_path": src_path, "target_path": tgt_path, "backup_path": backup_path}

    def delete_ai_edge(self, edge_id: int) -> bool:
        with self.db.connection(write=True) as conn:
            cur = conn.execute("DELETE FROM ai_relations WHERE id = ?", (edge_id,))
            return cur.rowcount > 0

    def delete_canvas(self, rel_path: str) -> dict[str, Any]:
        if not rel_path.lower().endswith(".canvas"):
            raise ValueError("Solo se pueden eliminar archivos .canvas en esta ruta.")
        backup_path = self.vault.delete_note(rel_path)
        return {"ok": True, "deleted_path": rel_path, "backup_path": backup_path}

    def generate_canvas(
        self,
        *,
        topic: str,
        target_path: str = "",
        note_paths: list[str] | None = None,
        max_notes: int = 16,
    ) -> dict[str, Any]:
        """Builds an Obsidian .canvas file around a topic or selected notes (including AI edges)."""
        topic_clean = topic.strip() or "Mapa de Conocimiento"
        selected_notes: list[dict[str, Any]] = []

        if note_paths:
            with self.db.connection() as conn:
                for p in note_paths[:max_notes]:
                    row = conn.execute(
                        "SELECT path, stem, title, category, note_type, excerpt FROM notes WHERE path = ?",
                        (p,),
                    ).fetchone()
                    if row:
                        selected_notes.append(dict(row))
        else:
            hits = self.search_engine.search(query=topic_clean, limit=max_notes)
            selected_notes = [
                {
                    "path": h["path"],
                    "stem": h["stem"],
                    "title": h["title"],
                    "category": h["category"],
                    "note_type": h["note_type"],
                    "excerpt": h["excerpt"],
                }
                for h in hits
            ]

        center_id = _canvas_id()
        nodes: list[dict[str, Any]] = [
            {
                "id": center_id,
                "type": "text",
                "text": f"# {topic_clean}\n\nMapa conceptual generado por SECOND BRAIN AI ({len(selected_notes)} notas conectadas).",
                "x": -160,
                "y": -90,
                "width": 320,
                "height": 180,
                "color": "6",
            }
        ]
        edges: list[dict[str, Any]] = []
        path_to_node: dict[str, dict[str, Any]] = {}

        count = len(selected_notes)
        if count > 0:
            radius_x = 460 if count <= 8 else 580
            radius_y = 360 if count <= 8 else 460
            for idx, note in enumerate(selected_notes):
                angle = (2.0 * math.pi * idx) / count - (math.pi / 2)
                ring = 1.0 if idx % 2 == 0 or count <= 8 else 1.32
                nx = int(math.cos(angle) * radius_x * ring) - 140
                ny = int(math.sin(angle) * radius_y * ring) - 70
                node_id = _canvas_id()
                color = TYPE_COLOR_MAP.get(
                    str(note.get("note_type") or note.get("category") or "").lower(),
                    "5",
                )
                node_obj = {
                    "id": node_id,
                    "type": "file",
                    "file": note["path"],
                    "x": nx,
                    "y": ny,
                    "width": 280,
                    "height": 140,
                    "color": color,
                }
                nodes.append(node_obj)
                path_to_node[note["path"]] = node_obj

                from_side, to_side = _pick_side(nx, ny)
                edges.append(
                    {
                        "id": _canvas_id(),
                        "fromNode": center_id,
                        "fromSide": from_side,
                        "toNode": node_id,
                        "toSide": to_side,
                        "label": str(note.get("note_type") or note.get("category") or ""),
                    }
                )

        if path_to_node:
            with self.db.connection() as conn:
                placeholders = ",".join("?" for _ in path_to_node)
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT source_path, target_path
                    FROM links
                    WHERE source_path IN ({placeholders})
                      AND target_path IN ({placeholders})
                      AND source_path != target_path
                    """,
                    tuple(path_to_node.keys()) + tuple(path_to_node.keys()),
                ).fetchall()
                for r in rows:
                    n_from = path_to_node.get(r["source_path"])
                    n_to = path_to_node.get(r["target_path"])
                    if n_from and n_to:
                        fs, ts = _pick_side(n_to["x"] - n_from["x"], n_to["y"] - n_from["y"])
                        edges.append(
                            {
                                "id": _canvas_id(),
                                "fromNode": n_from["id"],
                                "fromSide": fs,
                                "toNode": n_to["id"],
                                "toSide": ts,
                                "label": "wikilink",
                            }
                        )

                ai_rows = conn.execute(
                    f"""
                    SELECT source_path, target_path, relation_type
                    FROM ai_relations
                    WHERE source_path IN ({placeholders})
                      AND target_path IN ({placeholders})
                    """,
                    tuple(path_to_node.keys()) + tuple(path_to_node.keys()),
                ).fetchall()
                for ar in ai_rows:
                    n_from = path_to_node.get(ar["source_path"])
                    n_to = path_to_node.get(ar["target_path"])
                    if n_from and n_to:
                        fs, ts = _pick_side(n_to["x"] - n_from["x"], n_to["y"] - n_from["y"])
                        edges.append(
                            {
                                "id": _canvas_id(),
                                "fromNode": n_from["id"],
                                "fromSide": fs,
                                "toNode": n_to["id"],
                                "toSide": ts,
                                "label": str(ar["relation_type"]),
                            }
                        )

        canvas_data = {"nodes": nodes, "edges": edges}
        slug = re.sub(r'[<>:"/\\|?*]+', "", topic_clean).strip()[:70] or "Mapa"
        out_path = target_path.strip() or f"Mapas/{slug}.canvas"
        if not out_path.lower().endswith(".canvas"):
            out_path += ".canvas"

        written_path, backup_path = self.vault.write_note(
            out_path,
            json.dumps(canvas_data, ensure_ascii=False, indent=2),
            overwrite=True,
            create_backup=True,
        )

        return {
            "ok": True,
            "path": written_path,
            "backup_path": backup_path,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "canvas": canvas_data,
        }

    def list_canvases(self) -> list[dict[str, Any]]:
        if not self.vault.is_configured():
            return []
        root = self.vault.vault_root
        items: list[dict[str, Any]] = []
        for p in root.rglob("*.canvas"):
            rel_parts = p.relative_to(root).parts
            if any(part.lower() in {".obsidian", ".git", ".trash"} for part in rel_parts):
                continue
            rel = p.relative_to(root).as_posix()
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                nodes = len(data.get("nodes") or [])
                edges = len(data.get("edges") or [])
            except Exception:
                nodes, edges = 0, 0
            items.append({"path": rel, "name": p.stem, "nodes": nodes, "edges": edges})
        items.sort(key=lambda x: x["path"].lower())
        return items

    def read_canvas(self, rel_path: str) -> dict[str, Any]:
        raw = self.vault.read_raw(rel_path)
        return {"path": rel_path, "canvas": json.loads(raw)}
