"""Knowledge Ingestion Engine (CODE: Capture -> Organize -> Distill).

Supports full multi-page PDFs (map-reduce + scanned-page vision OCR), images,
audio recordings, video (keyframes + spoken transcript), Office docs, Web URLs,
voice dictation, and raw text.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import threading
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from ai.model_manager import ModelManager
from ai.openrouter import OpenRouterClient, OpenRouterError, build_ssl_context
from ai.prompts import CHUNK_DISTILL_PROMPT, INGESTION_SYSTEM_PROMPT, VISION_ANALYSIS_PROMPT
from config import Config
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.search import SearchEngine, extract_search_terms
from memory.vault_manager import VaultManager
from modules.media import ExtractedMedia, MediaProcessor

logger = logging.getLogger("second_brain.ingestion")

_URL_ONLY_RE = re.compile(r"^\s*(https?://[^\s]+)\s*$", re.IGNORECASE)
_BINARY_ASSET_KINDS = {"pdf", "image", "audio", "video", "office"}
_KIND_LABELS = {
    "pdf": "Documento PDF",
    "image": "Imagen / Visual",
    "audio": "Audio",
    "video": "Vídeo",
    "office": "Documento / Datos",
    "html": "Documento HTML",
    "web": "Página web",
    "text": "Nota / Texto",
    "concept": "Nota / Concepto",
}


def _format_media_specs(extracted_media: ExtractedMedia | None, chunks_count: int) -> str:
    parts: list[str] = []
    if extracted_media:
        meta = extracted_media.metadata or {}
        if meta.get("format"):
            parts.append(str(meta["format"]))
        if meta.get("pages"):
            parts.append(f"{meta['pages']} págs")
        if meta.get("slides"):
            parts.append(f"{meta['slides']} diapositivas")
        if meta.get("sheets"):
            parts.append(f"{meta['sheets']} hojas")
        if meta.get("rows") and meta.get("columns"):
            parts.append(f"{meta['rows']}×{meta['columns']} tabla")
        if meta.get("width") and meta.get("height"):
            parts.append(f"{meta['width']}×{meta['height']}px")
        if meta.get("duration_seconds"):
            secs = float(meta["duration_seconds"])
            parts.append(f"{int(secs // 60)}m {int(secs % 60):02d}s" if secs >= 60 else f"{round(secs, 1)}s")
        if meta.get("vision_ocr_pages"):
            parts.append(f"OCR visual ({len(meta['vision_ocr_pages'])} págs)")
    if chunks_count > 1:
        parts.append(f"{chunks_count} bloques analizados")
    return " · ".join(parts)


def _clean_sentence_slice(text: str, max_chars: int) -> str:
    txt = text.strip()
    if len(txt) <= max_chars:
        return txt
    cut = txt.rfind("\n\n", max_chars // 2, max_chars)
    if cut == -1:
        cut = txt.rfind(". ", max_chars // 2, max_chars)
    if cut == -1:
        cut = txt.rfind("\n", max_chars // 2, max_chars)
    if cut <= 0:
        cut = max_chars
    else:
        cut += 1
    return txt[:cut].rstrip() + "…"


_SYNTHETIC_NOISE_TERMS = {
    "texto",
    "completo",
    "extraído",
    "extraido",
    "página",
    "pagina",
    "páginas",
    "paginas",
    "diapositiva",
    "diapositivas",
    "hoja",
    "hojas",
    "transcripción",
    "transcripcion",
    "fotograma",
    "fotogramas",
    "lote",
    "documento",
    "contenido",
    "análisis",
    "analisis",
    "visual",
}
_TAG_STOPWORDS = _SYNTHETIC_NOISE_TERMS | {
    "de", "la", "que", "el", "en", "y", "a", "los", "del", "se", "las", "por", "un", "para", "con",
    "no", "una", "su", "al", "lo", "como", "cómo", "mas", "más", "pero", "sus", "le", "ya", "o",
    "este", "esta", "estos", "estas", "ese", "esa", "eso", "esto", "sí", "si", "porque", "entre",
    "cuando", "cuándo", "muy", "sin", "sobre", "también", "me", "hasta", "hay", "donde", "dónde",
    "quien", "quién", "desde", "todo", "todos", "toda", "todas", "uno", "unos", "una", "unas",
    "otro", "otros", "otra", "otras", "cual", "cuál", "cuales", "cuáles", "cada", "cualquier",
    "mediante", "hacia", "bajo", "tras", "durante", "ante", "antes", "después", "despues", "solo",
    "sólo", "mismo", "misma", "poco", "mucho", "nada", "algo", "algún", "alguno", "algunos",
    "puede", "pueden", "permite", "permiten", "tiene", "tienen", "hace", "hacen", "ser", "son",
    "está", "están", "era", "fue", "sido", "debe", "deben", "ejemplo", "ejemplos", "guía", "guia",
    "material", "didáctico", "didactico", "edición", "edicion", "objetivo", "lenguaje", "claro",
    "explicada", "explicado", "explica", "incluye", "incluyen", "funcionan", "funciona", "persigue",
    "persiguen", "reconocer", "reconocerlos", "prevenir", "prevenirlos", "posible", "posibles",
    "parte", "partes", "punto", "puntos", "caso", "casos", "tipo", "tipos", "forma", "formas",
    "manera", "nivel", "niveles", "aspecto", "aspectos", "sección", "seccion", "secciones", "bloque",
    "bloques", "captura", "entrada", "directa", "siguiente", "siguientes", "resumen", "ejecutivo",
    "desarrollo", "estructurado", "síntesis", "sintesis", "fuente", "fuentes", "relación", "relaciones",
    "clave", "claves", "general", "generales", "principal", "principales", "importante", "importantes",
    "básico", "basico", "avanzado", "referencia", "referencias", "uso", "usos", "través", "traves",
    "contra", "según", "segun", "buscan", "destacan", "comprometen", "afectan", "modernos", "modernas",
    "entornos", "comprende", "estudiarse", "manual", "defensiva", "documento",
    "índice", "indice", "detectado", "detectados", "inicial", "iniciales", "anexo", "desplegable",
    "the", "and", "for", "with", "from", "that", "this", "into", "what", "how", "when", "which",
}
_WRAPPER_HEADING_RE = re.compile(
    r"^\s*#{1,4}\s*(?:Texto completo extraído del PDF|Transcripción completa del audio|"
    r"Transcripción del audio del vídeo|Contenido del documento|Análisis visual y OCR[^\n]*|"
    r"Lote visual \d+|Parte \d+/\d+)\s*$",
    re.IGNORECASE,
)


def _strip_accents(val: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", val) if not unicodedata.combining(ch))


def _to_hashtag_slug(raw_phrase: str, max_words: int = 3) -> str:
    """Normalizes any concept or tag phrase into a clean searchable Obsidian hashtag (without #)."""
    s = str(raw_phrase or "").strip().lstrip("#")
    if not s:
        return ""
    # Strip trailing parenthetical clarification like "Evil Twin (punto falso)" unless parens hold all text
    no_parens = re.sub(r"\s*\([^)]*\)", "", s).strip()
    if len(no_parens) >= 3:
        s = no_parens

    # Preserve intentional Obsidian subtag hierarchy (`area/subtema`)
    if "/" in s and " " not in s and len(s) <= 45:
        parts = [re.sub(r"[^a-zA-Z0-9À-ÿ_-]", "-", p.strip().lower()).strip("-_") for p in s.split("/")]
        parts = [p for p in parts if p and p not in _TAG_STOPWORDS]
        slug = "/".join(parts)
        return slug if len(slug) >= 2 and not slug.isdigit() else ""

    tokens = [w for w in re.findall(r"[A-Za-zÀ-ÿ0-9]+", s.lower()) if len(w) >= 2]
    meaningful = [w for w in tokens if _strip_accents(w) not in _TAG_STOPWORDS and w not in _TAG_STOPWORDS]
    if not meaningful:
        return ""
    picked = meaningful[:max_words]
    slug = "-".join(picked)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_")
    if len(slug) < 2 or slug.isdigit() or _strip_accents(slug) in _TAG_STOPWORDS:
        return ""
    return slug[:40]


def _rank_document_terms(clean_text: str, title: str = "") -> list[str]:
    """Ranks meaningful single and multi-word terms across the whole document by frequency & structure."""
    scores: Counter[str] = Counter()
    # Weight title & headings highly
    if title:
        for t in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]{2,}", title.lower()):
            if _strip_accents(t) not in _TAG_STOPWORDS:
                scores[t] += 6
    for h_m in re.finditer(r"^\s*#{1,4}\s+(.+)$", clean_text[:60000], re.MULTILINE):
        h = h_m.group(1).strip()
        if re.match(r"^(?:Página|Diapositiva|Hoja|Parte)\s+\d+$", h, re.IGNORECASE):
            continue
        for w in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]{2,}", h.lower()):
            if _strip_accents(w) not in _TAG_STOPWORDS:
                scores[w] += 4
    # Multi-word capitalized technical phrases & hyphenated terms (e.g. Evil Twin, Pass-the-Hash, Active Directory)
    for tc in re.findall(r"\b[A-Z][A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|\b[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){1,2}\b", clean_text[:60000]):
        tok = tc.strip().lower()
        if len(tok) >= 4 and _strip_accents(tok) not in _TAG_STOPWORDS:
            scores[tok] += 3
    # Acronyms & uppercase/mixed technical names (SQLi, XSS, DDoS, MitM, Kerberoasting...)
    for ac in re.findall(r"\b(?:[A-Z][A-Z0-9]{1,8}i?|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b", clean_text[:60000]):
        low = ac.lower()
        if _strip_accents(low) not in _TAG_STOPWORDS and len(low) >= 2:
            scores[low] += 3
    # Full document vocabulary frequency
    for w in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]{3,}", clean_text[:70000].lower()):
        w_clean = w.strip("-_")
        if len(w_clean) >= 4 and _strip_accents(w_clean) not in _TAG_STOPWORDS and not w_clean.isdigit():
            scores[w_clean] += 1

    seen_norm: set[str] = set()
    ordered: list[str] = []
    for term, _ in scores.most_common(40):
        norm = _strip_accents(term)
        if norm not in seen_norm:
            seen_norm.add(norm)
            ordered.append(term)
    return ordered


def _extract_content_hashtags(
    *,
    clean_text: str,
    title: str,
    summary: str,
    explanation: str,
    key_ideas: list[str],
    keywords: list[str],
    entities: dict[str, list[str]],
    ai_tags: list[str],
    media_kind: str,
    max_tags: int = 22,
) -> list[str]:
    """Generates rich, diverse, non-redundant Obsidian hashtags strictly from document content."""
    selected: list[str] = []
    seen_norm: set[str] = set()

    def _add_tag(candidate: str, max_words: int = 3) -> None:
        if len(selected) >= max_tags:
            return
        slug = _to_hashtag_slug(candidate, max_words=max_words)
        if not slug:
            return
        norm = _strip_accents(slug)
        if norm in seen_norm:
            return
        seen_norm.add(norm)
        selected.append(slug)

    # 1. AI-curated domain hashtags first
    for t in ai_tags:
        _add_tag(t, max_words=3)

    # 2. Title & explicit entities (split subphrases neatly)
    for part in re.split(r"[:—|]", title):
        _add_tag(part, max_words=3)
    for k in ("concepts", "tools", "methods", "people"):
        for item in entities.get(k) or []:
            _add_tag(item, max_words=3)

    # 3. Real headings (split composite headings like "Red local: DDoS, MitM y ARP Spoofing")
    all_structured = f"{explanation}\n{clean_text[:50000]}"
    for h_match in re.finditer(r"^\s*#{1,4}\s+(.+)$", all_structured, re.MULTILINE):
        h_txt = h_match.group(1).strip()
        if re.match(r"^(?:Página|Diapositiva|Hoja|Parte)\s+\d+$", h_txt, re.IGNORECASE):
            continue
        if h_txt.lower() in {"índice por páginas del documento", "puntos iniciales detectados", "contenido principal"}:
            continue
        for sub in re.split(r"[:,—/|]|\s+y\s+", h_txt):
            _add_tag(sub, max_words=3)

    # 4. Multi-word technical phrases & hyphenated terms from body (e.g. Evil Twin, Active Directory, Pass-the-Hash)
    tc_counts: Counter[str] = Counter()
    for tc in re.findall(r"\b[A-Z][A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|\b[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){1,2}\b", clean_text[:60000]):
        if len(tc) >= 4:
            tc_counts[tc.strip()] += 1
    for tc, _cnt in tc_counts.most_common(12):
        _add_tag(tc, max_words=3)

    for bold_match in re.finditer(r"\*\*([A-Za-zÀ-ÿ0-9][^*\n]{2,42})\*\*", f"{summary}\n{explanation}"):
        _add_tag(bold_match.group(1).rstrip(":"), max_words=3)

    # 5. Technical acronyms & camelCase identifiers like (SQLi), XSS, MitM, DDoS, PMKID, Kerberoasting
    acronym_counts: Counter[str] = Counter()
    for ac in re.findall(r"\(([A-Za-z][A-Za-z0-9/-]{1,10})\)|\b([A-Z][A-Z0-9]{2,8}i?|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b", clean_text[:60000]):
        tok = (ac[0] or ac[1]).strip()
        if tok and _strip_accents(tok.lower()) not in _TAG_STOPWORDS and not tok.isdigit():
            acronym_counts[tok] += 1
    for tok, _cnt in acronym_counts.most_common(10):
        _add_tag(tok, max_words=1)

    # 6. Keywords & weighted full-document frequency terms
    for kw in keywords:
        _add_tag(kw, max_words=3)

    freq: Counter[str] = Counter()
    for weight, blob in ((3, f"{title}\n{summary}"), (2, explanation), (1, clean_text[:70000])):
        for w in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]{3,}", blob.lower()):
            w_clean = w.strip("-_")
            norm_w = _strip_accents(w_clean)
            if len(w_clean) < 4 or norm_w in _TAG_STOPWORDS or w_clean.isdigit():
                continue
            freq[w_clean] += weight

    for word, _cnt in freq.most_common(25):
        _add_tag(word, max_words=1)

    # 7. Useful format/channel tag at the end without drowning content tags
    if media_kind in {"pdf", "image", "audio", "video", "office", "web"}:
        _add_tag(media_kind, max_words=1)

    if not selected:
        selected = ["conocimiento"]
    return selected[:max_tags]


def _strip_wrapper_headings(raw_text: str) -> str:
    kept = [ln for ln in raw_text.splitlines() if not _WRAPPER_HEADING_RE.match(ln.strip())]
    return "\n".join(kept).strip()


def _build_local_structured_fallback(raw_text: str, fallback_title: str) -> tuple[str, str, list[str]]:
    """Builds clean structured summary, organized sections, and key ideas when AI is off/unavailable."""
    cleaned_raw = _strip_wrapper_headings(raw_text)
    lines = cleaned_raw.splitlines()
    narrative_sentences: list[str] = []
    bullet_ideas: list[str] = []
    headings: list[str] = []
    page_sections: list[tuple[str, str]] = []
    current_page_label = ""
    current_page_snippet = ""

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#"):
            clean_h = s.lstrip("#").strip()
            if clean_h and not clean_h.lower().startswith("contenido íntegro"):
                if re.match(r"^Página \d+$", clean_h, re.IGNORECASE):
                    if current_page_label and current_page_snippet:
                        page_sections.append((current_page_label, current_page_snippet))
                    current_page_label = clean_h
                    current_page_snippet = ""
                else:
                    headings.append(clean_h)
            continue
        if s.startswith("|") or s.startswith("---"):
            continue
        if re.match(r"^[-*•]\s+", s) or re.match(r"^\d+[.)]\s+", s):
            cleaned_b = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", s).strip()
            if len(cleaned_b) > 12:
                bullet_ideas.append(cleaned_b)
                if current_page_label and not current_page_snippet:
                    current_page_snippet = _clean_sentence_slice(cleaned_b, 140)
            continue
        clean_prose = re.sub(r"^\[\d{2}:\d{2}\s*-\s*\d{2}:\d{2}\]\s*", "", s).strip()
        if len(clean_prose) > 20:
            narrative_sentences.append(clean_prose)
            if current_page_label and not current_page_snippet:
                current_page_snippet = _clean_sentence_slice(clean_prose, 140)

    if current_page_label and current_page_snippet:
        page_sections.append((current_page_label, current_page_snippet))

    # Executive summary
    joined_prose = " ".join(narrative_sentences)
    sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", joined_prose) if len(x.strip()) > 20]
    summary_core = _clean_sentence_slice(" ".join(sentences[:4]), 520) if sentences else _clean_sentence_slice(cleaned_raw, 480)
    total_sects = len(page_sections) or len(headings)
    if len(page_sections) >= 3:
        summary = (
            f"{summary_core}\n\n"
            f"Documento multipágina organizado en **{len(page_sections)} páginas** con contenido extraído íntegro al final de la nota."
        )
    elif len(headings) >= 2:
        summary = f"{summary_core}\n\nEstructura detectada: **{total_sects} secciones** ({', '.join(headings[:4])}{'…' if len(headings) > 4 else ''})."
    else:
        summary = summary_core or f"Resumen estructurado de **{fallback_title}**."

    # Organized development (show crisp page index table for long multi-page PDFs + clean structured blocks)
    has_table = "|" in cleaned_raw
    if len(page_sections) >= 4:
        idx_rows = [
            "### Índice por páginas del documento\n",
            "| Página | Primer contenido destacado |",
            "| --- | --- |",
        ]
        for pg_lbl, snip in page_sections[:24]:
            safe_snip = snip.replace("|", "\\|").replace("\n", " ")
            idx_rows.append(f"| **{pg_lbl}** | {safe_snip} |")
        if len(page_sections) > 24:
            idx_rows.append(f"| _(+{len(page_sections) - 24} págs.)_ | _Disponible completo en el bloque desplegable inferior._ |")
        structured_body = "\n".join(idx_rows)
        if bullet_ideas:
            structured_body += "\n\n### Puntos iniciales detectados\n\n" + "\n".join(
                f"- {_clean_sentence_slice(b, 200)}" for b in bullet_ideas[:10]
            )
    elif headings or has_table:
        normalized_lines: list[str] = []
        for ln in lines:
            st = ln.strip()
            if re.match(r"^#{1,2}\s+", st):
                normalized_lines.append("### " + re.sub(r"^#{1,2}\s+", "", st))
            else:
                normalized_lines.append(ln)
        structured_body = _clean_sentence_slice("\n".join(normalized_lines), 6500)
        if len("\n".join(normalized_lines)) > 6500:
            structured_body += "\n\n_(Extracto estructurado inicial; despliega el anexo inferior para el texto completo)._"
    else:
        paras = [p.strip() for p in re.split(r"\n\s*\n", cleaned_raw) if p.strip()]
        blocks = ["### Contenido principal"]
        for p in paras[:12]:
            blocks.append(p)
        if len(paras) > 12:
            blocks.append("_(Contenido restante disponible en el documento completo)._")
        structured_body = _clean_sentence_slice("\n\n".join(blocks), 6000)

    # Balanced key ideas
    ideas: list[str] = []
    for b in bullet_ideas:
        if b not in ideas:
            ideas.append(_clean_sentence_slice(b, 180))
        if len(ideas) >= 6:
            break
    if len(ideas) < 4 and sentences:
        pick_indices = [round(i * (len(sentences) - 1) / max(1, min(4, len(sentences)) - 1)) for i in range(min(4, len(sentences)))]
        for idx in dict.fromkeys(pick_indices):
            cand = _clean_sentence_slice(sentences[idx], 180)
            if cand and cand not in ideas:
                ideas.append(cand)
    if not ideas:
        ideas = [fallback_title]

    return summary, structured_body, ideas[:8]


def _slug_filename(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "", title).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:80] or "Nota procesada").strip()


def _extract_json_block(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {}


def _salvage_truncated_json(text: str) -> dict[str, Any]:
    """Recovers valid key fields from a JSON response truncated mid-generation."""
    out: dict[str, Any] = {}
    for key in ("title", "description", "note_type", "category", "summary", "explanation"):
        # Parse JSON string value char-by-char even if closing quote was never emitted
        m = re.search(rf'"{key}"\s*:\s*"', text)
        if not m:
            continue
        pos = m.end()
        chars: list[str] = []
        escaped = False
        closed = False
        while pos < len(text):
            ch = text[pos]
            if escaped:
                esc_map = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/"}
                chars.append(esc_map.get(ch, ch))
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                closed = True
                break
            else:
                chars.append(ch)
            pos += 1
        val = "".join(chars).strip()
        if val:
            if not closed and key == "explanation" and "\n" in val:
                # Trim partial incomplete last line (e.g. cut Markdown table row)
                val_lines = val.splitlines()
                if val_lines and (val_lines[-1].count("|") == 1 or not val_lines[-1].endswith((".", "|", ")", ":"))):
                    val = "\n".join(val_lines[:-1]).strip()
            out[key] = val

    for list_key in ("tags", "keywords", "key_ideas", "key_data", "action_items", "suggested_related"):
        m_arr = re.search(rf'"{list_key}"\s*:\s*\[([^\]]*)(?:\]|$)', text, re.DOTALL)
        if m_arr:
            items = re.findall(r'"((?:[^"\\]|\\.)*)"', m_arr.group(1))
            clean_items = []
            for it in items:
                try:
                    clean_items.append(json.loads(f'"{it}"'))
                except Exception:
                    clean_items.append(it)
            if clean_items:
                out[list_key] = clean_items
    return out


def _parse_ai_ingest_response(raw_content: str) -> dict[str, Any]:
    """Parses hybrid (JSON metadata + ===DESARROLLO=== Markdown), pure JSON, or truncated JSON cleanly."""
    cleaned = raw_content.strip()
    if not cleaned:
        return {}

    if "===DESARROLLO===" in cleaned:
        meta_raw, dev_raw = cleaned.split("===DESARROLLO===", 1)
        data = _extract_json_block(meta_raw) or _salvage_truncated_json(meta_raw)
        dev_body = re.sub(r"^\s*```(?:markdown|md)?\s*\r?\n", "", dev_raw.strip(), flags=re.IGNORECASE)
        dev_body = re.sub(r"\r?\n```\s*$", "", dev_body).strip()
        if dev_body:
            data["explanation"] = dev_body
        return data

    # Standard single-JSON format (or truncated JSON recovery)
    parsed = _extract_json_block(cleaned)
    if parsed:
        return parsed

    salvaged = _salvage_truncated_json(cleaned)
    if salvaged and (salvaged.get("title") or salvaged.get("summary") or salvaged.get("explanation")):
        return salvaged

    # If the model ignored JSON and still wrote structured Markdown headings directly, preserve it
    if re.search(r"^#{1,3}\s+", cleaned, re.MULTILINE) and not cleaned.lstrip().startswith("Here's a thinking process:"):
        h1 = re.search(r"^#\s+(.+)$", cleaned, re.MULTILINE)
        body_clean = re.sub(r"^#\s+.+\r?\n+", "", cleaned, count=1).strip()
        return {
            **({"title": h1.group(1).strip()} if h1 else {}),
            "explanation": body_clean,
        }

    return {}


def _split_for_analysis(text: str, chunk_chars: int = 14000, max_chunks: int = 8) -> list[str]:
    """Splits long documents cleanly on paragraph/page boundaries, sampling evenly if massive."""
    if len(text) <= chunk_chars:
        return [text]

    raw_chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_chars)
        if end < len(text):
            split_at = text.rfind("\n## ", start + chunk_chars // 2, end)
            if split_at == -1:
                split_at = text.rfind("\n\n", start + chunk_chars // 2, end)
            if split_at == -1:
                split_at = text.rfind("\n", start + chunk_chars // 2, end)
            if split_at > start:
                end = split_at
        piece = text[start:end].strip()
        if piece:
            raw_chunks.append(piece)
        start = max(end, start + 1)

    if len(raw_chunks) <= max_chunks:
        return raw_chunks

    # Evenly sample across start, middle, and end so giant books are still covered proportionally
    indices = [round(i * (len(raw_chunks) - 1) / (max_chunks - 1)) for i in range(max_chunks)]
    return [raw_chunks[i] for i in dict.fromkeys(indices)]


def _validate_public_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("La URL debe empezar por http:// o https:// y tener un dominio válido.")

    host = parsed.hostname or ""
    if host.lower() in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        raise ValueError("No se permite importar direcciones locales o privadas.")

    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                raise ValueError("Acceso bloqueado a direcciones de red privadas o reservadas.")
    except socket.gaierror:
        pass

    return parsed.geturl()


_WALL_PHRASES = (
    "cookies must be enabled",
    "enable cookies",
    "enable javascript",
    "javascript is disabled",
    "checking your browser",
    "please verify you are a human",
    "access denied",
    "403 forbidden",
)


def _fetch_wikipedia_api(host: str, raw_path: str, client: httpx.Client) -> dict[str, str] | None:
    """Fetches clean plain-text Wikipedia articles via official MediaWiki API."""
    if "/wiki/" not in raw_path:
        return None
    title_slug = unquote(raw_path.split("/wiki/", 1)[1].split("#")[0]).replace("_", " ").strip()
    if not title_slug or ":" in title_slug.split("/")[0]:
        return None
    api_url = f"https://{host}/w/api.php"
    resp = client.get(
        api_url,
        params={
            "action": "query",
            "titles": title_slug,
            "prop": "extracts|info",
            "inprop": "url",
            "explaintext": 1,
            "redirects": 1,
            "format": "json",
        },
        headers={"User-Agent": "SecondBrainAI/1.0 (local research)"},
    )
    if resp.status_code != 200:
        return None
    pages = list((resp.json().get("query") or {}).get("pages", {}).values())
    if not pages or "missing" in pages[0]:
        return None
    pg = pages[0]
    extract = str(pg.get("extract") or "").strip()
    if len(extract) < 120:
        return None
    first_para = next((p.strip() for p in extract.split("\n\n") if len(p.strip()) > 40), "")
    return {
        "url": str(pg.get("fullurl") or f"https://{host}/wiki/{title_slug.replace(' ', '_')}"),
        "title": f"{pg.get('title', title_slug)} — Wikipedia",
        "description": first_para[:300],
        "text": extract[:60000],
        "source_kind": "wikipedia",
    }


def _fetch_pubmed_record(pmid: str, client: httpx.Client, canonical_url: str) -> dict[str, str] | None:
    """Resolves PubMed pages via official NCBI E-utilities XML instead of HTML cookie walls."""
    resp = client.get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
        params={"db": "pubmed", "id": pmid, "retmode": "xml"},
        headers={"User-Agent": "SecondBrainAI/1.0"},
    )
    if resp.status_code != 200 or "<PubmedArticle>" not in resp.text:
        return None
    root = ET.fromstring(resp.text)
    art = root.find(".//Article")
    if art is None:
        return None
    title = "".join(art.find("ArticleTitle").itertext()).strip() if art.find("ArticleTitle") is not None else f"PubMed {pmid}"
    journal = (art.findtext(".//Journal/Title") or "").strip()
    year = (art.findtext(".//JournalIssue/PubDate/Year") or art.findtext(".//JournalIssue/PubDate/MedlineDate") or "").strip()
    doi = ""
    for aid in root.findall(".//ArticleId"):
        if aid.attrib.get("IdType") == "doi" and aid.text:
            doi = aid.text.strip()
            break
    authors: list[str] = []
    for au in art.findall(".//AuthorList/Author")[:8]:
        last = (au.findtext("LastName") or "").strip()
        ini = (au.findtext("Initials") or "").strip()
        if last:
            authors.append(f"{last} {ini}".strip())

    abs_parts: list[str] = []
    for ab in art.findall(".//Abstract/AbstractText"):
        label = ab.attrib.get("Label") or ab.attrib.get("NlmCategory") or ""
        txt = "".join(ab.itertext()).strip()
        if txt:
            abs_parts.append(f"**{label}:** {txt}" if label else txt)
    if not abs_parts:
        return None

    header_lines = [
        f"Título: {title}",
        f"Autores: {', '.join(authors)}" if authors else "",
        f"Revista: {journal} ({year})" if journal or year else "",
        f"DOI: https://doi.org/{doi}" if doi else f"PMID: {pmid}",
    ]
    full_text = "\n".join(x for x in header_lines if x) + "\n\n## Abstract\n\n" + "\n\n".join(abs_parts)
    return {
        "url": canonical_url,
        "title": title,
        "description": abs_parts[0][:300],
        "text": full_text[:60000],
        "published_date": year,
        "source_kind": "pubmed",
    }


def _fetch_arxiv_api(arxiv_id: str, client: httpx.Client, canonical_url: str) -> dict[str, str] | None:
    """Resolves arXiv abstracts cleanly via arXiv Atom API."""
    clean_id = re.sub(r"\.pdf$", "", arxiv_id.strip())
    resp = client.get("https://export.arxiv.org/api/query", params={"id_list": clean_id})
    if resp.status_code != 200:
        return None
    root = ET.fromstring(resp.text)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        return None
    title = re.sub(r"\s+", " ", entry.findtext("a:title", "", ns)).strip()
    summary = re.sub(r"\s+", " ", entry.findtext("a:summary", "", ns)).strip()
    published = (entry.findtext("a:published", "", ns) or "")[:10]
    authors = [
        (au.findtext("a:name", "", ns) or "").strip()
        for au in entry.findall("a:author", ns)[:8]
    ]
    if not summary:
        return None
    full_text = "\n".join(
        [
            f"Título: {title}",
            f"Autores: {', '.join(a for a in authors if a)}",
            f"Publicado: {published}",
            f"arXiv ID: {clean_id}",
            "",
            "## Abstract",
            summary,
        ]
    )
    return {
        "url": canonical_url,
        "title": title or f"arXiv:{clean_id}",
        "description": summary[:300],
        "text": full_text[:60000],
        "published_date": published,
        "source_kind": "arxiv",
    }


_SHARED_WEB_CLIENT: httpx.Client | None = None
_WEB_CLIENT_LOCK = threading.Lock()


def _acquire_web_client() -> tuple[Any, bool]:
    """Returns a pooled persistent httpx.Client unless httpx.Client was monkeypatched in tests."""
    global _SHARED_WEB_CLIENT
    if not getattr(httpx.Client, "__module__", "").startswith("httpx"):
        return httpx.Client(timeout=18.0, verify=build_ssl_context(), follow_redirects=True), False
    with _WEB_CLIENT_LOCK:
        if _SHARED_WEB_CLIENT is None:
            _SHARED_WEB_CLIENT = httpx.Client(
                timeout=18.0,
                verify=build_ssl_context(),
                follow_redirects=True,
                limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
            )
        return _SHARED_WEB_CLIENT, True


def fetch_url_content(url: str, *, timeout: float | None = None) -> dict[str, str]:
    """Downloads and extracts clean verified article, PubMed, Wikipedia, arXiv, or PDF text from a public URL."""
    safe_url = _validate_public_url(url)
    parsed_u = urlparse(safe_url)
    host_l = (parsed_u.hostname or "").lower()

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }
    client, is_shared = _acquire_web_client()
    req_timeout = timeout or 18.0
    try:
        try:
            if host_l.endswith(".wikipedia.org") and "/wiki/" in parsed_u.path:
                wiki = _fetch_wikipedia_api(host_l, parsed_u.path, client)
                if wiki:
                    return wiki

            pm_match = re.match(r"^/(\d{5,12})/?$", parsed_u.path)
            if host_l == "pubmed.ncbi.nlm.nih.gov" and pm_match:
                pm = _fetch_pubmed_record(pm_match.group(1), client, safe_url)
                if pm:
                    return pm

            ax_match = re.match(r"^/(?:abs|pdf)/([A-Za-z0-9.\-/]+?)(?:\.pdf)?$", parsed_u.path)
            if host_l == "arxiv.org" and ax_match and "/abs/" in parsed_u.path:
                ax = _fetch_arxiv_api(ax_match.group(1), client, safe_url)
                if ax:
                    return ax

            resp = client.get(safe_url, headers=headers, timeout=req_timeout)
        finally:
            if not is_shared and hasattr(client, "close"):
                client.close()
    except httpx.TimeoutException as exc:
        raise ValueError(f"Tiempo de espera agotado al leer la web: {safe_url}") from exc
    except httpx.RequestError as exc:
        raise ValueError(f"No se pudo descargar la web ({safe_url}): {exc}") from exc

    if resp.status_code >= 400:
        raise ValueError(f"La web devolvió un error HTTP {resp.status_code}.")

    content_type = (resp.headers.get("content-type") or "").lower()
    if "application/pdf" in content_type or safe_url.lower().endswith(".pdf"):
        try:
            pdf_media = MediaProcessor()._process_pdf("documento.pdf", resp.content)
            pdf_txt = (pdf_media.text or "").strip()
            if pdf_txt:
                return {
                    "url": str(resp.url),
                    "title": Path(parsed_u.path).name or host_l,
                    "description": pdf_txt[:280].replace("\n", " "),
                    "text": pdf_txt[:60000],
                    "source_kind": "pdf",
                }
        except Exception as exc:
            raise ValueError(f"No se pudo extraer texto del PDF remoto: {exc}") from exc

    raw_text = resp.text
    if "text/html" in content_type or "<html" in raw_text[:800].lower():
        soup = BeautifulSoup(raw_text, "lxml")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe", "header", "form"]):
            tag.decompose()
        for cookie_el in soup.select("[id*='cookie'], [class*='cookie'], [class*='consent'], [role='navigation']"):
            cookie_el.decompose()

        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        meta_desc = ""
        meta_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)}) or soup.find(
            "meta", attrs={"property": "og:description"}
        )
        if meta_tag and meta_tag.get("content"):
            meta_desc = str(meta_tag["content"]).strip()

        pub_date = ""
        date_tag = (
            soup.find("meta", attrs={"property": "article:published_time"})
            or soup.find("meta", attrs={"name": re.compile(r"^(date|pubdate|DC\.date)", re.I)})
            or soup.find("time")
        )
        if date_tag:
            pub_date = str(date_tag.get("content") or date_tag.get("datetime") or date_tag.get_text(strip=True))[:32]

        main_node = soup.find("article") or soup.find("main") or soup.select_one("#mw-content-text") or soup.body or soup
        lines = [ln.strip() for ln in main_node.get_text("\n").splitlines() if ln.strip()]
        clean_text = "\n".join(lines)
        low_sample = clean_text[:700].lower()
        if len(clean_text) < 500 and any(phrase in low_sample for phrase in _WALL_PHRASES):
            raise ValueError("La página bloqueó el acceso automático (muro de cookies o JavaScript requerido).")
        if meta_desc and meta_desc not in clean_text[:600]:
            clean_text = f"{meta_desc}\n\n{clean_text}"
        out = {
            "url": str(resp.url),
            "title": title or host_l,
            "description": meta_desc,
            "text": clean_text[:60000],
            "source_kind": "html",
        }
        if pub_date:
            out["published_date"] = pub_date
        return out

    return {
        "url": str(resp.url),
        "title": Path(parsed_u.path).name or host_l,
        "description": "",
        "text": raw_text[:60000],
        "source_kind": "text",
    }


class IngestionEngine:
    """Transforms text, voice, PDFs, images, audio, video, Office docs, and Web URLs into Obsidian notes."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        search_engine: SearchEngine,
        openrouter: OpenRouterClient,
        model_manager: ModelManager | None = None,
        media_processor: MediaProcessor | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.search_engine = search_engine
        self.openrouter = openrouter
        self.model_manager = model_manager or ModelManager(config, openrouter)
        self.media_processor = media_processor or MediaProcessor()

    def ingest_uploaded_file(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        user_notes: str = "",
        title_hint: str = "",
        save_raw_capture: bool = False,
        save_as_draft: bool = False,
        use_ai: bool = True,
        target_folder: str = "",
        model: str | None = None,
        task_type: str = "ingest",
        system_prompt_override: str = "",
        extra_frontmatter: dict[str, Any] | None = None,
        evidence_appendix: str = "",
        chunk_chars: int = 14000,
    ) -> dict[str, Any]:
        """Extracts full text/frames/audio from any uploaded file and runs deep AI analysis."""
        extracted = self.media_processor.process_file(filename, raw_bytes)
        asset_path = ""
        if extracted.kind in _BINARY_ASSET_KINDS and self.vault.is_configured():
            asset_path = self.vault.save_asset(filename, raw_bytes)

        return self.ingest_content(
            title_hint=title_hint,
            raw_text=user_notes,
            extracted_media=extracted,
            source_filename=filename,
            asset_path=asset_path,
            save_raw_capture=save_raw_capture,
            save_as_draft=save_as_draft,
            use_ai=use_ai,
            target_folder=target_folder,
            model=model,
            task_type=task_type,
            system_prompt_override=system_prompt_override,
            extra_frontmatter=extra_frontmatter,
            evidence_appendix=evidence_appendix,
            chunk_chars=chunk_chars,
        )

    def ingest_content(
        self,
        *,
        title_hint: str = "",
        raw_text: str = "",
        url: str = "",
        extracted_media: ExtractedMedia | None = None,
        source_filename: str = "",
        asset_path: str = "",
        existing_source_path: str = "",
        save_raw_capture: bool = False,
        save_as_draft: bool = False,
        use_ai: bool = True,
        target_folder: str = "",
        model: str | None = None,
        task_type: str = "ingest",
        system_prompt_override: str = "",
        extra_frontmatter: dict[str, Any] | None = None,
        evidence_appendix: str = "",
        chunk_chars: int = 14000,
    ) -> dict[str, Any]:
        """Processes text, extracted media, or a Web URL into a structured Markdown draft."""
        source_url = url.strip()
        user_text = raw_text.strip()
        warnings: list[str] = list(extracted_media.warnings) if extracted_media else []

        if not source_url and not extracted_media and user_text:
            url_only = _URL_ONLY_RE.match(user_text)
            if url_only:
                source_url = url_only.group(1)
                user_text = ""

        web_meta: dict[str, str] = {}
        if source_url:
            web_meta = fetch_url_content(source_url)
            extracted_web = web_meta["text"].strip()
            user_text = (
                f"Notas del usuario:\n{user_text}\n\nContenido extraído de {web_meta['url']}:\n{extracted_web}"
                if user_text
                else extracted_web
            )
            if not title_hint:
                title_hint = web_meta.get("title", "")

        # 1. Run Vision analysis if media contains images or video keyframes or scanned PDF pages
        vision_text = ""
        vision_model_used = ""
        if extracted_media and extracted_media.image_data_urls and use_ai and self.config.has_api_key():
            vision_text, vision_model_used, vis_warn = self._analyze_visual_media(
                extracted_media=extracted_media,
                user_context=user_text,
                requested_model=model,
            )
            if vis_warn:
                warnings.append(vis_warn)

        # Combine user notes + extracted document/transcript text + vision analysis
        combined_parts: list[str] = []
        if user_text:
            combined_parts.append(user_text)
        if extracted_media and extracted_media.text.strip():
            label = {
                "pdf": "Texto completo extraído del PDF",
                "audio": "Transcripción completa del audio",
                "video": "Transcripción del audio del vídeo",
                "office": "Contenido del documento",
            }.get(extracted_media.kind, f"Contenido de {extracted_media.filename}")
            combined_parts.append(f"### {label}\n\n{extracted_media.text.strip()}")
        if vision_text.strip():
            combined_parts.append(f"### Análisis visual y OCR ({vision_model_used})\n\n{vision_text.strip()}")
        elif extracted_media and extracted_media.metadata:
            # Ensure image/video metadata is preserved even offline
            if not combined_parts:
                combined_parts.append(
                    f"Archivo multimedia `{extracted_media.filename}` ({extracted_media.kind}). "
                    f"Metadatos: {json.dumps(extracted_media.metadata, ensure_ascii=False)}"
                )

        full_text = "\n\n".join(combined_parts).strip()
        if not full_text:
            raise ValueError("No se pudo extraer contenido legible del archivo, web o texto proporcionado.")

        today = datetime.now().strftime("%Y-%m-%d")
        base_title = title_hint.strip() or (Path(source_filename).stem if source_filename else "")
        if not base_title:
            first_line = next((ln.lstrip("# ").strip() for ln in full_text.splitlines() if ln.strip()), "Captura")
            base_title = first_line[:65]

        # 2. Preserve raw capture ONLY if explicitly requested (avoid residual duplicate files)
        source_path = existing_source_path
        if save_raw_capture and not source_path:
            raw_slug = _slug_filename(base_title)
            capture_rel = f"Adjuntos/Capturas/{today} - {raw_slug}.md"
            cap_fm: dict[str, Any] = {
                "type": "capture",
                "created": today,
                "status": "raw",
                "media_kind": extracted_media.kind if extracted_media else ("web" if source_url else "text"),
                "source_file": source_filename or ("web" if source_url else "manual"),
            }
            if source_url:
                cap_fm["source_url"] = source_url
            if asset_path:
                cap_fm["asset"] = asset_path
            asset_embed = f"\n![[{Path(asset_path).name}]]\n\n" if asset_path else "\n"
            capture_content = self.vault.render_markdown(cap_fm, f"# {base_title}\n{asset_embed}{full_text}\n")
            if not self.vault.resolve_safe_path(capture_rel, allow_missing=True).exists():
                source_path, _ = self.vault.write_note(capture_rel, capture_content, overwrite=False)
                self.indexer.index_single_file(source_path)
            else:
                source_path = capture_rel

        source_stem = Path(source_path).stem if source_path else ""

        # 3. Local related-notes discovery
        clean_search_sample = _strip_wrapper_headings(full_text)
        related_hits = self.search_engine.search(query=clean_search_sample[:800], limit=5)
        local_related = [f"[[{h['stem']}]]" for h in related_hits if h["path"] != source_path][:5]

        # 4. Deep AI analysis (single pass or full-document map-reduce for long PDFs/transcripts)
        ai_data: dict[str, Any] = {}
        ai_used = False
        synth_model_used = ""
        analysis_chunks = _split_for_analysis(full_text, chunk_chars=max(4000, chunk_chars), max_chunks=8)

        if use_ai and self.config.has_api_key():
            chunk_primary, chunk_fallback = self.model_manager.select_models_for_task("fast", model)
            synth_primary, synth_fallback = self.model_manager.select_models_for_task(task_type or "ingest", model)
            try:
                material_for_synthesis = full_text
                if len(analysis_chunks) > 1:
                    total_ch = len(analysis_chunks)

                    def _distill_one(item: tuple[int, str]) -> tuple[int, str]:
                        c_idx, c_text = item
                        res_chunk = self.openrouter.chat_completion(
                            [
                                {"role": "system", "content": CHUNK_DISTILL_PROMPT},
                                {
                                    "role": "user",
                                    "content": f"Documento: {base_title} (Parte {c_idx}/{total_ch})\n\n{c_text}",
                                },
                            ],
                            model=chunk_primary,
                            fallback_model=chunk_fallback,
                            max_tokens=3200,
                            use_cache=True,
                            cache_operation=f"ingest_chunk_v2_{c_idx}",
                            related_paths=[source_path] if source_path else [],
                            temperature=0.2,
                            task_type="fast",
                        )
                        return c_idx, f"### Parte {c_idx}/{total_ch}\n{res_chunk.content.strip()}"

                    with ThreadPoolExecutor(max_workers=min(3, total_ch)) as pool:
                        results_map = dict(pool.map(_distill_one, enumerate(analysis_chunks, start=1)))
                    distilled_parts = [results_map[i] for i in sorted(results_map.keys())]
                    material_for_synthesis = "\n\n".join(distilled_parts)

                prompt_sys = system_prompt_override.strip() or INGESTION_SYSTEM_PROMPT
                res = self.openrouter.chat_completion(
                    [
                        {"role": "system", "content": prompt_sys},
                        {
                            "role": "user",
                            "content": (
                                f"Título orientativo: {base_title}\n"
                                f"Tipo de origen: {extracted_media.kind if extracted_media else ('web' if source_url else 'texto/voz')}\n"
                                f"Metadatos: {json.dumps(extracted_media.metadata if extracted_media else {}, ensure_ascii=False)}\n"
                                f"Notas existentes potencialmente relacionadas: {', '.join(local_related) or 'Ninguna'}\n\n"
                                f"Contenido completo a analizar y estructurar:\n{material_for_synthesis[:38000]}"
                            ),
                        },
                    ],
                    model=synth_primary,
                    fallback_model=synth_fallback,
                    max_tokens=max(self.config.ai_max_tokens, 7500),
                    use_cache=True,
                    cache_operation="ingestion_deep_v2",
                    related_paths=[source_path] if source_path else [],
                    temperature=0.2,
                    task_type=task_type or "ingest",
                )
                synth_model_used = res.model_used
                ai_data = _parse_ai_ingest_response(res.content)
                ai_used = bool(ai_data)
                if not ai_data:
                    warnings.append("La IA no devolvió estructura interpretable; se aplicó estructuración local.")
            except OpenRouterError as exc:
                warnings.append(str(exc))

        media_kind = extracted_media.kind if extracted_media else ("web" if source_url else "concept")
        media_specs = _format_media_specs(extracted_media, len(analysis_chunks))

        structured = self._normalize_structured_data(
            ai_data=ai_data,
            raw_text=full_text,
            fallback_title=base_title,
            fallback_description=web_meta.get("description", ""),
            local_related=local_related,
            media_kind=media_kind,
        )

        # 5. Render Obsidian Markdown draft
        recommended_cat = structured["recommended_category"]
        tags = structured["tags"]
        keywords = structured["keywords"]
        related_links = structured["related_links"]
        entities = structured["entities"]

        frontmatter: dict[str, Any] = {
            "type": structured["note_type"],
            "created": today,
            "status": "draft" if save_as_draft else "processed",
            "description": structured["description"],
            "tags": tags,
            "keywords": keywords,
            "aliases": keywords[:4],
            "related": related_links,
        }
        if source_stem:
            frontmatter["source"] = f"[[{source_stem}]]"
        if source_url:
            frontmatter["source_url"] = source_url
        if asset_path:
            frontmatter["asset"] = asset_path
        if extracted_media and extracted_media.metadata:
            frontmatter["media_meta"] = extracted_media.metadata
        if extra_frontmatter:
            for fk, fv in extra_frontmatter.items():
                if fv:
                    frontmatter[fk] = fv

        ideas_md = "\n".join(f"- {idea}" for idea in structured["key_ideas"]) or "- Sin ideas extraídas."
        key_data_list = structured.get("key_data") or []
        action_items_list = structured.get("action_items") or []
        key_data_section = (
            "\n\n### Datos, métricas y definiciones\n\n" + "\n".join(f"- {d}" for d in key_data_list)
            if key_data_list
            else ""
        )
        action_items_section = (
            "\n\n### Aplicaciones y siguientes pasos\n\n" + "\n".join(f"- [ ] {a}" for a in action_items_list)
            if action_items_list
            else ""
        )

        rel_md = "\n".join(f"- {link}" for link in related_links) or "- Sin relaciones detectadas aún."
        inline_hashtags_md = " ".join(f"#{t}" for t in tags)
        keywords_md = ", ".join(f"`{kw}`" for kw in keywords)

        entity_lines = []
        for label, key in [("Conceptos", "concepts"), ("Personas", "people"), ("Herramientas", "tools"), ("Métodos", "methods")]:
            vals = entities.get(key) or []
            if vals:
                entity_lines.append(f"- **{label}:** {', '.join(vals)}")
        entities_md = "\n".join(entity_lines) if entity_lines else "- Sin entidades destacadas."

        source_lines: list[str] = []
        if source_stem:
            source_lines.append(f"- Captura original: [[{source_stem}]]")
        if source_url:
            source_lines.append(f"- URL: [{source_url}]({source_url})")
        if asset_path:
            source_lines.append(f"- Adjunto: ![[{Path(asset_path).name}]] (`{asset_path}`)")
        if not source_lines:
            source_lines.append("- Entrada directa en Segundo Cerebro")

        # Document metadata summary table
        kind_display = _KIND_LABELS.get(media_kind, "Nota de conocimiento")
        origin_cell = (
            f"[{Path(source_filename).name if source_filename else source_url}]({source_url})"
            if source_url
            else (f"`{source_filename}`" if source_filename else "Captura directa")
        )
        model_display = synth_model_used or vision_model_used
        meta_table_rows = [
            "| Propiedad | Detalle |",
            "| --- | --- |",
            f"| **Tipo** | {kind_display} |",
            f"| **Fecha** | {today} |",
            f"| **Origen** | {origin_cell} |",
        ]
        if media_specs:
            meta_table_rows.append(f"| **Detalles** | {media_specs} |")
        if model_display:
            meta_table_rows.append(f"| **Procesado con** | `{model_display}` |")
        meta_table_md = "\n".join(meta_table_rows)

        # Keep full extracted text in a folded Obsidian callout after divider so FTS5 indexes every word while reading stays spotless
        def _as_folded_callout(callout_title: str, raw_body: str) -> str:
            q_lines = ["> " + ln if ln.strip() else ">" for ln in raw_body.strip().splitlines()]
            return f"> [!note]- {callout_title}\n" + "\n".join(q_lines)

        full_excerpt_block = ""
        if extracted_media and extracted_media.kind in {"pdf", "audio", "video", "office"} and len(full_text) > 500 and not save_raw_capture:
            clean_appendix = _strip_wrapper_headings(full_text)[:60000]
            folded_raw = _as_folded_callout("Contenido íntegro extraído (texto de referencia)", clean_appendix)
            full_excerpt_block = f"\n\n---\n\n{folded_raw}\n"
        if evidence_appendix.strip():
            prefix = "\n\n---\n\n" if not full_excerpt_block else "\n\n"
            ev_lines = evidence_appendix.strip().splitlines()
            ev_title = "Fuentes verificadas y evidencia extraída"
            ev_body = evidence_appendix.strip()
            if ev_lines and ev_lines[0].strip().startswith("## "):
                ev_title = ev_lines[0].strip().lstrip("#").strip()
                ev_body = "\n".join(ev_lines[1:]).strip()
            full_excerpt_block += f"{prefix}{_as_folded_callout(ev_title, ev_body)}\n"

        description_callout_lines = "\n".join(f"> {ln}" for ln in (structured["description"] or structured["title"]).splitlines() if ln.strip())
        body = (
            f"# {structured['title']}\n\n"
            f"> [!abstract] Síntesis rápida\n"
            f"{description_callout_lines}\n\n"
            f"{meta_table_md}\n\n"
            f"## Resumen ejecutivo\n\n{structured['summary']}\n\n"
            f"## Desarrollo y análisis estructurado\n\n{structured['explanation']}\n\n"
            f"## Ideas clave\n\n{ideas_md}{key_data_section}{action_items_section}\n\n"
            f"## Etiquetas y entidades para búsqueda\n\n"
            f"{inline_hashtags_md}\n\n"
            f"- **Palabras clave:** {keywords_md}\n"
            f"{entities_md}\n\n"
            f"## Relaciones\n\n{rel_md}\n\n"
            f"## Fuente\n\n" + "\n".join(source_lines) + full_excerpt_block + "\n"
        )
        draft_markdown = self.vault.render_markdown(frontmatter, body)

        draft_slug = _slug_filename(structured["title"])
        dest_folder = "Borradores" if save_as_draft else (target_folder.strip() or recommended_cat)
        target_rel = self._unique_note_path(dest_folder, draft_slug)
        written_path, _ = self.vault.write_note(target_rel, draft_markdown, overwrite=False)
        self.indexer.index_single_file(written_path)

        return {
            "ok": True,
            "draft_path": written_path,
            "note_path": written_path,
            "saved_direct": not save_as_draft,
            "source_path": source_path,
            "source_url": source_url,
            "asset_path": asset_path,
            "media_kind": media_kind,
            "media_label": kind_display,
            "media_specs": media_specs,
            "media_metadata": extracted_media.metadata if extracted_media else {},
            "chunks_analyzed": len(analysis_chunks),
            "recommended_folder": recommended_cat,
            "ai_used": ai_used,
            "model_used": model_display,
            "ai_warning": " | ".join(w for w in warnings if w),
            "structured": structured,
            "markdown": draft_markdown,
        }

    def _analyze_visual_media(
        self,
        *,
        extracted_media: ExtractedMedia,
        user_context: str = "",
        requested_model: str | None = None,
    ) -> tuple[str, str, str]:
        """Processes images, video keyframes, or ALL scanned PDF pages in parallel batches."""
        primary_vis, fallback_vis = self.model_manager.select_vision_models(requested_model)
        all_urls = extracted_media.image_data_urls
        all_labels = extracted_media.image_labels
        batch_size = 5
        batches: list[tuple[int, list[str], list[str]]] = []
        for b_idx, start in enumerate(range(0, len(all_urls), batch_size), start=1):
            batches.append((b_idx, all_urls[start : start + batch_size], all_labels[start : start + batch_size]))

        def _run_batch(batch: tuple[int, list[str], list[str]]) -> tuple[int, str, str]:
            b_idx, urls, labels = batch
            content_parts: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": (
                        f"{VISION_ANALYSIS_PROMPT}\n\n"
                        f"Archivo: {extracted_media.filename} ({extracted_media.kind}) | Lote {b_idx}/{len(batches)}\n"
                        f"Páginas/fotogramas en este lote: {', '.join(labels)}\n"
                        + (f"Contexto del usuario: {user_context[:600]}\n" if user_context else "")
                    ),
                }
            ]
            for u in urls:
                content_parts.append({"type": "image_url", "image_url": {"url": u}})
            res = self.openrouter.chat_completion(
                [{"role": "user", "content": content_parts}],
                model=primary_vis,
                fallback_model=fallback_vis,
                max_tokens=3000,
                use_cache=True,
                cache_operation=f"vision_{extracted_media.kind}_b{b_idx}",
                temperature=0.2,
                task_type="vision",
            )
            return b_idx, res.content.strip(), res.model_used

        try:
            outputs: list[tuple[int, str, str]] = []
            with ThreadPoolExecutor(max_workers=min(2, len(batches))) as pool:
                outputs = list(pool.map(_run_batch, batches))
            outputs.sort(key=lambda x: x[0])
            combined = "\n\n".join(
                f"### Lote visual {b_idx}\n{txt}" if len(outputs) > 1 else txt
                for b_idx, txt, _ in outputs
                if txt
            )
            model_used = outputs[0][2] if outputs else primary_vis
            return combined, model_used, ""
        except OpenRouterError as exc:
            return "", "", f"Análisis visual no disponible: {exc}"

    def _unique_note_path(self, folder: str, stem_name: str) -> str:
        clean_folder = folder.replace("\\", "/").strip().strip("/") or "Notas/Conceptos"
        candidate = f"{clean_folder}/{stem_name}.md"
        norm = candidate
        counter = 1
        while self.vault.resolve_safe_path(norm, allow_missing=True).exists():
            norm = f"{clean_folder}/{stem_name} ({counter}).md"
            counter += 1
        return norm

    def _normalize_structured_data(
        self,
        *,
        ai_data: dict[str, Any],
        raw_text: str,
        fallback_title: str,
        fallback_description: str,
        local_related: list[str],
        media_kind: str = "concept",
    ) -> dict[str, Any]:
        fallback_summary, fallback_explanation, fallback_ideas = _build_local_structured_fallback(raw_text, fallback_title)
        clean_for_terms = _strip_wrapper_headings(raw_text)
        terms = _rank_document_terms(clean_for_terms, str(ai_data.get("title") or fallback_title))[:16]

        title = str(ai_data.get("title") or fallback_title).strip()
        raw_desc = str(ai_data.get("description") or fallback_description or "").strip()
        if not raw_desc:
            first_clean = next((ln for ln in fallback_summary.splitlines() if ln.strip()), fallback_title)
            raw_desc = _clean_sentence_slice(first_clean, 210) or fallback_title
        description = raw_desc
        default_type = "source" if media_kind in {"pdf", "video", "audio", "web"} else "concept"
        note_type = str(ai_data.get("note_type") or default_type).strip().lower()
        default_folder = (
            "Notas/Web"
            if media_kind == "web"
            else ("Notas/Documentos" if media_kind in {"pdf", "video", "audio", "office"} else "Notas/Conceptos")
        )
        recommended_cat = str(ai_data.get("category") or default_folder).strip()
        # Normalize legacy numbered folders to intuitive Spanish structure
        legacy_map = {
            "00_INBOX": "Ideas",
            "01_PROJECTS": "Proyectos",
            "02_AREAS": "Notas",
            "03_KNOWLEDGE/Concepts": "Notas/Conceptos",
            "03_KNOWLEDGE/Sources": "Notas/Documentos",
            "03_KNOWLEDGE/People": "Notas/Personas",
            "03_KNOWLEDGE/Tools": "Notas/Herramientas",
            "03_KNOWLEDGE/Methods": "Notas/Métodos",
        }
        recommended_cat = legacy_map.get(recommended_cat, recommended_cat)

        raw_ai_tags = [str(t) for t in (ai_data.get("tags") or [])] if isinstance(ai_data.get("tags"), list) else []

        raw_keywords = ai_data.get("keywords") if isinstance(ai_data.get("keywords"), list) else terms
        keywords: list[str] = []
        for k in list(raw_keywords) + terms:
            kw = str(k).strip()
            if kw and _strip_accents(kw.lower()) not in _TAG_STOPWORDS and kw.lower() not in {x.lower() for x in keywords}:
                keywords.append(kw)

        summary = str(ai_data.get("summary") or fallback_summary).strip()
        explanation = str(ai_data.get("explanation") or fallback_explanation).strip()
        key_ideas = ai_data.get("key_ideas") if isinstance(ai_data.get("key_ideas"), list) else []
        key_ideas = [str(i).strip() for i in key_ideas if str(i).strip()]
        if not key_ideas:
            key_ideas = fallback_ideas

        raw_data_pts = ai_data.get("key_data") if isinstance(ai_data.get("key_data"), list) else []
        key_data = [str(x).strip() for x in raw_data_pts if str(x).strip()][:10]

        raw_actions = ai_data.get("action_items") if isinstance(ai_data.get("action_items"), list) else []
        action_items = [str(x).strip() for x in raw_actions if str(x).strip()][:8]

        raw_entities = ai_data.get("entities") if isinstance(ai_data.get("entities"), dict) else {}
        entities = {
            "concepts": [str(x) for x in (raw_entities.get("concepts") or terms[:6])],
            "people": [str(x) for x in (raw_entities.get("people") or [])],
            "tools": [str(x) for x in (raw_entities.get("tools") or [])],
            "methods": [str(x) for x in (raw_entities.get("methods") or [])],
        }

        # Mine domain hashtags from document structure before keywords fill remaining slots
        tags = _extract_content_hashtags(
            clean_text=clean_for_terms,
            title=title,
            summary=summary,
            explanation=explanation,
            key_ideas=key_ideas,
            keywords=keywords,
            entities=raw_entities if isinstance(ai_data.get("entities"), dict) and any(raw_entities.values()) else {},
            ai_tags=raw_ai_tags,
            media_kind=media_kind,
            max_tags=22,
        )

        related_links = list(local_related)
        for item in ai_data.get("suggested_related") or []:
            text_item = str(item).strip()
            if not text_item:
                continue
            wl = text_item if text_item.startswith("[[") else f"[[{text_item}]]"
            if wl not in related_links:
                related_links.append(wl)

        return {
            "title": title,
            "description": description,
            "note_type": note_type,
            "recommended_category": recommended_cat,
            "tags": tags[:22],
            "keywords": keywords[:14],
            "summary": summary,
            "explanation": explanation,
            "key_ideas": key_ideas[:10],
            "key_data": key_data,
            "action_items": action_items,
            "entities": entities,
            "related_links": related_links[:8],
        }
