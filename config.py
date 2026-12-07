"""Centralized JSON configuration and secure logging for SECOND BRAIN AI."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

BASE_DIR: Path = Path(__file__).resolve().parent
DATA_DIR: Path = BASE_DIR / "data"
LOGS_DIR: Path = BASE_DIR / "logs"
BACKUPS_DIR: Path = BASE_DIR / "backups"
CONFIG_PATH: Path = BASE_DIR / "config.json"
ENV_PATH: Path = BASE_DIR / ".env"

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"

RECOMMENDED_VAULT_FOLDERS: list[str] = [
    "Notas/Conceptos",
    "Notas/Documentos",
    "Notas/Web",
    "Proyectos",
    "Ideas",
    "Diario",
    "Mapas",
    "Adjuntos",
    "Archivo",
]

SAFE_DRAFT_FOLDERS: tuple[str, ...] = (
    "Notas",
    "Ideas",
    "Diario",
    "Mapas",
    "Adjuntos",
    "Borradores",
    "00_INBOX",
    "04_DAILY",
    "05_MAPS",
    "90_AI/Drafts",
    "90_AI/Reports",
)

DEFAULT_AUTOMATIONS: dict[str, bool] = {
    "auto_index_on_change": True,
    "auto_daily_note": False,
    "auto_weekly_review": False,
    "auto_connection_scan": True,
    "auto_snapshot": True,
}

DEFAULT_SEARCH_SETTINGS: dict[str, Any] = {
    "enable_semantic": True,
    "hybrid_weight_fts": 0.65,
    "hybrid_weight_semantic": 0.35,
    "max_rag_chunks": 8,
    "max_rag_chars": 12000,
}

DEFAULT_PERMISSION_SETTINGS: dict[str, bool] = {
    "auto_allow_safe_drafts": True,
    "require_confirm_overwrite": True,
    "require_confirm_destructive": True,
}

DEFAULT_DAILY_SETTINGS: dict[str, str] = {
    "folder": "Diario",
    "template_path": "Plantillas/Daily Note.md",
}

DEFAULT_CONFIG_VALUES: dict[str, Any] = {
    "openrouter_api_key": "",
    "obsidian_vault_path": "",
    "openrouter_model": "auto",
    "openrouter_fallback_model": "nvidia/nemotron-3.5-lightning:free",
    "flask_host": "127.0.0.1",
    "flask_port": 5000,
    "flask_debug": False,
    "allow_non_local_bind": False,
    "ai_max_tokens": 2048,
    "ai_temperature": 0.3,
    "embeddings_backend": "auto",
    "automations": DEFAULT_AUTOMATIONS,
    "search_settings": DEFAULT_SEARCH_SETTINGS,
    "permission_settings": DEFAULT_PERMISSION_SETTINGS,
    "daily_settings": DEFAULT_DAILY_SETTINGS,
}

_FIELD_LABELS: dict[str, str] = {
    "openrouter_api_key": "API Key de OpenRouter",
    "obsidian_vault_path": "Ruta de la bóveda de Obsidian",
    "openrouter_model": "Modelo principal de IA",
    "openrouter_fallback_model": "Modelo alternativo (respaldo)",
    "flask_host": "Host del servidor local",
    "flask_port": "Puerto del servidor local",
    "ai_max_tokens": "Límite de tokens IA",
    "ai_temperature": "Temperatura IA",
    "embeddings_backend": "Motor de embeddings",
    "automations": "Automatizaciones",
    "search_settings": "Ajustes de búsqueda y RAG",
    "permission_settings": "Permisos de seguridad",
    "daily_settings": "Configuración de Daily Notes",
}

_LEGACY_ENV_KEY_MAP: dict[str, str] = {
    "OPENROUTER_API_KEY": "openrouter_api_key",
    "OPENROUTER_MODEL": "openrouter_model",
    "OPENROUTER_FALLBACK_MODEL": "openrouter_fallback_model",
    "OBSIDIAN_VAULT_PATH": "obsidian_vault_path",
    "FLASK_HOST": "flask_host",
    "FLASK_PORT": "flask_port",
    "FLASK_DEBUG": "flask_debug",
    "ALLOW_NON_LOCAL_BIND": "allow_non_local_bind",
    "AI_MAX_TOKENS": "ai_max_tokens",
    "AI_TEMPERATURE": "ai_temperature",
    "EMBEDDINGS_BACKEND": "embeddings_backend",
}

_CONFIG_IO_LOCK = threading.RLock()


class SecretMaskingFilter(logging.Filter):
    """Redacts API keys and bearer tokens from log records."""

    _KEY_PATTERN = re.compile(r"(sk-or-v1-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._KEY_PATTERN.sub("[REDACTED_SECRET]", record.msg)
        if record.args:
            sanitized_args = []
            for arg in record.args if isinstance(record.args, tuple) else (record.args,):
                if isinstance(arg, str):
                    sanitized_args.append(self._KEY_PATTERN.sub("[REDACTED_SECRET]", arg))
                else:
                    sanitized_args.append(arg)
            record.args = tuple(sanitized_args)
        return True


def setup_logging(logs_dir: Path = LOGS_DIR, level: int = logging.INFO) -> logging.Logger:
    """Initializes application-wide logging with secret masking."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    root_logger = logging.getLogger("second_brain")
    if root_logger.handlers:
        return root_logger

    root_logger.setLevel(level)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    mask_filter = SecretMaskingFilter()

    file_handler = RotatingFileHandler(
        logs_dir / "second_brain.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(mask_filter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(mask_filter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    root_logger.propagate = False
    return root_logger


def _parse_legacy_env(path: Path) -> dict[str, Any]:
    """Dependency-free parser used solely for one-time migration from legacy .env files."""
    if not path.exists() or not path.is_file():
        return {}
    parsed: dict[str, Any] = {}
    try:
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_key = k.strip()
            if env_key not in _LEGACY_ENV_KEY_MAP:
                continue
            cleaned = v.strip()
            if (cleaned.startswith('"') and cleaned.endswith('"')) or (
                cleaned.startswith("'") and cleaned.endswith("'")
            ):
                cleaned = cleaned[1:-1]
            parsed[_LEGACY_ENV_KEY_MAP[env_key]] = cleaned
    except OSError:
        return {}
    return parsed


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "si", "sí", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
    return default


def _parse_int(value: Any, default: int, min_val: int, max_val: int) -> tuple[int, bool]:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default, False
    if parsed < min_val or parsed > max_val:
        return max(min_val, min(max_val, parsed)), False
    return parsed, True


def _parse_float(value: Any, default: float, min_val: float, max_val: float) -> tuple[float, bool]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default, False
    if parsed < min_val or parsed > max_val:
        return max(min_val, min(max_val, parsed)), False
    return parsed, True


def _merge_section(default: dict[str, Any], raw: Any) -> tuple[dict[str, Any], bool]:
    out = copy.deepcopy(default)
    if not isinstance(raw, dict):
        return out, False
    complete = all(k in raw for k in default)
    for k, dv in default.items():
        if k not in raw:
            continue
        rv = raw[k]
        if isinstance(dv, bool):
            out[k] = _parse_bool(rv, dv)
        elif isinstance(dv, int):
            out[k] = _parse_int(rv, dv, 1, 500000)[0]
        elif isinstance(dv, float):
            out[k] = _parse_float(rv, dv, 0.0, 1.0)[0]
        else:
            out[k] = str(rv).strip() or dv
    return out, complete


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


@dataclass
class Config:
    """Mutable runtime configuration synchronized with config.json."""

    base_dir: Path = BASE_DIR
    config_path: Path = CONFIG_PATH
    env_path: Path = ENV_PATH
    data_dir: Path = DATA_DIR
    logs_dir: Path = LOGS_DIR
    backups_dir: Path = BACKUPS_DIR
    db_path: Path = field(default_factory=lambda: DATA_DIR / "index.db")

    openrouter_api_key: str = ""
    openrouter_model: str = "auto"
    openrouter_fallback_model: str = "nvidia/nemotron-3.5-lightning:free"
    obsidian_vault_path: str = ""
    flask_host: str = "127.0.0.1"
    flask_port: int = 5000
    flask_debug: bool = False
    allow_non_local_bind: bool = False
    ai_max_tokens: int = 2048
    ai_temperature: float = 0.3
    embeddings_backend: str = "auto"

    automations: dict[str, bool] = field(default_factory=lambda: copy.deepcopy(DEFAULT_AUTOMATIONS))
    search_settings: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_SEARCH_SETTINGS))
    permission_settings: dict[str, bool] = field(default_factory=lambda: copy.deepcopy(DEFAULT_PERMISSION_SETTINGS))
    daily_settings: dict[str, str] = field(default_factory=lambda: copy.deepcopy(DEFAULT_DAILY_SETTINGS))

    _file_missing_keys: set[str] = field(default_factory=set, repr=False)
    _corrupt_config_file: bool = field(default=False, repr=False)

    @classmethod
    def load(
        cls,
        config_path: Path | None = None,
        *,
        env_path: Path | None = None,
        data_dir: Path | None = None,
        backups_dir: Path | None = None,
        logs_dir: Path | None = None,
        create_if_missing: bool = True,
    ) -> "Config":
        """Loads configuration from config.json (migrating legacy .env only if needed)."""
        if config_path is not None:
            target_cfg = Path(config_path)
        elif env_path is not None:
            target_cfg = Path(env_path).with_name("config.json")
        else:
            target_cfg = CONFIG_PATH

        target_env = Path(env_path) if env_path is not None else target_cfg.with_name(".env")

        target_data = Path(data_dir) if data_dir is not None else DATA_DIR
        target_backups = Path(backups_dir) if backups_dir is not None else BACKUPS_DIR
        target_logs = Path(logs_dir) if logs_dir is not None else LOGS_DIR
        target_data.mkdir(parents=True, exist_ok=True)
        target_backups.mkdir(parents=True, exist_ok=True)
        target_logs.mkdir(parents=True, exist_ok=True)

        raw: dict[str, Any] = {}
        corrupt = False
        file_missing: set[str] = set()

        with _CONFIG_IO_LOCK:
            if target_cfg.exists():
                try:
                    loaded = json.loads(target_cfg.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        raw = loaded
                    else:
                        corrupt = True
                except (json.JSONDecodeError, OSError):
                    corrupt = True
            else:
                legacy = _parse_legacy_env(target_env)
                skeleton = copy.deepcopy(DEFAULT_CONFIG_VALUES)
                skeleton.update(legacy)
                if create_if_missing:
                    _atomic_write_json(target_cfg, skeleton)
                    raw = skeleton
                elif legacy:
                    raw = skeleton
                else:
                    file_missing.update(DEFAULT_CONFIG_VALUES.keys())

        if corrupt:
            file_missing.update(DEFAULT_CONFIG_VALUES.keys())

        for req_key in (
            "openrouter_api_key",
            "obsidian_vault_path",
            "openrouter_model",
            "openrouter_fallback_model",
            "flask_host",
            "flask_port",
            "ai_max_tokens",
            "ai_temperature",
            "embeddings_backend",
            "automations",
            "search_settings",
            "permission_settings",
            "daily_settings",
        ):
            if req_key not in raw:
                file_missing.add(req_key)

        port, port_ok = _parse_int(raw.get("flask_port"), 5000, 1, 65535)
        if not port_ok and "flask_port" in raw:
            file_missing.add("flask_port")

        max_tokens, tokens_ok = _parse_int(raw.get("ai_max_tokens"), 2048, 256, 32768)
        if not tokens_ok and "ai_max_tokens" in raw:
            file_missing.add("ai_max_tokens")

        temperature, temp_ok = _parse_float(raw.get("ai_temperature"), 0.3, 0.0, 1.5)
        if not temp_ok and "ai_temperature" in raw:
            file_missing.add("ai_temperature")

        allow_non_local = _parse_bool(raw.get("allow_non_local_bind"), False)
        raw_host = str(raw.get("flask_host") or "").strip()
        if not raw_host:
            host = "127.0.0.1"
            file_missing.add("flask_host")
        elif raw_host not in {"127.0.0.1", "localhost", "::1"} and not allow_non_local:
            host = "127.0.0.1"
        else:
            host = raw_host

        model = str(raw.get("openrouter_model") or "").strip()
        if not model:
            model = "auto"
            file_missing.add("openrouter_model")

        fallback = str(raw.get("openrouter_fallback_model") or "").strip()
        if not fallback:
            fallback = DEFAULT_CONFIG_VALUES["openrouter_fallback_model"]
            file_missing.add("openrouter_fallback_model")

        emb_backend = str(raw.get("embeddings_backend") or "").strip()
        if emb_backend not in {"auto", "local_hash", "sentence_transformers"}:
            emb_backend = "auto"
            file_missing.add("embeddings_backend")

        automations, auto_ok = _merge_section(DEFAULT_AUTOMATIONS, raw.get("automations"))
        if not auto_ok:
            file_missing.add("automations")

        search_settings, search_ok = _merge_section(DEFAULT_SEARCH_SETTINGS, raw.get("search_settings"))
        if not search_ok:
            file_missing.add("search_settings")

        permission_settings, perm_ok = _merge_section(DEFAULT_PERMISSION_SETTINGS, raw.get("permission_settings"))
        if not perm_ok:
            file_missing.add("permission_settings")

        daily_settings, daily_ok = _merge_section(DEFAULT_DAILY_SETTINGS, raw.get("daily_settings"))
        if not daily_ok:
            file_missing.add("daily_settings")

        return cls(
            config_path=target_cfg,
            env_path=target_env,
            data_dir=target_data,
            logs_dir=target_logs,
            backups_dir=target_backups,
            db_path=target_data / "index.db",
            openrouter_api_key=str(raw.get("openrouter_api_key") or "").strip(),
            openrouter_model=model,
            openrouter_fallback_model=fallback,
            obsidian_vault_path=str(raw.get("obsidian_vault_path") or "").strip(),
            flask_host=host,
            flask_port=port,
            flask_debug=_parse_bool(raw.get("flask_debug"), False),
            allow_non_local_bind=allow_non_local,
            ai_max_tokens=max_tokens,
            ai_temperature=temperature,
            embeddings_backend=emb_backend,
            automations=automations,
            search_settings=search_settings,
            permission_settings=permission_settings,
            daily_settings=daily_settings,
            _file_missing_keys=file_missing,
            _corrupt_config_file=corrupt,
        )

    @classmethod
    def from_env(
        cls,
        env_path: Path | None = None,
        *,
        config_path: Path | None = None,
        data_dir: Path | None = None,
        backups_dir: Path | None = None,
        logs_dir: Path | None = None,
    ) -> "Config":
        """Backwards-compatible alias delegating to Config.load()."""
        return cls.load(
            config_path=config_path,
            env_path=env_path,
            data_dir=data_dir,
            backups_dir=backups_dir,
            logs_dir=logs_dir,
        )

    def has_api_key(self) -> bool:
        return bool(self.openrouter_api_key and len(self.openrouter_api_key.strip()) >= 10)

    def masked_api_key(self) -> str:
        """Returns a safe masked preview without revealing the actual secret."""
        key = self.openrouter_api_key.strip()
        if not key:
            return ""
        if len(key) <= 12:
            return "****"
        return f"{key[:9]}...{key[-4:]}"

    def vault_is_configured(self) -> bool:
        if not self.obsidian_vault_path:
            return False
        p = Path(self.obsidian_vault_path)
        return p.exists() and p.is_dir()

    def missing_fields(self) -> list[dict[str, str]]:
        """Detects any missing or invalid configurable settings in config.json."""
        issues: list[dict[str, str]] = []
        seen: set[str] = set()

        def add_issue(key: str, reason: str) -> None:
            if key in seen:
                return
            seen.add(key)
            issues.append(
                {
                    "key": key,
                    "label": _FIELD_LABELS.get(key, key),
                    "reason": reason,
                }
            )

        if not self.obsidian_vault_path:
            add_issue("obsidian_vault_path", "No hay ninguna ruta de bóveda configurada.")
        elif not self.vault_is_configured():
            add_issue(
                "obsidian_vault_path",
                f"La carpeta configurada no existe en este equipo: {self.obsidian_vault_path}",
            )

        if not self.has_api_key():
            add_issue("openrouter_api_key", "Falta la API Key de OpenRouter o es demasiado corta.")

        for key in sorted(self._file_missing_keys):
            if key in {"obsidian_vault_path", "openrouter_api_key"}:
                continue
            add_issue(key, "Falta o tiene un valor inválido en config.json.")

        return issues

    def needs_setup(self) -> bool:
        return bool(self.missing_fields())

    def to_json_dict(self) -> dict[str, Any]:
        """Serializes the complete configuration payload written to config.json."""
        return {
            "openrouter_api_key": self.openrouter_api_key,
            "obsidian_vault_path": self.obsidian_vault_path,
            "openrouter_model": self.openrouter_model,
            "openrouter_fallback_model": self.openrouter_fallback_model,
            "flask_host": self.flask_host,
            "flask_port": self.flask_port,
            "flask_debug": self.flask_debug,
            "allow_non_local_bind": self.allow_non_local_bind,
            "ai_max_tokens": self.ai_max_tokens,
            "ai_temperature": self.ai_temperature,
            "embeddings_backend": self.embeddings_backend,
            "automations": copy.deepcopy(self.automations),
            "search_settings": copy.deepcopy(self.search_settings),
            "permission_settings": copy.deepcopy(self.permission_settings),
            "daily_settings": copy.deepcopy(self.daily_settings),
        }

    def public_dict(self) -> dict[str, Any]:
        """Returns non-sensitive configuration for frontend display."""
        missing = self.missing_fields()
        return {
            "obsidian_vault_path": self.obsidian_vault_path,
            "vault_configured": self.vault_is_configured(),
            "openrouter_configured": self.has_api_key(),
            "openrouter_key_masked": self.masked_api_key(),
            "openrouter_model": self.openrouter_model,
            "openrouter_fallback_model": self.openrouter_fallback_model,
            "flask_host": self.flask_host,
            "flask_port": self.flask_port,
            "flask_debug": self.flask_debug,
            "ai_max_tokens": self.ai_max_tokens,
            "ai_temperature": self.ai_temperature,
            "embeddings_backend": self.embeddings_backend,
            "automations": copy.deepcopy(self.automations),
            "search_settings": copy.deepcopy(self.search_settings),
            "permission_settings": copy.deepcopy(self.permission_settings),
            "daily_settings": copy.deepcopy(self.daily_settings),
            "config_file": self.config_path.name,
            "needs_setup": bool(missing),
            "missing_fields": missing,
        }

    def save_updates(self, updates: dict[str, Any]) -> None:
        """Persists configuration values atomically to config.json and refreshes runtime attributes."""
        normalized: dict[str, Any] = {}
        for k, v in updates.items():
            mapped = _LEGACY_ENV_KEY_MAP.get(k, k)
            normalized[mapped] = v

        with _CONFIG_IO_LOCK:
            if "openrouter_api_key" in normalized:
                self.openrouter_api_key = str(normalized["openrouter_api_key"] or "").strip()
            if "obsidian_vault_path" in normalized:
                self.obsidian_vault_path = str(normalized["obsidian_vault_path"] or "").strip()
            if "openrouter_model" in normalized and str(normalized["openrouter_model"] or "").strip():
                self.openrouter_model = str(normalized["openrouter_model"]).strip()
            if "openrouter_fallback_model" in normalized and str(normalized["openrouter_fallback_model"] or "").strip():
                self.openrouter_fallback_model = str(normalized["openrouter_fallback_model"]).strip()
            if "allow_non_local_bind" in normalized:
                self.allow_non_local_bind = _parse_bool(normalized["allow_non_local_bind"], self.allow_non_local_bind)
            if "flask_host" in normalized:
                candidate_host = str(normalized["flask_host"] or "").strip() or "127.0.0.1"
                if candidate_host in {"127.0.0.1", "localhost", "::1"} or self.allow_non_local_bind:
                    self.flask_host = candidate_host
                else:
                    self.flask_host = "127.0.0.1"
            if "flask_port" in normalized:
                port_val, ok = _parse_int(normalized["flask_port"], self.flask_port, 1, 65535)
                if ok:
                    self.flask_port = port_val
            if "flask_debug" in normalized:
                self.flask_debug = _parse_bool(normalized["flask_debug"], self.flask_debug)
            if "ai_max_tokens" in normalized:
                tok_val, ok = _parse_int(normalized["ai_max_tokens"], self.ai_max_tokens, 256, 32768)
                if ok:
                    self.ai_max_tokens = tok_val
            if "ai_temperature" in normalized:
                temp_val, ok = _parse_float(normalized["ai_temperature"], self.ai_temperature, 0.0, 1.5)
                if ok:
                    self.ai_temperature = temp_val
            if "embeddings_backend" in normalized:
                backend = str(normalized["embeddings_backend"] or "").strip()
                if backend in {"auto", "local_hash", "sentence_transformers"}:
                    self.embeddings_backend = backend

            if isinstance(normalized.get("automations"), dict):
                merged = copy.deepcopy(self.automations)
                for k, dv in DEFAULT_AUTOMATIONS.items():
                    if k in normalized["automations"]:
                        merged[k] = _parse_bool(normalized["automations"][k], dv)
                self.automations = merged

            if isinstance(normalized.get("search_settings"), dict):
                merged_s, _ = _merge_section(self.search_settings, normalized["search_settings"])
                self.search_settings = merged_s

            if isinstance(normalized.get("permission_settings"), dict):
                merged_p, _ = _merge_section(self.permission_settings, normalized["permission_settings"])
                self.permission_settings = merged_p

            if isinstance(normalized.get("daily_settings"), dict):
                merged_d, _ = _merge_section(self.daily_settings, normalized["daily_settings"])
                self.daily_settings = merged_d

            self._file_missing_keys.clear()
            self._corrupt_config_file = False
            _atomic_write_json(self.config_path, self.to_json_dict())

    def save_env_updates(self, updates: dict[str, Any]) -> None:
        """Backwards-compatible alias delegating to save_updates()."""
        self.save_updates(updates)
