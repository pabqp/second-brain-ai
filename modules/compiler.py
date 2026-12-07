"""Personal Knowledge Compiler (Module 10) & Creative Idea Generator (Module 9)."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from ai.prompts import COMPILER_SYSTEM_PROMPT, IDEA_SYSTEM_PROMPT
from config import Config
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.search import SearchEngine
from memory.vault_manager import VaultManager

logger = logging.getLogger("second_brain.compiler")


def _clean_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "", name).strip()[:80] or "Documento"


class CompilerAndIdeasModule:
    """Synthesizes multi-note knowledge guides and generates cross-domain creative ideas."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        search_engine: SearchEngine,
        openrouter: OpenRouterClient,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.search_engine = search_engine
        self.openrouter = openrouter

    # ---- Module 10: Personal Knowledge Compiler ----

    def compile_knowledge(
        self,
        *,
        title: str,
        note_paths: list[str] | None = None,
        topic_query: str = "",
        save_to_vault: bool = True,
        target_folder: str = "Notas",
    ) -> dict[str, Any]:
        """Combines multiple notes into a structured synthesized guide with source citations."""
        selected: list[dict[str, Any]] = []
        if note_paths:
            for p in note_paths[:12]:
                try:
                    parsed = self.vault.parse_note(p)
                    selected.append(
                        {
                            "path": parsed.rel_path,
                            "stem": parsed.stem,
                            "title": parsed.title,
                            "tags": [t for t, _ in parsed.tags],
                            "body": parsed.body,
                        }
                    )
                except Exception:
                    continue
        elif topic_query.strip():
            hits = self.search_engine.search(query=topic_query, limit=8)
            for h in hits:
                try:
                    parsed = self.vault.parse_note(h["path"])
                    selected.append(
                        {
                            "path": parsed.rel_path,
                            "stem": parsed.stem,
                            "title": parsed.title,
                            "tags": [t for t, _ in parsed.tags],
                            "body": parsed.body,
                        }
                    )
                except Exception:
                    continue

        if not selected:
            raise ValueError("No se encontraron notas válidas para compilar.")

        doc_title = title.strip() or (f"Guía compilada: {topic_query}" if topic_query else "Documento compilado")
        today = datetime.now().strftime("%Y-%m-%d")

        # Deterministic overlap & tag summary
        all_tags: list[str] = []
        for n in selected:
            for t in n["tags"]:
                if t not in all_tags:
                    all_tags.append(t)

        sources_refs = [f"[[{n['stem']}]]" for n in selected]
        ai_used = False
        ai_warning = ""
        compiled_body = ""

        if self.config.has_api_key():
            try:
                notes_bundle = []
                budget_per_note = max(1000, 12000 // len(selected))
                for n in selected:
                    notes_bundle.append(
                        f"=== NOTA: {n['title']} ([[{n['stem']}]] | {n['path']}) ===\n{n['body'][:budget_per_note]}"
                    )
                prompt = (
                    f"Título objetivo: {doc_title}\n"
                    f"Notas fuente ({len(selected)}): {', '.join(sources_refs)}\n\n"
                    "Analiza duplicidades, agrupa conceptos complementarios por secciones claras, "
                    "no omitas información técnica relevante e incluye referencias [[wikilink]] a cada nota usada.\n\n"
                    + "\n\n".join(notes_bundle)
                )
                res = self.openrouter.chat_completion(
                    [
                        {"role": "system", "content": COMPILER_SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    max_tokens=max(self.config.ai_max_tokens, 2600),
                    use_cache=True,
                    cache_operation="knowledge_compile",
                    related_paths=[n["path"] for n in selected],
                    task_type="compiler",
                )
                compiled_body = res.content.strip()
                ai_used = True
            except OpenRouterError as exc:
                ai_warning = str(exc)

        if not compiled_body:
            # Structured deterministic compilation fallback
            meta_rows = [
                "| Nota fuente | Ruta en bóveda | Etiquetas |",
                "| --- | --- | --- |",
            ]
            for n in selected:
                tags_str = ", ".join(f"`#{t}`" for t in n["tags"][:4]) or "—"
                meta_rows.append(f"| [[{n['stem']}]] | `{n['path']}` | {tags_str} |")

            sections = [
                f"# {doc_title}\n",
                f"> [!abstract] Guía compilada ({len(selected)} fuentes integradas)\n"
                f"> Compilación estructurada generada a partir de tus notas locales en Obsidian.\n",
                "\n".join(meta_rows) + "\n",
                "## Síntesis por fuentes\n",
            ]
            for n in selected:
                excerpt_clean = n["body"].strip()
                if len(excerpt_clean) > 1500:
                    cut = excerpt_clean.rfind("\n\n", 400, 1500)
                    if cut == -1:
                        cut = excerpt_clean.rfind(". ", 400, 1500)
                    excerpt_clean = excerpt_clean[: (cut + 1 if cut > 0 else 1500)].strip() + "\n\n_(ver nota completa en su enlace)_"
                sections.append(f"### {n['title']} · [[{n['stem']}]]\n\n{excerpt_clean}\n")
            sections.append("## Referencias originales\n\n" + "\n".join(f"- [[{n['stem']}]] (`{n['path']}`)" for n in selected))
            compiled_body = "\n".join(sections)

        fm = {
            "type": "compiled-guide",
            "created": today,
            "status": "draft",
            "tags": all_tags[:10] or ["compilacion"],
            "sources": sources_refs,
        }
        full_markdown = self.vault.render_markdown(fm, compiled_body)

        written_path = ""
        if save_to_vault:
            folder = target_folder.strip().strip("/") or "Notas"
            candidate = f"{folder}/{_clean_filename(doc_title)}.md"
            written_path, _ = self.vault.write_note(candidate, full_markdown, overwrite=True, create_backup=True)
            self.indexer.index_single_file(written_path)

        return {
            "ok": True,
            "title": doc_title,
            "saved_path": written_path,
            "source_count": len(selected),
            "sources": [{"title": n["title"], "path": n["path"], "wikilink": f"[[{n['stem']}]]"} for n in selected],
            "ai_used": ai_used,
            "ai_warning": ai_warning,
            "markdown": full_markdown,
        }

    # ---- Module 9: Idea Generator ----

    def generate_ideas(
        self,
        *,
        focus_topic: str = "",
        mode: str = "cross_domain",
        save_draft: bool = True,
    ) -> dict[str, Any]:
        """Crosses notes across domains and surfaces forgotten ideas to propose new projects/experiments."""
        with self.db.connection() as conn:
            diverse_notes = conn.execute(
                """
                SELECT path, stem, title, category, excerpt, updated_at
                FROM notes
                WHERE category NOT IN ('templates', 'daily')
                ORDER BY updated_at DESC
                LIMIT 30
                """
            ).fetchall()
            forgotten_ideas = conn.execute(
                """
                SELECT path, stem, title, excerpt, updated_at
                FROM notes
                WHERE LOWER(folder) LIKE '%inbox/ideas%' OR LOWER(note_type) = 'idea'
                ORDER BY updated_at ASC
                LIMIT 10
                """
            ).fetchall()

        if not diverse_notes and not forgotten_ideas:
            return {
                "ok": True,
                "content": "Tu bóveda aún no tiene suficientes notas indexadas para cruzar ideas. Captura algunas notas o ideas en `Ideas/` primero.",
                "saved_path": "",
                "ai_used": False,
            }

        # Group by category/folder for cross-domain sampling
        by_cat: dict[str, list[dict[str, Any]]] = {}
        for r in diverse_notes:
            by_cat.setdefault(str(r["category"]), []).append(dict(r))

        sampled: list[dict[str, Any]] = []
        for cat_notes in by_cat.values():
            sampled.extend(cat_notes[:3])
        sampled = sampled[:12]
        old_ideas = [dict(r) for r in forgotten_ideas[:5]]

        today = datetime.now().strftime("%Y-%m-%d")
        ai_used = False
        ai_warning = ""
        ideas_md = ""

        if self.config.has_api_key():
            try:
                notes_summary = "\n".join(
                    f"- [[{n['stem']}]] [{n['category']}]: {n['excerpt'][:180]}" for n in sampled
                )
                forgotten_summary = "\n".join(
                    f"- [[{n['stem']}]] (antigua, {n['updated_at'][:10]}): {n['excerpt'][:180]}" for n in old_ideas
                ) or "- Ninguna idea antigua detectada."

                prompt = (
                    f"Modo de generación: {mode}\n"
                    f"Enfoque opcional del usuario: {focus_topic or 'Cruce libre entre ámbitos'}\n\n"
                    f"Notas activas de distintos ámbitos:\n{notes_summary}\n\n"
                    f"Ideas antiguas o en Inbox:\n{forgotten_summary}\n\n"
                    "Genera:\n"
                    "1. 3 ideas de proyectos que combinen ámbitos distintos de estas notas.\n"
                    "2. 2 experimentos pequeños ejecutables esta semana.\n"
                    "3. Usos alternativos o reactivación de ideas antiguas.\n"
                    "4. Oportunidades de aprendizaje.\n"
                    "Cita las notas reales con [[wikilink]]."
                )
                res = self.openrouter.chat_completion(
                    [
                        {"role": "system", "content": IDEA_SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.65,
                    task_type="compiler",
                )
                ideas_md = res.content.strip()
                ai_used = True
            except OpenRouterError as exc:
                ai_warning = str(exc)

        if not ideas_md:
            # Deterministic cross-domain pairing fallback
            lines = ["# Ideas y cruces detectados (modo local)\n"]
            if len(sampled) >= 2:
                lines.append("## Posibles cruces entre ámbitos")
                for i in range(min(3, len(sampled) - 1)):
                    a, b = sampled[i], sampled[(i + len(sampled) // 2) % len(sampled)]
                    if a["path"] != b["path"]:
                        lines.append(
                            f"- Combinar **[[{a['stem']}]]** ({a['category']}) con **[[{b['stem']}]]** ({b['category']})."
                        )
            if old_ideas:
                lines.append("\n## Ideas antiguas para retomar")
                for o in old_ideas:
                    lines.append(f"- [[{o['stem']}]] — {o['excerpt'][:140]}")
            ideas_md = "\n".join(lines)

        saved_path = ""
        if save_draft:
            slug = _clean_filename(f"Ideas - {focus_topic or today}")
            fm = {"type": "idea", "created": today, "status": "active", "tags": ["ideas", "creatividad"]}
            full_doc = self.vault.render_markdown(fm, ideas_md)
            saved_path, _ = self.vault.write_note(
                f"Ideas/{slug}.md",
                full_doc,
                overwrite=True,
                create_backup=True,
            )
            self.indexer.index_single_file(saved_path)

        return {
            "ok": True,
            "content": ideas_md,
            "saved_path": saved_path,
            "sampled_notes": [f"[[{n['stem']}]]" for n in sampled],
            "forgotten_ideas": [f"[[{o['stem']}]]" for o in old_ideas],
            "ai_used": ai_used,
            "ai_warning": ai_warning,
        }
