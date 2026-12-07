"""Central system Orchestrator connecting vault, SQLite index, AI, tools, modules, and automations."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from ai.context_manager import ContextManager
from ai.model_manager import ModelManager
from ai.openrouter import OpenRouterClient
from automation.maintenance import MaintenanceRunner
from automation.scheduler import AutomationScheduler
from automation.watcher import VaultWatcher
from automation.weekly_review import WeeklyReviewGenerator
from config import Config, setup_logging
from core.agent import SecondBrainAgent
from core.jobs import BackgroundJobManager
from core.permissions import PermissionManager
from core.tool_registry import ToolRegistry
from memory.connections import ConnectionEngine
from memory.database import Database
from memory.embeddings import LocalEmbeddingEngine
from memory.indexer import VaultIndexer
from memory.retrieval import RetrievalEngine
from memory.search import SearchEngine
from memory.vault_manager import VaultManager
from modules.analytics import AnalyticsModule
from modules.canvas import CanvasModule
from modules.compiler import CompilerAndIdeasModule
from modules.daily import DailyBrainModule
from modules.ingestion import IngestionEngine
from modules.knowledge import KnowledgeModule
from modules.projects import ProjectBrainModule
from modules.study import StudyAssistantModule
from modules.web_research import WebResearchModule

logger = logging.getLogger("second_brain.orchestrator")


class Orchestrator:
    """Unified application container for SECOND BRAIN AI."""

    def __init__(self, config: Config | None = None, *, start_background: bool = True) -> None:
        self.config = config or Config.load()
        setup_logging(self.config.logs_dir)

        self.db = Database(self.config.db_path)
        self._sync_config_sections_to_db()
        self.vault = VaultManager(
            self.config.obsidian_vault_path if self.config.vault_is_configured() else None,
            self.config.backups_dir,
        )
        self.indexer = VaultIndexer(self.vault, self.db)
        self.embeddings = LocalEmbeddingEngine(self.db, backend=self.config.embeddings_backend)
        self.indexer.on_change = self.embeddings.invalidate_cache
        self.search_engine = SearchEngine(self.db, self.embeddings)
        self.retrieval = RetrievalEngine(self.db, self.embeddings)
        self.connections = ConnectionEngine(self.db, self.vault, self.embeddings)

        self.openrouter = OpenRouterClient(self.config, self.db)
        self.model_manager = ModelManager(self.config, self.openrouter)
        self.context_manager = ContextManager(self.db)
        self.permissions = PermissionManager(self.db, self.vault)

        self.knowledge = KnowledgeModule(
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            connections=self.connections,
            permissions=self.permissions,
        )
        self.ingestion = IngestionEngine(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            search_engine=self.search_engine,
            openrouter=self.openrouter,
            model_manager=self.model_manager,
        )
        self.web_research = WebResearchModule(self.ingestion)
        self.canvas = CanvasModule(
            db=self.db,
            vault=self.vault,
            search_engine=self.search_engine,
            connections=self.connections,
            openrouter=self.openrouter,
            config=self.config,
        )
        self.daily = DailyBrainModule(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            openrouter=self.openrouter,
        )
        self.projects = ProjectBrainModule(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            search_engine=self.search_engine,
            openrouter=self.openrouter,
        )
        self.study = StudyAssistantModule(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            retrieval=self.retrieval,
            openrouter=self.openrouter,
        )
        self.compiler = CompilerAndIdeasModule(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            search_engine=self.search_engine,
            openrouter=self.openrouter,
        )
        self.analytics = AnalyticsModule(self.db, self.connections)
        self.weekly_review = WeeklyReviewGenerator(
            config=self.config,
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            connections=self.connections,
            projects=self.projects,
            openrouter=self.openrouter,
        )
        self.maintenance = MaintenanceRunner(self.db, self.config.backups_dir)

        self.tool_registry = ToolRegistry(
            db=self.db,
            vault=self.vault,
            indexer=self.indexer,
            search_engine=self.search_engine,
            connections=self.connections,
            context_manager=self.context_manager,
            permissions=self.permissions,
            daily_handler=lambda args: self.daily.create_or_get_daily_note(args.get("date")),
            canvas_handler=lambda args: self.canvas.generate_canvas(
                topic=str(args.get("topic") or "Mapa"),
                target_path=str(args.get("path") or ""),
            ),
            web_search_handler=lambda args: {
                "results": self.web_research.search_web(
                    str(args["query"]),
                    max_results=max(1, min(8, int(args.get("max_results", 5)))),
                )
            },
            web_research_handler=lambda args: self.web_research.research_and_save(
                str(args["query"]),
                max_sources=max(1, min(5, int(args.get("max_sources", 3)))),
            ),
        )
        self.agent = SecondBrainAgent(
            config=self.config,
            db=self.db,
            openrouter=self.openrouter,
            model_manager=self.model_manager,
            context_manager=self.context_manager,
            retrieval=self.retrieval,
            tool_registry=self.tool_registry,
            permissions=self.permissions,
        )
        self.jobs = BackgroundJobManager(
            self.db,
            cancel_chat_cb=self.agent.cancel_request,
        )

        self.watcher = VaultWatcher(
            self.vault,
            on_upsert=self._on_watcher_upsert,
            on_delete=self._on_watcher_delete,
        )
        self.scheduler = AutomationScheduler(
            db=self.db,
            indexer=self.indexer,
            connections=self.connections,
            daily=self.daily,
            weekly=self.weekly_review,
            analytics=self.analytics,
            maintenance=self.maintenance,
            watcher=self.watcher,
        )

        if self.vault.is_configured():
            self.indexer.sync_incremental()
            if start_background:
                self.scheduler.start()
                threading.Thread(
                    target=lambda: self.embeddings.sync_chunk_embeddings(limit=500),
                    name="second-brain-embed-warmup",
                    daemon=True,
                ).start()

    def _on_watcher_upsert(self, rel_path: str) -> None:
        self.indexer.index_single_file(rel_path)
        self.db.log_automation(
            job_name="watcher_upsert",
            trigger_type="watchdog",
            status="ok",
            summary=f"Índice actualizado automáticamente para {rel_path}",
        )

    def _on_watcher_delete(self, rel_path: str) -> None:
        self.indexer.remove_single_file(rel_path)
        self.db.log_automation(
            job_name="watcher_delete",
            trigger_type="watchdog",
            status="ok",
            summary=f"Nota eliminada del índice: {rel_path}",
        )

    def _sync_config_sections_to_db(self) -> None:
        """Applies portable JSON config sections to SQLite settings store."""
        if isinstance(self.config.automations, dict) and self.config.automations:
            self.db.set_setting("automations", dict(self.config.automations))
        if isinstance(self.config.search_settings, dict) and self.config.search_settings:
            self.db.set_setting("search", dict(self.config.search_settings))
        if isinstance(self.config.permission_settings, dict) and self.config.permission_settings:
            self.db.set_setting("permissions", dict(self.config.permission_settings))
        if isinstance(self.config.daily_settings, dict) and self.config.daily_settings:
            self.db.set_setting("daily_template", dict(self.config.daily_settings))

    def configure_system(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Updates portable config.json fields, SQLite settings, vault path, and models."""
        updates: dict[str, Any] = {}
        vault_changed = False
        prev_host = self.config.flask_host
        prev_port = self.config.flask_port

        if "obsidian_vault_path" in payload:
            raw_vault = str(payload["obsidian_vault_path"] or "").strip()
            if raw_vault:
                candidate = Path(raw_vault).expanduser().resolve()
                if payload.get("create_vault_dir") and not candidate.exists():
                    candidate.mkdir(parents=True, exist_ok=True)
                resolved = self.vault.set_vault_path(str(candidate))
                updates["obsidian_vault_path"] = str(resolved)
                vault_changed = True
            elif payload.get("allow_empty_vault"):
                updates["obsidian_vault_path"] = ""

        if "openrouter_api_key" in payload:
            raw_key = str(payload["openrouter_api_key"] or "").strip()
            if raw_key and "..." not in raw_key and not raw_key.startswith("****"):
                updates["openrouter_api_key"] = raw_key

        if "openrouter_model" in payload and str(payload["openrouter_model"] or "").strip():
            updates["openrouter_model"] = str(payload["openrouter_model"]).strip()

        if "openrouter_fallback_model" in payload and str(payload["openrouter_fallback_model"] or "").strip():
            updates["openrouter_fallback_model"] = str(payload["openrouter_fallback_model"]).strip()

        if "flask_host" in payload and str(payload["flask_host"] or "").strip():
            updates["flask_host"] = str(payload["flask_host"]).strip()
        if "flask_port" in payload and str(payload["flask_port"] or "").strip():
            updates["flask_port"] = int(payload["flask_port"])
        if "flask_debug" in payload:
            updates["flask_debug"] = bool(payload["flask_debug"])

        if "ai_max_tokens" in payload and str(payload["ai_max_tokens"] or "").strip():
            updates["ai_max_tokens"] = int(payload["ai_max_tokens"])
        if "ai_temperature" in payload and str(payload["ai_temperature"] or "").strip():
            updates["ai_temperature"] = float(payload["ai_temperature"])
        if "embeddings_backend" in payload and str(payload["embeddings_backend"] or "").strip():
            backend = str(payload["embeddings_backend"]).strip()
            updates["embeddings_backend"] = backend
            self.embeddings.backend_pref = backend

        if isinstance(payload.get("search_settings"), dict):
            current = self.db.get_setting("search", {}) or {}
            current.update(payload["search_settings"])
            self.db.set_setting("search", current)
            updates["search_settings"] = current

        if isinstance(payload.get("permission_settings"), dict):
            current = self.db.get_setting("permissions", {}) or {}
            current.update(payload["permission_settings"])
            self.db.set_setting("permissions", current)
            updates["permission_settings"] = current

        if isinstance(payload.get("daily_settings"), dict):
            current = self.db.get_setting("daily_template", {}) or {}
            current.update(payload["daily_settings"])
            self.db.set_setting("daily_template", current)
            updates["daily_settings"] = current

        if isinstance(payload.get("automations"), dict):
            auto_updated = self.scheduler.update_toggles(payload["automations"])
            updates["automations"] = auto_updated

        if updates:
            self.config.save_updates(updates)

        index_stats = None
        if vault_changed or payload.get("run_index"):
            if self.vault.is_configured():
                index_stats = self.indexer.sync_incremental().to_dict()
                if self.scheduler.get_toggles().get("auto_index_on_change", True):
                    self.watcher.start()

        restart_required = (
            self.config.flask_host != prev_host or self.config.flask_port != prev_port
        )
        return {
            "ok": True,
            "config": self.config.public_dict(),
            "index_stats": index_stats,
            "restart_required": restart_required,
        }

    def shutdown(self) -> None:
        self.jobs.shutdown()
        self.scheduler.stop()
        self.openrouter.close()
        self.db.close_all()
