"""Model capability tracking, cooldown management, and model selector helpers."""

from __future__ import annotations

import time
from typing import Any

from ai.openrouter import (
    OpenRouterClient,
    OpenRouterError,
    TASK_MODEL_PROFILES,
    resolve_auto_model_pair,
)
from config import Config

RECOMMENDED_MODEL_LABELS: dict[str, tuple[int, str]] = {
    "nvidia/nemotron-3-ultra-550b-a55b:free": (1, "Mejor razonamiento, agente y RAG (550B)"),
    "baidu/ernie-5.5-flash-preview:free": (2, "Mejor estructuración, JSON, web y red IA (280B)"),
    "nvidia/nemotron-3.5-super-vl:free": (3, "Mejor visión, OCR de PDFs, imágenes y vídeo (120B VL)"),
    "google/gemma-4-31b-it:free": (4, "Multimodal preciso y síntesis general (31B)"),
    "nvidia/nemotron-3.5-lightning:free": (5, "Ultra rápido contexto 1M para resúmenes"),
    "google/gemma-4-26b-a4b-it:free": (6, "Multimodal ligero de baja latencia (26B MoE)"),
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": (7, "Omni texto/imagen/audio/vídeo (30B)"),
    "particle-ai/particle-1:free": (8, "Ingeniería, programación y notas técnicas (1M)"),
    "openrouter/free": (9, "Router general gratuito de OpenRouter"),
}

EXCLUDED_FROM_RECOMMENDED: set[str] = {
    "scaledown/toolcall:free",
    "google/lyria-3-clip-preview",
    "google/lyria-3-pro-preview",
}

CURATED_FALLBACK_MODELS: list[dict[str, Any]] = [
    {
        "id": "nvidia/nemotron-3-ultra-550b-a55b:free",
        "name": "NVIDIA: Nemotron 3 Ultra 550B (free)",
        "context_length": 1000000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": False,
        "modality": "text->text",
    },
    {
        "id": "baidu/ernie-5.5-flash-preview:free",
        "name": "Baidu: ERNIE-5.5-Flash-Preview (free)",
        "context_length": 1024000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": False,
        "modality": "text->text",
    },
    {
        "id": "nvidia/nemotron-3.5-super-vl:free",
        "name": "NVIDIA: Nemotron 3.5 Super VL (free)",
        "context_length": 1000000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image+video->text",
    },
    {
        "id": "google/gemma-4-31b-it:free",
        "name": "Google: Gemma 4 31B (free)",
        "context_length": 262144,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image+video->text",
    },
    {
        "id": "nvidia/nemotron-3.5-lightning:free",
        "name": "NVIDIA: Nemotron 3.5 Lightning (free)",
        "context_length": 1000000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": False,
        "modality": "text->text",
    },
    {
        "id": "google/gemma-4-26b-a4b-it:free",
        "name": "Google: Gemma 4 26B A4B (free)",
        "context_length": 262144,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image+video->text",
    },
    {
        "id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "name": "NVIDIA: Nemotron 3 Nano Omni (free)",
        "context_length": 256000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image+audio+video->text",
    },
    {
        "id": "particle-ai/particle-1:free",
        "name": "Particle AI: Particle-1 (free)",
        "context_length": 1048576,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image->text",
    },
    {
        "id": "openrouter/free",
        "name": "OpenRouter: Free Models Router",
        "context_length": 200000,
        "is_free": True,
        "supports_tools": True,
        "supports_vision": True,
        "modality": "text+image->text",
    },
]


class ModelManager:
    """Manages available OpenRouter models, capability discovery, task routing, and health cooldowns."""

    def __init__(self, config: Config, client: OpenRouterClient) -> None:
        self.config = config
        self.client = client
        self._cooldowns: dict[str, float] = {}

    def task_recommendations(self) -> list[dict[str, Any]]:
        """Returns the curated best default model + fallback for each task profile."""
        rows: list[dict[str, Any]] = []
        for task_key in ("agent", "ingest", "web_research", "vision", "graph", "fast"):
            prof = TASK_MODEL_PROFILES[task_key]
            primary, fallback = resolve_auto_model_pair(task_key, self.config.openrouter_fallback_model, self._cooldowns)
            rows.append(
                {
                    "task": task_key,
                    "label": prof["label"],
                    "primary": primary,
                    "fallback": fallback,
                }
            )
        return rows

    def get_models(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Returns live OpenRouter models or curated offline list if API is unreachable."""
        live = True
        warning = ""
        try:
            models = self.client.fetch_models(force_refresh=force_refresh)
        except OpenRouterError as exc:
            live = False
            warning = str(exc)
            models = [dict(m) for m in CURATED_FALLBACK_MODELS]

        now = time.time()
        filtered: list[dict[str, Any]] = []
        for m in models:
            mid = str(m.get("id") or "")
            if mid in EXCLUDED_FROM_RECOMMENDED:
                continue
            item = dict(m)
            cd_until = self._cooldowns.get(mid, 0.0)
            item["in_cooldown"] = cd_until > now
            rec = RECOMMENDED_MODEL_LABELS.get(mid)
            item["recommended"] = rec is not None
            item["recommended_rank"] = rec[0] if rec else 999
            item["recommended_for"] = rec[1] if rec else ""
            filtered.append(item)

        filtered.sort(
            key=lambda item: (
                not item["recommended"],
                item["recommended_rank"],
                not item.get("is_free", False),
                not item.get("supports_tools", False),
                item.get("id", ""),
            )
        )

        return {
            "models": filtered,
            "live": live,
            "warning": warning,
            "primary_model": self.config.openrouter_model,
            "fallback_model": self.config.openrouter_fallback_model,
            "task_recommendations": self.task_recommendations(),
        }

    def supports_tools(self, model_id: str) -> bool:
        """Checks whether a model supports OpenRouter tool calling."""
        try:
            models = self.client.fetch_models()
            for m in models:
                if m["id"] == model_id:
                    return bool(m.get("supports_tools", False))
        except Exception:
            pass
        for m in CURATED_FALLBACK_MODELS:
            if m["id"] == model_id:
                return bool(m.get("supports_tools", False))
        # Conservatively allow trying if unknown unless it explicitly lacks support
        return True

    def mark_cooldown(self, model_id: str, seconds: int = 90) -> None:
        self._cooldowns[model_id] = time.time() + seconds

    def select_models_for_task(self, task_type: str = "agent", requested_model: str | None = None) -> tuple[str, str]:
        """Selects active primary & fallback models for a task, resolving 'auto' to the best free specialist."""
        explicit = (requested_model or "").strip()
        pref = explicit or (self.config.openrouter_model or "auto").strip()
        if pref.lower() in {"", "auto"}:
            return resolve_auto_model_pair(task_type, self.config.openrouter_fallback_model, self._cooldowns)

        fallback = (self.config.openrouter_fallback_model or "google/gemma-4-31b-it:free").strip()
        if fallback.lower() == "auto" or fallback == pref:
            _, auto_fb = resolve_auto_model_pair(task_type, "openrouter/free", self._cooldowns)
            fallback = auto_fb if auto_fb != pref else "openrouter/free"

        now = time.time()
        if self._cooldowns.get(pref, 0.0) > now and fallback and self._cooldowns.get(fallback, 0.0) <= now:
            return fallback, pref
        return pref, fallback

    def select_effective_models(self, requested_model: str | None = None) -> tuple[str, str]:
        """Picks active primary & fallback models respecting cooldowns."""
        return self.select_models_for_task("agent", requested_model)

    def supports_vision(self, model_id: str) -> bool:
        if not model_id or model_id.lower() == "auto":
            return False
        try:
            for m in self.client.fetch_models():
                if m["id"] == model_id:
                    return bool(m.get("supports_vision", False))
        except Exception:
            pass
        for m in CURATED_FALLBACK_MODELS:
            if m["id"] == model_id:
                return bool(m.get("supports_vision", False))
        return False

    def select_vision_models(self, requested_model: str | None = None) -> tuple[str, str]:
        """Returns primary & fallback vision-capable models, honoring user vision choice or selecting best VL default."""
        explicit = (requested_model or self.config.openrouter_model or "").strip()
        preferred: list[str] = []
        if explicit and explicit.lower() != "auto":
            preferred.append(explicit)
        preferred.extend(TASK_MODEL_PROFILES["vision"]["candidates"])

        now = time.time()
        candidates: list[str] = []
        for mid in preferred:
            if not mid or mid in candidates:
                continue
            if self._cooldowns.get(mid, 0.0) <= now and (mid == "openrouter/free" or self.supports_vision(mid)):
                candidates.append(mid)
        if not candidates:
            return "nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free"
        primary = candidates[0]
        fallback = candidates[1] if len(candidates) > 1 else "openrouter/free"
        return primary, fallback
