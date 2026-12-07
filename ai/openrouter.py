"""OpenRouter API client with SSL truststore support, retries, caching, and error handling."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import ssl
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import httpx

from config import Config, OPENROUTER_CHAT_URL, OPENROUTER_KEY_URL, OPENROUTER_MODELS_URL
from memory.database import Database

logger = logging.getLogger("second_brain.openrouter")

TASK_MODEL_PROFILES: dict[str, dict[str, Any]] = {
    "agent": {
        "label": "Agente y razonamiento",
        "candidates": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "baidu/ernie-5.5-flash-preview:free",
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-lightning:free",
            "openrouter/free",
        ],
    },
    "rag": {
        "label": "Preguntas y síntesis de notas (RAG)",
        "candidates": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "google/gemma-4-31b-it:free",
            "baidu/ernie-5.5-flash-preview:free",
            "nvidia/nemotron-3.5-lightning:free",
            "openrouter/free",
        ],
    },
    "ingest": {
        "label": "Estructuración, clasificación e ideas (JSON)",
        "candidates": [
            "baidu/ernie-5.5-flash-preview:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-31b-it:free",
            "openrouter/free",
        ],
    },
    "web_research": {
        "label": "Investigación y síntesis web",
        "candidates": [
            "baidu/ernie-5.5-flash-preview:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-31b-it:free",
            "openrouter/free",
        ],
    },
    "vision": {
        "label": "Visión, OCR, PDF escaneado y vídeo",
        "candidates": [
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "openrouter/free",
        ],
    },
    "graph": {
        "label": "Red de relaciones IA",
        "candidates": [
            "baidu/ernie-5.5-flash-preview:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "google/gemma-4-31b-it:free",
            "openrouter/free",
        ],
    },
    "study": {
        "label": "Estudio, flashcards y explicaciones",
        "candidates": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "baidu/ernie-5.5-flash-preview:free",
            "google/gemma-4-31b-it:free",
            "openrouter/free",
        ],
    },
    "compiler": {
        "label": "Compilación e ideas cruzadas",
        "candidates": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "baidu/ernie-5.5-flash-preview:free",
            "google/gemma-4-31b-it:free",
            "openrouter/free",
        ],
    },
    "fast": {
        "label": "Resúmenes rápidos y secciones largas",
        "candidates": [
            "nvidia/nemotron-3.5-lightning:free",
            "baidu/ernie-5.5-flash-preview:free",
            "google/gemma-4-26b-a4b-it:free",
            "openrouter/free",
        ],
    },
    "general": {
        "label": "Tareas generales",
        "candidates": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "baidu/ernie-5.5-flash-preview:free",
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-lightning:free",
            "openrouter/free",
        ],
    },
}


def infer_task_type(task_type: str = "", cache_operation: str = "") -> str:
    """Normalizes or infers task type from operation name for specialized auto model routing."""
    t = (task_type or "").strip().lower()
    if t and t in TASK_MODEL_PROFILES and t != "general":
        return t
    op = (cache_operation or "").strip().lower()
    if op.startswith("vision_"):
        return "vision"
    if op.startswith("ingest_chunk_"):
        return "fast"
    if op in {"ingestion_deep", "canvas"}:
        return "ingest"
    if op == "web_research":
        return "web_research"
    if op == "ai_network_graph":
        return "graph"
    if op.startswith("study_"):
        return "study"
    if op in {"knowledge_compile", "ideas"}:
        return "compiler"
    if op in {"daily_summary", "weekly_review"}:
        return "fast"
    if op in {"rag_chat"}:
        return "rag"
    return t if t in TASK_MODEL_PROFILES else "general"


def resolve_auto_model_pair(
    task_type: str = "general",
    config_fallback: str = "google/gemma-4-31b-it:free",
    cooldowns: dict[str, float] | None = None,
) -> tuple[str, str]:
    """Picks the highest-ranked available model and fallback for a given task type."""
    now = time.time()
    cd = cooldowns or {}
    profile = TASK_MODEL_PROFILES.get(task_type) or TASK_MODEL_PROFILES["general"]
    candidates = list(profile["candidates"])
    available = [m for m in candidates if cd.get(m, 0.0) <= now]
    if not available:
        available = candidates
    primary = available[0]
    fallback = next((m for m in available[1:] if m != primary), "") or config_fallback or "openrouter/free"
    return primary, fallback


@lru_cache(maxsize=1)
def build_ssl_context() -> ssl.SSLContext | bool:
    """Uses OS certificate store via truststore on Windows when available."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        try:
            import certifi

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return True


class OpenRouterError(RuntimeError):
    """Base error for OpenRouter API failures."""

    def __init__(self, message: str, *, code: str = "openrouter_error", status_code: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class OpenRouterAuthError(OpenRouterError):
    pass


class OpenRouterRateLimitError(OpenRouterError):
    pass


class OpenRouterModelError(OpenRouterError):
    pass


class OpenRouterToolUnsupportedError(OpenRouterError):
    pass


class OpenRouterCancelledError(OpenRouterError):
    pass


@dataclass
class OpenRouterResult:
    """Normalized result from an OpenRouter chat completion."""

    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    model_used: str = ""
    tokens_used: int = 0
    cached: bool = False
    raw_message: dict[str, Any] = field(default_factory=dict)


class OpenRouterClient:
    """Thread-safe OpenRouter HTTP client with persistent connection pool, caching, and key protection."""

    def __init__(self, config: Config, db: Database) -> None:
        self.config = config
        self.db = db
        self._semaphore = threading.Semaphore(5)
        self._ssl_verify = build_ssl_context()
        self._http_client = httpx.Client(
            timeout=45.0,
            verify=self._ssl_verify,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        self._models_cache: list[dict[str, Any]] = []
        self._models_cache_ts: float = 0.0
        self._models_lock = threading.Lock()

    def close(self) -> None:
        try:
            self._http_client.close()
        except Exception:
            pass

    def _headers(self) -> dict[str, str]:
        if not self.config.has_api_key():
            raise OpenRouterAuthError(
                "No hay ninguna API Key de OpenRouter configurada.",
                code="missing_api_key",
            )
        return {
            "Authorization": f"Bearer {self.config.openrouter_api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": f"http://{self.config.flask_host}:{self.config.flask_port}",
            "X-Title": "SECOND BRAIN AI",
        }

    def check_connection(self) -> dict[str, Any]:
        """Verifies API key and account tier without consuming completion tokens."""
        headers = self._headers()
        try:
            resp = self._http_client.get(OPENROUTER_KEY_URL, headers=headers, timeout=15.0)
        except httpx.TimeoutException as exc:
            raise OpenRouterError("Tiempo de espera agotado al conectar con OpenRouter.", code="timeout") from exc
        except httpx.RequestError as exc:
            raise OpenRouterError(f"Error de red al conectar con OpenRouter: {exc}", code="network_error") from exc

        if resp.status_code in (401, 403):
            raise OpenRouterAuthError("La API Key de OpenRouter es inválida o fue revocada.", code="invalid_key", status_code=resp.status_code)
        if resp.status_code >= 400:
            raise OpenRouterError(
                f"OpenRouter devolvió HTTP {resp.status_code} al comprobar la clave.",
                code="http_error",
                status_code=resp.status_code,
            )

        try:
            payload = resp.json().get("data", {})
        except Exception as exc:
            raise OpenRouterError("Respuesta malformada de OpenRouter al validar la clave.", code="bad_json") from exc

        return {
            "connected": True,
            "is_free_tier": bool(payload.get("is_free_tier", False)),
            "usage": payload.get("usage", 0),
            "limit_remaining": payload.get("limit_remaining"),
            "free_model_daily_requests": payload.get("free_model_daily_requests"),
        }

    def fetch_models(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Fetches available OpenRouter models with free/tool-calling capability flags."""
        with self._models_lock:
            if not force_refresh and self._models_cache and (time.time() - self._models_cache_ts) < 900:
                return list(self._models_cache)

        headers = {"Accept": "application/json"}
        if self.config.has_api_key():
            headers["Authorization"] = f"Bearer {self.config.openrouter_api_key}"

        try:
            resp = self._http_client.get(OPENROUTER_MODELS_URL, headers=headers, timeout=20.0)
        except httpx.TimeoutException as exc:
            raise OpenRouterError("Tiempo de espera agotado al listar modelos de OpenRouter.", code="timeout") from exc
        except httpx.RequestError as exc:
            raise OpenRouterError(f"Error de red al obtener modelos de OpenRouter: {exc}", code="network_error") from exc

        if resp.status_code >= 400:
            raise OpenRouterError(
                f"OpenRouter devolvió HTTP {resp.status_code} al listar modelos.",
                code="models_http_error",
                status_code=resp.status_code,
            )

        try:
            raw_models = resp.json().get("data", [])
        except Exception as exc:
            raise OpenRouterError("Respuesta JSON inválida en catálogo de modelos.", code="bad_json") from exc

        normalized: list[dict[str, Any]] = []
        for m in raw_models:
            model_id = str(m.get("id") or "").strip()
            if not model_id or model_id.startswith("~"):
                continue
            pricing = m.get("pricing") or {}
            prompt_p = str(pricing.get("prompt", "1"))
            comp_p = str(pricing.get("completion", "1"))
            is_free = (
                (prompt_p == "0" and comp_p == "0")
                or model_id.endswith(":free")
                or model_id == "openrouter/free"
            )
            arch = m.get("architecture") or {}
            out_mods = arch.get("output_modalities") or ["text"]
            is_text_chat = "text" in out_mods
            if not is_text_chat:
                continue

            supported = m.get("supported_parameters") or []
            supports_tools = "tools" in supported
            in_mods = arch.get("input_modalities") or ["text"]
            supports_vision = "image" in in_mods
            supports_audio = "audio" in in_mods
            normalized.append(
                {
                    "id": model_id,
                    "name": str(m.get("name") or model_id),
                    "context_length": int(m.get("context_length") or 8192),
                    "is_free": is_free,
                    "supports_tools": supports_tools,
                    "supports_vision": supports_vision,
                    "supports_audio": supports_audio,
                    "input_modalities": in_mods,
                    "modality": str(arch.get("modality") or "text->text"),
                    "prompt_price": prompt_p,
                    "completion_price": comp_p,
                }
            )

        # Put free + tool-capable models first for great UX
        normalized.sort(key=lambda item: (not item["is_free"], not item["supports_tools"], item["id"]))
        with self._models_lock:
            self._models_cache = normalized
            self._models_cache_ts = time.time()
        return list(normalized)

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        fallback_model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        use_cache: bool = False,
        cache_operation: str = "chat",
        related_paths: list[str] | None = None,
        cancel_event: threading.Event | None = None,
        task_type: str = "general",
    ) -> OpenRouterResult:
        """Executes chat completion against OpenRouter with caching, retries, and fallback."""
        if cancel_event and cancel_event.is_set():
            raise OpenRouterCancelledError("Generación cancelada por el usuario.", code="cancelled")

        requested = (model or "").strip()
        effective_pref = requested or (self.config.openrouter_model or "auto").strip()
        if effective_pref.lower() in {"", "auto"}:
            resolved_task = infer_task_type(task_type, cache_operation)
            primary, auto_fb = resolve_auto_model_pair(resolved_task, self.config.openrouter_fallback_model)
            fallback = (fallback_model or auto_fb or self.config.openrouter_fallback_model or "openrouter/free").strip()
        else:
            primary = effective_pref
            fallback = (fallback_model or self.config.openrouter_fallback_model or "openrouter/free").strip()
            if fallback.lower() == "auto":
                _, fallback = resolve_auto_model_pair(infer_task_type(task_type, cache_operation))
        tokens_cap = max_tokens or self.config.ai_max_tokens
        temp = self.config.ai_temperature if temperature is None else temperature

        cache_key = ""
        prompt_hash = ""
        if use_cache and not tools:
            serialized = json.dumps(
                {"model": primary, "messages": messages, "temp": round(temp, 2), "max_tokens": tokens_cap},
                ensure_ascii=False,
                sort_keys=True,
            )
            prompt_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            cache_key = f"{cache_operation}:{prompt_hash}"
            cached_text = self.db.get_cached_ai(cache_key)
            if cached_text is not None and not cached_text.lstrip().startswith("Here's a thinking process:"):
                return OpenRouterResult(content=cached_text, model_used=f"{primary} (cache)", cached=True)

        models_to_try = [primary]
        if fallback and fallback not in models_to_try:
            models_to_try.append(fallback)
        if effective_pref.lower() in {"", "auto"}:
            prof_cands = (TASK_MODEL_PROFILES.get(infer_task_type(task_type, cache_operation)) or {}).get("candidates", [])
            for extra_m in prof_cands:
                if extra_m not in models_to_try and len(models_to_try) < 4:
                    models_to_try.append(extra_m)
        if "openrouter/free" not in models_to_try:
            models_to_try.append("openrouter/free")

        last_error: OpenRouterError | None = None
        for idx, candidate_model in enumerate(models_to_try):
            if cancel_event and cancel_event.is_set():
                raise OpenRouterCancelledError("Generación cancelada por el usuario.", code="cancelled")
            try:
                result = self._send_with_retries(
                    candidate_model=candidate_model,
                    messages=messages,
                    tools=tools,
                    max_tokens=tokens_cap,
                    temperature=temp,
                    cancel_event=cancel_event,
                )
                if cache_key and result.content:
                    self.db.set_cached_ai(
                        cache_key=cache_key,
                        model=result.model_used,
                        operation=cache_operation,
                        prompt_hash=prompt_hash,
                        response_text=result.content,
                        related_paths=related_paths,
                        tokens_used=result.tokens_used,
                    )
                return result
            except OpenRouterAuthError:
                raise
            except OpenRouterCancelledError:
                raise
            except OpenRouterToolUnsupportedError as exc:
                last_error = exc
                logger.warning("Model %s rejected tool calling: %s", candidate_model, exc)
                continue
            except OpenRouterError as exc:
                last_error = exc
                logger.warning("Model %s failed (%s), trying fallback if available.", candidate_model, exc.code)
                if idx < len(models_to_try) - 1:
                    continue

        if last_error is not None:
            raise last_error
        raise OpenRouterError("No se pudo completar la petición en OpenRouter.", code="unknown")

    def _send_with_retries(
        self,
        *,
        candidate_model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float,
        cancel_event: threading.Event | None,
    ) -> OpenRouterResult:
        headers = self._headers()
        body: dict[str, Any] = {
            "model": candidate_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        for attempt in range(2):
            if cancel_event and cancel_event.is_set():
                raise OpenRouterCancelledError("Generación cancelada por el usuario.", code="cancelled")

            with self._semaphore:
                try:
                    resp = self._http_client.post(OPENROUTER_CHAT_URL, headers=headers, json=body, timeout=45.0)
                except httpx.TimeoutException as exc:
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    raise OpenRouterError(
                        f"Timeout al esperar respuesta de {candidate_model}.",
                        code="timeout",
                    ) from exc
                except httpx.RequestError as exc:
                    raise OpenRouterError(
                        f"Error de conexión con OpenRouter: {exc}",
                        code="network_error",
                    ) from exc

            if resp.status_code in (401, 403):
                raise OpenRouterAuthError(
                    "API Key de OpenRouter rechazada (401/403). Verifica tu clave en Settings.",
                    code="auth_error",
                    status_code=resp.status_code,
                )

            if resp.status_code == 429:
                # Fail fast on rate limit so fallback models take over immediately
                raise OpenRouterRateLimitError(
                    f"Límite de peticiones alcanzado (429) para {candidate_model}.",
                    code="rate_limit",
                    status_code=429,
                )

            if resp.status_code in (502, 503, 504):
                if attempt == 0:
                    time.sleep(1.2)
                    continue
                raise OpenRouterModelError(
                    f"El modelo {candidate_model} no está disponible temporalmente ({resp.status_code}).",
                    code="model_unavailable",
                    status_code=resp.status_code,
                )

            if resp.status_code in (400, 404, 422):
                err_msg = self._extract_error_message(resp)
                low = err_msg.lower()
                if tools and any(k in low for k in ("tool", "function", "supported_parameters", "tool_choice")):
                    raise OpenRouterToolUnsupportedError(
                        f"El modelo {candidate_model} no admite tool calling en este momento: {err_msg}",
                        code="tools_unsupported",
                        status_code=resp.status_code,
                    )
                raise OpenRouterModelError(
                    f"Error del modelo {candidate_model}: {err_msg}",
                    code="model_error",
                    status_code=resp.status_code,
                )

            if resp.status_code >= 400:
                err_msg = self._extract_error_message(resp)
                raise OpenRouterError(
                    f"OpenRouter devolvió HTTP {resp.status_code}: {err_msg}",
                    code="http_error",
                    status_code=resp.status_code,
                )

            try:
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    if "error" in data:
                        raise OpenRouterModelError(
                            str(data["error"].get("message") or data["error"]),
                            code="provider_error",
                        )
                    raise OpenRouterError("OpenRouter devolvió una respuesta vacía sin choices.", code="empty_choices")

                msg = choices[0].get("message") or {}
                content = msg.get("content") or ""
                if isinstance(content, list):
                    content = "\n".join(
                        str(part.get("text", "")) for part in content if isinstance(part, dict)
                    )
                content_str = re.sub(r"<think>[\s\S]*?</think>", "", str(content), flags=re.IGNORECASE).strip()
                # Never copy internal model reasoning into content when output was exhausted before answering
                if (not content_str or content_str.startswith("Here's a thinking process:")) and not msg.get("tool_calls"):
                    raise OpenRouterModelError(
                        f"El modelo {candidate_model} agotó los tokens internos sin devolver una respuesta final.",
                        code="empty_content",
                    )
                tool_calls = msg.get("tool_calls") or []
                usage = data.get("usage") or {}
                total_tokens = int(usage.get("total_tokens") or 0)
                model_used = str(data.get("model") or candidate_model)

                return OpenRouterResult(
                    content=content_str,
                    tool_calls=tool_calls if isinstance(tool_calls, list) else [],
                    model_used=model_used,
                    tokens_used=total_tokens,
                    cached=False,
                    raw_message=msg,
                )
            except OpenRouterError:
                raise
            except Exception as exc:
                raise OpenRouterError(f"Respuesta malformada de OpenRouter: {exc}", code="malformed_response") from exc

        raise OpenRouterError("No se pudo obtener respuesta de OpenRouter tras reintentos.", code="retry_exhausted")

    @staticmethod
    def _extract_error_message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict) and "error" in data:
                err = data["error"]
                if isinstance(err, dict):
                    return str(err.get("message") or err)
                return str(err)
        except Exception:
            pass
        return resp.text[:300]
