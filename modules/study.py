"""AI Study Assistant (Module 7): explanations, flashcards, quizzes, gaps, and learning paths."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from ai.openrouter import OpenRouterClient, OpenRouterError
from ai.prompts import STUDY_SYSTEM_PROMPT
from config import Config
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.retrieval import RetrievalEngine
from memory.vault_manager import VaultManager


def _parse_json_payload(text: str) -> Any:
    cleaned = text.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    match = re.search(r"(\[.*\]|\{.*\})", cleaned, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return None


class StudyAssistantModule:
    """Turns Obsidian notes into personalized study materials and detects knowledge gaps."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        retrieval: RetrievalEngine,
        openrouter: OpenRouterClient,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.retrieval = retrieval
        self.openrouter = openrouter

    def _collect_study_context(self, topic: str, note_paths: list[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
        sources: list[dict[str, Any]] = []
        blocks: list[str] = []
        if note_paths:
            for p in note_paths[:6]:
                try:
                    parsed = self.vault.parse_note(p)
                    blocks.append(f"### {parsed.title} ([[{parsed.stem}]])\n{parsed.body[:2200]}")
                    sources.append({"note": parsed.title, "path": parsed.rel_path, "wikilink": f"[[{parsed.stem}]]"})
                except Exception:
                    continue
        if not blocks and topic.strip():
            rag = self.retrieval.retrieve(topic, max_chunks=6, max_chars=7500)
            return rag.context_text, rag.sources
        return "\n\n---\n\n".join(blocks), sources

    def detect_knowledge_gaps(self) -> dict[str, Any]:
        """Deterministically detects unresolved wikilinks and underdeveloped stub notes."""
        with self.db.connection() as conn:
            unresolved = conn.execute(
                """
                SELECT l.target_name, COUNT(DISTINCT l.source_path) AS mention_count,
                       GROUP_CONCAT(DISTINCT n.stem) AS mentioned_in
                FROM links l
                JOIN notes n ON n.id = l.source_note_id
                WHERE l.target_path IS NULL
                GROUP BY LOWER(l.target_name)
                ORDER BY mention_count DESC
                LIMIT 25
                """
            ).fetchall()

            stubs = conn.execute(
                """
                SELECT path, stem, title, word_count, category
                FROM notes
                WHERE word_count < 80 AND category NOT IN ('templates', 'daily', 'maps')
                ORDER BY word_count ASC
                LIMIT 20
                """
            ).fetchall()

        return {
            "ok": True,
            "missing_concepts": [
                {
                    "concept": str(r["target_name"]),
                    "mention_count": int(r["mention_count"]),
                    "mentioned_in": str(r["mentioned_in"] or "").split(",")[:5],
                }
                for r in unresolved
            ],
            "underdeveloped_notes": [dict(r) for r in stubs],
        }

    def generate_study_material(
        self,
        *,
        action: str,
        topic: str = "",
        level: str = "intermedio",
        note_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generates explanation, summary, flashcards, quiz, or learning path from notes."""
        if action == "gaps":
            gaps = self.detect_knowledge_gaps()
            return {"ok": True, "action": "gaps", "gaps": gaps, "ai_used": False}

        context_text, sources = self._collect_study_context(topic, note_paths)
        if not context_text.strip():
            return {
                "ok": True,
                "action": action,
                "content": "No se encontraron apuntes suficientes en tu bóveda sobre ese tema.",
                "items": [],
                "sources": [],
                "ai_used": False,
            }

        ai_used = False
        ai_warning = ""
        result_data: dict[str, Any] = {"ok": True, "action": action, "sources": sources}

        if action == "flashcards":
            cards = []
            if self.config.has_api_key():
                try:
                    prompt = (
                        f"Tema: {topic or 'Notas seleccionadas'}\nNivel: {level}\n\n"
                        f"Apuntes reales:\n{context_text}\n\n"
                        "Genera entre 5 y 8 flashcards de pregunta/respuesta basadas en estos apuntes. "
                        'Devuelve ÚNICAMENTE un JSON array: [{"front": "...", "back": "...", "source": "[[Nota]]"}].'
                    )
                    res = self.openrouter.chat_completion(
                        [{"role": "system", "content": STUDY_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                        use_cache=True,
                        cache_operation="study_flashcards",
                        related_paths=[s["path"] for s in sources],
                        task_type="study",
                    )
                    parsed = _parse_json_payload(res.content)
                    if isinstance(parsed, list):
                        cards = parsed
                        ai_used = True
                except OpenRouterError as exc:
                    ai_warning = str(exc)

            if not cards:
                # Deterministic fallback from headings/sentences
                for src in sources[:5]:
                    cards.append(
                        {
                            "front": f"¿Qué ideas principales trata tu nota {src['wikilink']}?",
                            "back": src.get("excerpt") or f"Revisa el contenido de {src['path']}",
                            "source": src["wikilink"],
                        }
                    )
            result_data["items"] = cards
            result_data["markdown"] = "\n\n".join(
                f"### Tarjeta {i+1}\n**P:** {c.get('front','')}\n**R:** {c.get('back','')}\n*Fuente:* {c.get('source','')}"
                for i, c in enumerate(cards)
            )

        elif action == "quiz":
            questions = []
            if self.config.has_api_key():
                try:
                    prompt = (
                        f"Tema: {topic or 'Notas seleccionadas'}\nNivel: {level}\n\n"
                        f"Apuntes reales:\n{context_text}\n\n"
                        "Crea un test de 5 preguntas tipo test de opción múltiple (4 opciones cada una). "
                        'Devuelve ÚNICAMENTE un JSON array: [{"question": "...", "options": ["A", "B", "C", "D"], "correct_index": 0, "explanation": "...", "source": "[[Nota]]"}].'
                    )
                    res = self.openrouter.chat_completion(
                        [{"role": "system", "content": STUDY_SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                        use_cache=True,
                        cache_operation="study_quiz",
                        related_paths=[s["path"] for s in sources],
                        task_type="study",
                    )
                    parsed = _parse_json_payload(res.content)
                    if isinstance(parsed, list):
                        questions = parsed
                        ai_used = True
                except OpenRouterError as exc:
                    ai_warning = str(exc)
            result_data["items"] = questions
            result_data["markdown"] = "\n\n".join(
                f"**{i+1}. {q.get('question','')}**\n"
                + "\n".join(f"- {opt}" for opt in q.get("options", []))
                + f"\n> Respuesta: {q.get('explanation','')}"
                for i, q in enumerate(questions)
            )

        else:
            # explain | summary | learning_path
            instruction = {
                "explain": f"Explica el tema '{topic}' adaptado al nivel '{level}' usando los apuntes reales y citando [[wikilinks]].",
                "summary": f"Crea un resumen estructurado de estudio sobre '{topic}' a partir de los apuntes.",
                "learning_path": f"Diseña una ruta de aprendizaje ordenada paso a paso para dominar '{topic}', indicando qué ya existe en los apuntes y qué falta estudiar.",
            }.get(action, f"Explica '{topic}' con nivel '{level}'.")

            content = ""
            if self.config.has_api_key():
                try:
                    res = self.openrouter.chat_completion(
                        [
                            {"role": "system", "content": STUDY_SYSTEM_PROMPT},
                            {"role": "user", "content": f"{instruction}\n\nApuntes:\n{context_text}"},
                        ],
                        use_cache=True,
                        cache_operation=f"study_{action}_{level}",
                        related_paths=[s["path"] for s in sources],
                        task_type="study",
                    )
                    content = res.content.strip()
                    ai_used = True
                except OpenRouterError as exc:
                    ai_warning = str(exc)
            if not content:
                src_list = "\n".join(f"- {s['wikilink']} (`{s['path']}`)" for s in sources) or "- Apuntes locales"
                clean_notes = "\n\n".join(
                    p.strip() for p in context_text.split("\n---\n") if p.strip()
                )[:5500]
                content = (
                    f"# Material de estudio: {topic or 'Notas seleccionadas'}\n\n"
                    f"> [!abstract] Resumen estructurado de estudio · Nivel {level}\n"
                    f"> Síntesis organizada directamente desde {len(sources) or 1} fuente(s) de tu bóveda.\n\n"
                    f"## Fuentes consultadas\n\n{src_list}\n\n"
                    f"## Contenido estructurado\n\n{clean_notes}\n\n"
                    f"## Checklist de repaso activo\n\n"
                    f"- [ ] Explicar los conceptos centrales con tus propias palabras\n"
                    f"- [ ] Relacionar este tema con al menos dos notas de tu bóveda\n"
                    f"- [ ] Resolver dudas o huecos detectados en los apartados anteriores\n"
                )
            result_data["content"] = content
            result_data["markdown"] = content

        result_data["ai_used"] = ai_used
        result_data["ai_warning"] = ai_warning
        return result_data

    def save_study_note(self, title: str, markdown_body: str, folder: str = "Notas/Estudio") -> dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        slug = re.sub(r'[<>:"/\\|?*]+', "", title).strip()[:75] or f"Estudio-{today}"
        fm = {"type": "study", "created": today, "status": "draft", "tags": ["estudio"]}
        full = self.vault.render_markdown(fm, markdown_body)
        target = f"{folder.strip('/')}/{slug}.md"
        written, backup_path = self.vault.write_note(target, full, overwrite=True, create_backup=True)
        self.indexer.index_single_file(written)
        return {"ok": True, "path": written, "backup_path": backup_path}
