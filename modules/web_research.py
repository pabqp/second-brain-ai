"""Verified Multi-Source Web & Empirical Research Engine.

Combines live web search (`ddgs`), peer-reviewed scholarly databases (OpenAlex,
Europe PMC), and clean encyclopedic extracts (Wikipedia API), deduplicates and
scores sources by domain credibility + query relevance, verifies readable full
content (skipping cookie/JS walls), and produces citation-grounded Obsidian notes.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urlparse

import httpx

from ai.prompts import WEB_RESEARCH_SYSTEM_PROMPT
from modules.ingestion import IngestionEngine, _acquire_web_client, fetch_url_content

logger = logging.getLogger("second_brain.web_research")

_ACADEMIC_DOMAINS = (
    "pubmed.ncbi.nlm.nih.gov",
    "pmc.ncbi.nlm.nih.gov",
    "doi.org",
    "arxiv.org",
    "nature.com",
    "science.org",
    "thelancet.com",
    "nejm.org",
    "jamanetwork.com",
    "bmj.com",
    "frontiersin.org",
    "academic.oup.com",
    "sciencedirect.com",
    "springer.com",
    "link.springer.com",
    "wiley.com",
    "onlinelibrary.wiley.com",
    "mdpi.com",
    "journals.plos.org",
    "ieeexplore.ieee.org",
    "dl.acm.org",
    "scielo.org",
    "redalyc.org",
    "cochranelibrary.com",
)

_ENCYCLOPEDIA_DOMAINS = (
    "es.wikipedia.org",
    "en.wikipedia.org",
    "britannica.com",
    "rae.es",
    "cervantesvirtual.com",
)

_DOC_DOMAINS = (
    "docs.python.org",
    "fastapi.tiangolo.com",
    "flask.palletsprojects.com",
    "developer.mozilla.org",
    "w3.org",
    "rfc-editor.org",
    "nih.gov",
    "who.int",
    "europa.eu",
)

_LOW_SIGNAL_DOMAINS = (
    "pinterest.",
    "researchgate.net",
    "academia.edu",
    "quora.com",
    "scribd.com",
    "studocu.com",
    "coursehero.com",
    "slideshare.net",
    "instagram.com",
    "facebook.com",
    "tiktok.com",
)

_STOPWORDS_ES = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en",
    "y", "o", "a", "por", "para", "con", "sin", "sobre", "entre", "que", "cual",
    "como", "donde", "cuando", "tema", "evidencia", "cientifica", "cientifico",
    "datos", "reales", "empirico", "empirica", "metaanalisis", "estudio", "estudios",
    "vs", "versus", "sobre", "acerca", "segun",
}

_ES_TO_EN_TERMS = {
    "creatina": "creatine",
    "rendimiento": "performance",
    "cognitivo": "cognitive",
    "cognitiva": "cognitive",
    "cognicion": "cognition",
    "memoria": "memory",
    "metaanalisis": "meta-analysis",
    "meta-analisis": "meta-analysis",
    "revision": "review",
    "sistematica": "systematic",
    "suplementacion": "supplementation",
    "suplemento": "supplement",
    "cerebro": "brain",
    "sueno": "sleep",
    "fatiga": "fatigue",
    "salud": "health",
    "nutricion": "nutrition",
    "ensayo": "trial",
    "clinico": "clinical",
    "efectos": "effects",
    "efecto": "effect",
    "beneficios": "benefits",
    "riesgos": "risks",
    "dosis": "dosage",
    "seguridad": "safety",
    "cafeina": "caffeine",
    "ansiedad": "anxiety",
    "depresion": "depression",
    "ejercicio": "exercise",
    "musculo": "muscle",
    "fuerza": "strength",
    "comparativa": "comparison",
    "velocidad": "speed",
    "latencia": "latency",
    "concurrencia": "concurrency",
    "inteligencia": "intelligence",
    "artificial": "artificial",
    "aprendizaje": "learning",
    "algoritmo": "algorithm",
    "base": "database",
    "datos": "data",
    "programacion": "programming",
    "evidencia": "evidence",
    "cientifica": "scientific",
    "tratamiento": "treatment",
    "prevencion": "prevention",
}

_BIOMED_HINTS = {
    "creatine", "creatina", "memoria", "memory", "cognitivo", "cognitive", "salud", "health",
    "medicina", "clinical", "clinico", "metaanalisis", "meta-analysis", "dosis", "dosage",
    "suplemento", "vitamina", "proteina", "enfermedad", "farmaco", "terapia", "psicologia",
    "sueno", "sleep", "cerebro", "brain", "ensayo", "trial", "estudio", "pubmed", "pmc",
}

_EMPIRICAL_HINTS = _BIOMED_HINTS | {
    "benchmark", "benchmarks", "rendimiento", "performance", "paper", "arxiv", "ciencia",
    "empirico", "estadistica", "comparativa", "comparison", "estudio", "review", "analisis",
}


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _extract_keywords(query: str) -> list[str]:
    norm = _strip_accents(query.lower())
    tokens = re.findall(r"[a-z0-9][a-z0-9\-\.]{1,}", norm)
    return [t for t in tokens if t not in _STOPWORDS_ES]


def _build_english_scholar_query(query: str) -> str:
    norm = _strip_accents(query.lower())
    tokens = re.findall(r"[a-z0-9][a-z0-9\-\.]{1,}", norm)
    mapped: list[str] = []
    for tok in tokens:
        if tok in _STOPWORDS_ES and tok not in _ES_TO_EN_TERMS:
            continue
        mapped.append(_ES_TO_EN_TERMS.get(tok, tok))
    dedup = list(dict.fromkeys(mapped))
    return " ".join(dedup[:8])


def _reconstruct_openalex_abstract(inv_index: dict[str, list[int]] | None) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    pos_map: list[tuple[int, str]] = []
    for word, positions in inv_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int):
                pos_map.append((pos, word))
    if not pos_map:
        return ""
    pos_map.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pos_map)


def _classify_domain(domain: str, source_tag: str = "") -> tuple[str, int, str]:
    """Returns (source_tier, authority_weight, default_badge)."""
    d = domain.lower().removeprefix("www.")
    if any(bad in d for bad in _LOW_SIGNAL_DOMAINS):
        return "baja", -25, "Portal restringido"
    if source_tag in {"europe_pmc", "openalex"} or any(d == ad or d.endswith("." + ad) for ad in _ACADEMIC_DOMAINS):
        return "cientifico", 28, "Estudio / Peer-reviewed"
    if any(d == ed or d.endswith("." + ed) for ed in _ENCYCLOPEDIA_DOMAINS):
        return "enciclopedia", 18, "Wikipedia / Referencia"
    if any(d == dd or d.endswith("." + dd) for dd in _DOC_DOMAINS) or d.endswith((".edu", ".gov", ".gob.es", ".org")):
        return "documentacion", 16, "Fuente institucional / Docs"
    return "web", 4, "Web"


def _canonical_url_key(url: str) -> str:
    p = urlparse(url.strip())
    host = (p.hostname or "").lower().removeprefix("www.")
    path = p.path.rstrip("/")
    return f"{host}{path}"


class WebResearchModule:
    """Multi-source verified web & empirical research engine wired to Obsidian."""

    def __init__(self, ingestion: IngestionEngine) -> None:
        self.ingestion = ingestion
        self._search_cache: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}
        self._search_lock = threading.Lock()

    def search_web(
        self,
        query: str,
        max_results: int = 6,
        *,
        include_empirical: bool = True,
    ) -> list[dict[str, Any]]:
        """Runs multi-source search (`ddgs`, OpenAlex, Europe PMC, Wikipedia), scores and deduplicates results."""
        q = query.strip()
        if not q:
            raise ValueError("Introduce una consulta para buscar en la web.")

        cache_key = (q.lower(), bool(include_empirical))
        now = time.time()
        with self._search_lock:
            cached = self._search_cache.get(cache_key)
            if cached and (now - cached[0]) < 600.0 and len(cached[1]) >= max_results:
                return [dict(it) for it in cached[1][:max_results]]

        q_keywords = _extract_keywords(q)
        scholar_q = _build_english_scholar_query(q)
        norm_low = _strip_accents(q.lower())
        wants_biomed = any(h in norm_low for h in _BIOMED_HINTS)
        wants_empirical = include_empirical and (wants_biomed or any(h in norm_low for h in _EMPIRICAL_HINTS) or len(q_keywords) >= 3)

        candidates: list[dict[str, Any]] = []
        pool = ThreadPoolExecutor(max_workers=5)
        try:
            futures = [
                pool.submit(self._search_ddgs, q, "es-es", max(max_results + 2, 6)),
                pool.submit(self._search_wikipedia, " ".join(q_keywords[:6]) or q, "es", 2),
            ]
            if wants_empirical and len(scholar_q or q) >= 4:
                futures.append(pool.submit(self._search_openalex, scholar_q or q, 4))
            if wants_biomed and len(scholar_q or q) >= 4:
                futures.append(pool.submit(self._search_europe_pmc, scholar_q or q, 4))
            if wants_empirical and scholar_q and scholar_q != norm_low:
                futures.append(pool.submit(self._search_ddgs, scholar_q, "wt-wt", 4))

            try:
                for fut in as_completed(futures, timeout=7.5):
                    try:
                        candidates.extend(fut.result() or [])
                    except Exception as exc:
                        logger.debug("Search backend skipped: %s", exc)
            except TimeoutError:
                logger.debug("Web search timed out waiting for slow backend; continuing with %d candidates.", len(candidates))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        ranked = self._rank_and_deduplicate(candidates, q_keywords, max_results=max(max_results, 10))
        if not ranked:
            ranked = self._rank_and_deduplicate(self._search_wikipedia(q, "en", max_results), q_keywords, max_results=max_results)
        if ranked:
            with self._search_lock:
                self._search_cache[cache_key] = (time.time(), [dict(it) for it in ranked])
        return ranked[:max_results]

    def _search_ddgs(self, query: str, region: str, max_results: int) -> list[dict[str, Any]]:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS  # pragma: no cover

        out: list[dict[str, Any]] = []
        raw_hits = list(DDGS().text(query, region=region, safesearch="moderate", max_results=max_results))
        for idx, item in enumerate(raw_hits):
            url = str(item.get("href") or item.get("link") or "").strip()
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("body") or item.get("snippet") or "").strip()
            if not url.startswith(("http://", "https://")) or not title:
                continue
            domain = (urlparse(url).hostname or "").lower().removeprefix("www.")
            tier, _, badge = _classify_domain(domain, "ddgs")
            out.append(
                {
                    "title": title,
                    "url": url,
                    "snippet": snippet,
                    "source": "web",
                    "source_domain": domain,
                    "source_tier": tier,
                    "source_badge": badge,
                    "rank_bonus": max(0, 14 - idx * 2),
                }
            )
        return out

    def _search_openalex(self, query: str, max_results: int = 4) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        client, is_shared = _acquire_web_client()
        try:
            resp = client.get(
                "https://api.openalex.org/works",
                params={"search": query, "per-page": max_results},
                headers={"User-Agent": "SecondBrainAI/1.0"},
                timeout=6.0,
            )
            if resp.status_code != 200:
                return []
            for w in resp.json().get("results", []):
                title = str(w.get("title") or "").strip()
                abstract = _reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
                doi_url = str(w.get("doi") or "").strip()
                oa_url = str((w.get("open_access") or {}).get("oa_url") or "").strip()
                url = oa_url if oa_url.startswith("http") else (doi_url or str(w.get("id") or ""))
                year = str(w.get("publication_year") or "")
                cites = int(w.get("cited_by_count") or 0)
                venue = str(((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "").strip()
                if not title or not url:
                    continue
                if not abstract and cites == 0:
                    continue
                domain = (urlparse(url).hostname or "openalex.org").lower().removeprefix("www.")
                badge_parts = ["Estudio"]
                if year:
                    badge_parts.append(year)
                if cites:
                    badge_parts.append(f"{cites} citas")
                snippet = abstract[:320] if abstract else (f"{venue} ({year})." if venue else "")
                out.append(
                    {
                        "title": title,
                        "url": url,
                        "snippet": snippet,
                        "source": "openalex",
                        "source_domain": domain,
                        "source_tier": "cientifico",
                        "source_badge": " · ".join(badge_parts),
                        "year": year,
                        "citations": cites,
                        "doi": doi_url,
                        "journal": venue,
                        "pre_abstract": (
                            f"Título: {title}\nPublicado: {year} | Revista: {venue} | Citas: {cites}\nDOI: {doi_url}\n\n## Abstract\n{abstract}"
                            if abstract
                            else ""
                        ),
                        "rank_bonus": 12 if abstract else 2,
                    }
                )
        finally:
            if not is_shared:
                client.close()
        return out

    def _search_europe_pmc(self, query: str, max_results: int = 4) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        client, is_shared = _acquire_web_client()
        try:
            resp = client.get(
                "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                params={"query": query, "format": "json", "resultType": "core", "pageSize": max_results},
                headers={"User-Agent": "SecondBrainAI/1.0"},
                timeout=6.0,
            )
            if resp.status_code != 200:
                return []
            for p in resp.json().get("resultList", {}).get("result", []):
                title = str(p.get("title") or "").strip().rstrip(".")
                abstract = str(p.get("abstractText") or "").strip()
                pmid = str(p.get("pmid") or "").strip()
                pmcid = str(p.get("pmcid") or "").strip()
                doi = str(p.get("doi") or "").strip()
                year = str(p.get("pubYear") or "").strip()
                cites = int(p.get("citedByCount") or 0)
                journal = str(p.get("journalTitle") or "").strip()
                authors = str(p.get("authorString") or "").strip()
                if not title or not abstract:
                    continue
                if pmcid:
                    url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
                elif pmid:
                    url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
                elif doi:
                    url = f"https://doi.org/{doi}"
                else:
                    continue
                domain = (urlparse(url).hostname or "").lower().removeprefix("www.")
                badge_parts = ["PMC/PubMed"]
                if year:
                    badge_parts.append(year)
                if cites:
                    badge_parts.append(f"{cites} citas")
                out.append(
                    {
                        "title": title,
                        "url": url,
                        "snippet": abstract[:320],
                        "source": "europe_pmc",
                        "source_domain": domain,
                        "source_tier": "cientifico",
                        "source_badge": " · ".join(badge_parts),
                        "year": year,
                        "citations": cites,
                        "doi": f"https://doi.org/{doi}" if doi else "",
                        "journal": journal,
                        "pre_abstract": (
                            f"Título: {title}\nAutores: {authors}\nRevista: {journal} ({year}) | Citas: {cites}\n"
                            + (f"DOI: https://doi.org/{doi}\n" if doi else "")
                            + f"\n## Abstract\n{abstract}"
                        ),
                        "rank_bonus": 15 if pmcid else 12,
                    }
                )
        finally:
            if not is_shared:
                client.close()
        return out

    def _search_wikipedia(self, query: str, lang: str = "es", max_results: int = 2) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        client, is_shared = _acquire_web_client()
        try:
            resp = client.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": max_results},
                headers={"User-Agent": "SecondBrainAI/1.0"},
                timeout=5.0,
            )
            if resp.status_code != 200:
                return []
            for idx, item in enumerate(resp.json().get("query", {}).get("search", [])):
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                slug = title.replace(" ", "_")
                raw_snip = str(item.get("snippet") or "")
                snippet = re.sub(r"<[^>]+>", "", raw_snip).strip()
                out.append(
                    {
                        "title": f"{title} — Wikipedia",
                        "url": f"https://{lang}.wikipedia.org/wiki/{slug}",
                        "snippet": snippet,
                        "source": "wikipedia",
                        "source_domain": f"{lang}.wikipedia.org",
                        "source_tier": "enciclopedia",
                        "source_badge": f"Wikipedia ({lang.upper()})",
                        "rank_bonus": 10 - idx * 2,
                    }
                )
        finally:
            if not is_shared:
                client.close()
        return out

    def _rank_and_deduplicate(
        self,
        candidates: list[dict[str, Any]],
        query_keywords: list[str],
        *,
        max_results: int,
    ) -> list[dict[str, Any]]:
        by_url: dict[str, dict[str, Any]] = {}
        seen_titles: set[str] = set()

        for cand in candidates:
            url = str(cand.get("url") or "").strip()
            if not url:
                continue
            key = _canonical_url_key(url)
            title_norm = re.sub(r"\W+", " ", _strip_accents(cand.get("title", "").lower())).strip()[:90]
            if key in by_url:
                # Merge richer abstract/DOI metadata into existing candidate
                existing = by_url[key]
                if not existing.get("pre_abstract") and cand.get("pre_abstract"):
                    existing["pre_abstract"] = cand["pre_abstract"]
                if not existing.get("citations") and cand.get("citations"):
                    existing["citations"] = cand["citations"]
                continue

            domain = cand.get("source_domain") or (urlparse(url).hostname or "").lower().removeprefix("www.")
            tier, domain_w, default_badge = _classify_domain(domain, str(cand.get("source") or ""))

            # Lexical relevance against BOTH original and translated English keywords
            haystack = _strip_accents((cand.get("title", "") + " " + cand.get("snippet", "")).lower())
            en_keywords = [_ES_TO_EN_TERMS.get(k, k) for k in query_keywords]
            matched_kw = sum(1 for k, ek in zip(query_keywords, en_keywords) if k in haystack or ek in haystack)
            overlap_ratio = matched_kw / max(1, len(query_keywords))

            # Penalize zero/near-zero lexical match strongly so off-topic high-authority homepages sink
            rel_score = overlap_ratio * 42.0
            if matched_kw == 0:
                rel_score -= 30.0
            elif len(urlparse(url).path.strip("/")) == 0 and tier != "cientifico":
                rel_score -= 8.0

            cites_bonus = min(14.0, (int(cand.get("citations") or 0) ** 0.5) * 1.4)
            abstract_bonus = 6.0 if cand.get("pre_abstract") else 0.0
            total_score = rel_score + domain_w + float(cand.get("rank_bonus", 0)) + cites_bonus + abstract_bonus

            item = dict(cand)
            item["source_domain"] = domain
            item["source_tier"] = tier
            item["source_badge"] = item.get("source_badge") or default_badge
            item["_score"] = total_score

            # Deduplicate identical paper titles (e.g. DOI + PubMed mirror) keeping higher scored URL
            if title_norm and title_norm in seen_titles and not item.get("pre_abstract"):
                continue
            if title_norm:
                seen_titles.add(title_norm)
            by_url[key] = item

        ordered = sorted(by_url.values(), key=lambda x: x.get("_score", 0.0), reverse=True)
        cleaned: list[dict[str, Any]] = []
        for it in ordered[:max_results]:
            it.pop("_score", None)
            cleaned.append(it)
        return cleaned

    def research_and_save(
        self,
        query: str,
        *,
        max_sources: int = 4,
        save_to_vault: bool = True,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Searches multi-source empirical & web results, verifies readable evidence, and synthesizes a cited Obsidian note."""
        hits = self.search_web(query, max_results=max(max_sources + 5, 9))
        if not hits:
            raise ValueError("No se encontraron resultados verificables para esa búsqueda.")

        def _fetch_verified(hit: dict[str, Any]) -> dict[str, Any] | None:
            pre_abs = str(hit.get("pre_abstract") or "").strip()
            fetched_text = ""
            fetched_title = hit["title"]
            final_url = hit["url"]
            pub_date = str(hit.get("year") or "")
            try:
                page = fetch_url_content(hit["url"])
                fetched_text = str(page.get("text") or "").strip()
                raw_page_title = str(page.get("title") or "").strip()
                # Preserve scholarly/curated title instead of generic PDF slug filenames like 'pdf' or 's12916-023'
                is_generic_slug = bool(
                    not raw_page_title
                    or raw_page_title.lower() in {"pdf", "download", "article", "viewcontent", "fulltext"}
                    or re.match(r"^[a-z]?\d{4,}[-_.]", raw_page_title.lower())
                    or raw_page_title.lower().endswith(".pdf")
                )
                if not is_generic_slug and hit.get("source") not in {"openalex", "europe_pmc"}:
                    fetched_title = raw_page_title
                final_url = str(page.get("url") or final_url).strip()
                pub_date = str(page.get("published_date") or pub_date).strip()
            except Exception as exc:
                logger.debug("Fetch skipped for %s: %s", hit["url"], exc)

            # Combine fetched full text cleanly with structured OpenAlex/Europe PMC abstract if needed
            best_text = fetched_text
            if pre_abs and (len(fetched_text) < 500 or hit.get("source") in {"openalex", "europe_pmc"}):
                if len(fetched_text) > len(pre_abs) + 300:
                    best_text = f"{pre_abs}\n\n## Texto adicional de la publicación\n{fetched_text}"
                else:
                    best_text = pre_abs

            min_chars = 60 if pre_abs else 260
            if len(best_text.strip()) < min_chars:
                return None

            return {
                "title": fetched_title,
                "url": final_url,
                "source_domain": hit.get("source_domain", ""),
                "source_tier": hit.get("source_tier", "web"),
                "source_badge": hit.get("source_badge", "Web"),
                "year": pub_date,
                "citations": hit.get("citations", 0),
                "doi": hit.get("doi", ""),
                "text": best_text,
            }

        candidates = hits[: max_sources + 4]
        ranked_results: dict[int, dict[str, Any]] = {}
        pool = ThreadPoolExecutor(max_workers=min(5, len(candidates)))
        try:
            future_to_idx = {pool.submit(_fetch_verified, h): idx for idx, h in enumerate(candidates)}
            try:
                for fut in as_completed(future_to_idx, timeout=11.0):
                    idx = future_to_idx[fut]
                    try:
                        res_item = fut.result()
                        if res_item:
                            ranked_results[idx] = res_item
                            if len(ranked_results) >= max_sources:
                                break
                    except Exception:
                        pass
            except TimeoutError:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        verified_sources = [ranked_results[i] for i in sorted(ranked_results.keys())[:max_sources]]

        if not verified_sources:
            # Fallback to snippets if remote sites strictly blocked all scrapers
            for h in hits[:max_sources]:
                txt = str(h.get("pre_abstract") or h.get("snippet") or "").strip()
                if txt:
                    verified_sources.append(
                        {
                            "title": h["title"],
                            "url": h["url"],
                            "source_domain": h.get("source_domain", ""),
                            "source_tier": h.get("source_tier", "web"),
                            "source_badge": h.get("source_badge", "Web"),
                            "year": h.get("year", ""),
                            "citations": h.get("citations", 0),
                            "doi": h.get("doi", ""),
                            "text": txt,
                        }
                    )

        # Give every verified source a balanced context slice so single-pass empirical synthesis runs fast (~4-10s)
        per_budget = min(4000, max(2000, 16000 // max(1, len(verified_sources))))
        bundle_sections: list[str] = []
        appendix_sections: list[str] = ["## Fuentes verificadas y evidencia extraída\n"]
        sources_urls: list[str] = []
        dois: list[str] = []

        for idx, src in enumerate(verified_sources, start=1):
            src["index"] = idx
            src["chars_extracted"] = len(src["text"])
            sources_urls.append(src["url"])
            if src["doi"] and src["doi"] not in dois:
                dois.append(src["doi"])

            meta_line = f"{src['source_badge']}" + (f" · Dominio: {src['source_domain']}" if src["source_domain"] else "")
            bundle_sections.append(
                f"[{idx}] {src['title']} ({meta_line})\n"
                f"URL: {src['url']}\n"
                + (f"DOI: {src['doi']}\n" if src["doi"] else "")
                + f"\n{src['text'][:per_budget]}"
            )
            appendix_sections.append(
                f"### [{idx}] [{src['title']}]({src['url']})\n"
                f"- **Tipo / Credibilidad:** {meta_line}\n"
                + (f"- **DOI:** {src['doi']}\n" if src["doi"] else "")
                + f"\n{src['text'][:3500]}\n"
            )

        bundle = "\n\n---\n\n".join(bundle_sections)
        res = self.ingestion.ingest_content(
            title_hint=f"Investigación: {query.strip()}",
            raw_text=bundle,
            url="",
            save_raw_capture=False,
            save_as_draft=not save_to_vault,
            use_ai=True,
            target_folder="Notas/Web" if save_to_vault else "",
            model=model,
            task_type="web_research",
            system_prompt_override=WEB_RESEARCH_SYSTEM_PROMPT,
            extra_frontmatter={
                "sources_verified": len(verified_sources),
                "source_urls": sources_urls,
                "dois": dois,
            },
            evidence_appendix="\n".join(appendix_sections),
            chunk_chars=36000,
        )
        res["title"] = res.get("structured", {}).get("title") or f"Investigación: {query.strip()}"
        res["sources"] = sources_urls
        res["verified_sources"] = [
            {k: v for k, v in s.items() if k != "text"} for s in verified_sources
        ]
        res["web_results"] = hits
        res["fetched_sources"] = sources_urls
        return res
