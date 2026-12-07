"""Flask JSON REST API blueprint for SECOND BRAIN AI."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from flask import Blueprint, current_app, jsonify, request

from ai.openrouter import OpenRouterError
from core.orchestrator import Orchestrator
from core.tool_registry import ToolValidationError
from memory.vault_manager import VaultNotConfiguredError, VaultSecurityError

logger = logging.getLogger("second_brain.api")

api_bp = Blueprint("api", __name__, url_prefix="/api")


def _orch() -> Orchestrator:
    return current_app.config["ORCHESTRATOR"]


def _json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@api_bp.errorhandler(VaultSecurityError)
def handle_security_error(exc: VaultSecurityError):
    return jsonify({"ok": False, "error": str(exc), "code": "security_blocked"}), 403


@api_bp.errorhandler(VaultNotConfiguredError)
def handle_vault_not_configured(exc: VaultNotConfiguredError):
    return jsonify({"ok": False, "error": str(exc), "code": "vault_not_configured"}), 400


@api_bp.errorhandler(FileNotFoundError)
def handle_not_found(exc: FileNotFoundError):
    return jsonify({"ok": False, "error": str(exc), "code": "not_found"}), 404


@api_bp.errorhandler(ValueError)
def handle_value_error(exc: ValueError):
    return jsonify({"ok": False, "error": str(exc), "code": "validation_error"}), 400


@api_bp.get("/health")
def health():
    orch = _orch()
    return jsonify(
        {
            "ok": True,
            "app": "SECOND BRAIN AI",
            "vault_configured": orch.config.vault_is_configured(),
            "openrouter_configured": orch.config.has_api_key(),
            "embeddings_backend": orch.embeddings.active_backend,
        }
    )


@api_bp.get("/status")
def lightweight_status():
    """Ultra-fast status payload for top navigation without running full analytics."""
    orch = _orch()
    with orch.db.connection() as conn:
        row = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM notes) AS total_notes,
                (SELECT COUNT(*) FROM pending_confirmations WHERE status = 'pending') AS pending_confirmations
            """
        ).fetchone()
    return jsonify(
        {
            "ok": True,
            "config": orch.config.public_dict(),
            "total_notes": int(row["total_notes"]),
            "pending_confirmations": int(row["pending_confirmations"]),
            "revision": orch.indexer.revision,
            "jobs": orch.jobs.get_resume_summary(),
        }
    )


@api_bp.get("/config")
def get_config():
    orch = _orch()
    return jsonify(
        {
            "ok": True,
            "config": orch.config.public_dict(),
            "search_settings": orch.db.get_setting("search", {}),
            "permission_settings": orch.db.get_setting("permissions", {}),
            "daily_settings": orch.db.get_setting("daily_template", {}),
            "obsidian_meta": orch.vault.get_obsidian_metadata() if orch.vault.is_configured() else {},
        }
    )


@api_bp.post("/config")
def update_config():
    orch = _orch()
    data = _json_body()
    res = orch.configure_system(data)
    return jsonify(res)


@api_bp.post("/setup/check-path")
def check_vault_path():
    from pathlib import Path

    data = _json_body()
    raw = str(data.get("obsidian_vault_path") or "").strip()
    if not raw:
        return jsonify({"ok": True, "valid": False, "exists": False, "has_obsidian": False, "message": "Introduce una ruta de carpeta."})
    try:
        p = Path(raw).expanduser().resolve()
        exists = p.exists()
        is_dir = p.is_dir()
        has_obs = is_dir and (p / ".obsidian").is_dir()
        return jsonify(
            {
                "ok": True,
                "resolved_path": str(p),
                "valid": is_dir,
                "exists": exists,
                "has_obsidian": has_obs,
                "message": (
                    "Bóveda Obsidian detectada"
                    if has_obs
                    else ("Carpeta existente (se puede usar como bóveda)" if is_dir else "La carpeta no existe en este ordenador")
                ),
            }
        )
    except OSError as exc:
        return jsonify({"ok": True, "valid": False, "exists": False, "has_obsidian": False, "message": f"Ruta no válida: {exc}"})


@api_bp.post("/setup/test-connection")
def test_connection():
    orch = _orch()
    data = _json_body()
    # Allow temporarily testing an input key or testing currently configured key
    if data.get("openrouter_api_key"):
        raw = str(data["openrouter_api_key"]).strip()
        if raw and "..." not in raw and not raw.startswith("****"):
            orch.configure_system({"openrouter_api_key": raw})
    try:
        info = orch.openrouter.check_connection()
        return jsonify({"ok": True, **info})
    except OpenRouterError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": exc.code}), 400


@api_bp.post("/setup/init-structure")
def init_vault_structure():
    orch = _orch()
    created = orch.vault.create_recommended_structure()
    stats = orch.indexer.sync_incremental().to_dict()
    return jsonify({"ok": True, "created_folders": created, "index_stats": stats})


@api_bp.get("/models")
def list_models():
    orch = _orch()
    force = request.args.get("refresh", "0") == "1"
    return jsonify({"ok": True, **orch.model_manager.get_models(force_refresh=force)})


@api_bp.get("/dashboard")
def get_dashboard():
    orch = _orch()
    analytics = orch.analytics.get_dashboard_and_analytics()
    projects = orch.projects.list_projects(status_filter="active")[:6]
    inbox_data = orch.knowledge.list_inbox_and_drafts()
    suggestions = orch.connections.list_suggestions(status="pending", limit=6)
    confirmations = orch.permissions.list_confirmations(status="pending")
    with orch.db.connection() as conn:
        pending_tasks = [
            dict(r)
            for r in conn.execute(
                """
                SELECT t.path, t.line_number, t.text, t.due_date, n.title AS note_title
                FROM tasks t JOIN notes n ON n.id = t.note_id
                WHERE t.completed = 0
                ORDER BY n.updated_at DESC, t.line_number ASC LIMIT 10
                """
            ).fetchall()
        ]
    return jsonify(
        {
            "ok": True,
            "config": orch.config.public_dict(),
            "analytics": analytics,
            "active_projects": projects,
            "pending_tasks": pending_tasks,
            "inbox": inbox_data["inbox"][:8],
            "drafts": inbox_data["drafts"][:8],
            "suggestions": suggestions,
            "pending_confirmations": confirmations,
        }
    )


@api_bp.post("/index/sync")
def sync_index():
    orch = _orch()
    stats = orch.indexer.sync_incremental().to_dict()
    return jsonify({"ok": True, "stats": stats})


@api_bp.post("/index/rebuild")
def rebuild_index():
    orch = _orch()
    stats = orch.indexer.rebuild_index().to_dict()
    return jsonify({"ok": True, "stats": stats})


@api_bp.get("/search")
def search_notes():
    orch = _orch()
    q = request.args.get("q", "")
    tag = request.args.get("tag", "")
    folder = request.args.get("folder", "")
    category = request.args.get("category", "")
    prop_k = request.args.get("property_key", "")
    prop_v = request.args.get("property_value", "")
    use_semantic = request.args.get("semantic", "1") != "0"
    limit = max(1, min(60, int(request.args.get("limit", "25"))))
    results = orch.search_engine.search(
        query=q,
        tag=tag,
        folder=folder,
        category=category,
        property_key=prop_k,
        property_value=prop_v,
        use_semantic=use_semantic,
        limit=limit,
    )
    return jsonify({"ok": True, "count": len(results), "results": results})


@api_bp.get("/notes")
def list_notes():
    orch = _orch()
    folder = request.args.get("folder", "")
    category = request.args.get("category", "")
    limit = max(1, min(300, int(request.args.get("limit", "200"))))
    notes = orch.knowledge.list_notes(folder=folder, category=category, limit=limit)
    return jsonify({"ok": True, "notes": notes})


@api_bp.get("/notes/folders")
def list_folders():
    orch = _orch()
    return jsonify({"ok": True, "folders": orch.knowledge.get_folder_tree()})


@api_bp.get("/notes/detail")
def read_note_detail():
    orch = _orch()
    rel_path = request.args.get("path", "")
    detail = orch.knowledge.read_note_detail(rel_path)
    return jsonify({"ok": True, "note": detail})


@api_bp.post("/notes")
def save_note():
    orch = _orch()
    data = _json_body()
    path = str(data.get("path") or "").strip()
    content = str(data.get("content") or "")
    overwrite = bool(data.get("overwrite", False))
    if not path:
        raise ValueError("La ruta de la nota es obligatoria.")
    try:
        res = orch.knowledge.save_note(path, content, overwrite=overwrite)
        return jsonify(res)
    except FileExistsError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": "file_exists"}), 409


@api_bp.delete("/notes")
def delete_note():
    orch = _orch()
    body = _json_body()
    rel_path = request.args.get("path", "") or str(body.get("path", ""))
    delete_asset = (
        request.args.get("delete_asset", "0") == "1"
        or bool(body.get("delete_asset", False))
    )
    if not rel_path:
        raise ValueError("Debes indicar la ruta de la nota a eliminar.")
    return jsonify(orch.knowledge.delete_note(rel_path, delete_asset=delete_asset))


@api_bp.get("/inbox")
def get_inbox():
    orch = _orch()
    return jsonify({"ok": True, **orch.knowledge.list_inbox_and_drafts()})


def _parse_ingest_request(orch: Orchestrator) -> tuple[str, dict[str, Any]]:
    """Parses file/text/url ingest inputs from either multipart upload or JSON body."""
    if request.content_type and "multipart/form-data" in request.content_type:
        uploaded = request.files.get("file")
        title_hint = request.form.get("title", "")
        url_val = request.form.get("url", "")
        raw_text = request.form.get("text", "")
        use_ai = request.form.get("use_ai", "true").lower() == "true"
        save_raw = request.form.get("save_raw", "false").lower() == "true"
        save_draft = request.form.get("save_as_draft", "false").lower() == "true"
        req_model = (request.form.get("model") or "").strip() or None
        if uploaded and uploaded.filename:
            raw_bytes = uploaded.read()
            return (
                "file",
                {
                    "filename": uploaded.filename,
                    "raw_bytes": raw_bytes,
                    "user_notes": raw_text,
                    "title_hint": title_hint,
                    "save_raw_capture": save_raw,
                    "save_as_draft": save_draft,
                    "use_ai": use_ai,
                    "model": req_model,
                },
            )
        if raw_text.strip() or url_val.strip():
            return (
                "content",
                {
                    "title_hint": title_hint,
                    "raw_text": raw_text,
                    "url": url_val,
                    "existing_source_path": "",
                    "save_raw_capture": save_raw,
                    "save_as_draft": save_draft,
                    "use_ai": use_ai,
                    "model": req_model,
                },
            )
        raise ValueError("No se recibió ningún archivo, texto o URL válido.")

    data = _json_body()
    existing_path = str(data.get("existing_path") or "").strip()
    raw_text = str(data.get("text") or "")
    url_val = str(data.get("url") or "")
    if existing_path and not raw_text.strip():
        raw_text = orch.vault.read_raw(existing_path)
    if not existing_path and not raw_text.strip() and not url_val.strip():
        raise ValueError("No se recibió ningún archivo, texto o URL válido.")
    return (
        "content",
        {
            "title_hint": str(data.get("title") or ""),
            "raw_text": raw_text,
            "url": url_val,
            "existing_source_path": existing_path,
            "save_raw_capture": bool(data.get("save_raw", False)) and not bool(existing_path),
            "save_as_draft": bool(data.get("save_as_draft", False)),
            "use_ai": bool(data.get("use_ai", True)),
            "model": str(data.get("model") or "").strip() or None,
        },
    )


@api_bp.post("/inbox/ingest")
def ingest_knowledge():
    orch = _orch()
    mode, kwargs = _parse_ingest_request(orch)
    if mode == "file":
        return jsonify(orch.ingestion.ingest_uploaded_file(**kwargs))
    return jsonify(orch.ingestion.ingest_content(**kwargs))


@api_bp.post("/web/search")
def web_search():
    orch = _orch()
    data = _json_body()
    query = str(data.get("query") or "").strip()
    max_results = max(1, min(10, int(data.get("max_results", 6))))
    results = orch.web_research.search_web(query, max_results=max_results)
    return jsonify({"ok": True, "query": query, "results": results})


@api_bp.post("/web/research")
def web_research_and_save():
    orch = _orch()
    data = _json_body()
    query = str(data.get("query") or "").strip()
    max_sources = max(1, min(5, int(data.get("max_sources", 4))))
    req_model = str(data.get("model") or "").strip() or None
    res = orch.web_research.research_and_save(query, max_sources=max_sources, save_to_vault=True, model=req_model)
    return jsonify(res)


@api_bp.post("/vault/cleanup")
def cleanup_vault():
    orch = _orch()
    return jsonify(orch.knowledge.clean_and_organize_vault())


@api_bp.post("/voice/transcribe")
def transcribe_voice():
    """Transcribes uploaded PCM WAV audio into text using SpeechRecognition."""
    from io import BytesIO
    import speech_recognition as sr

    audio_file = request.files.get("audio")
    if not audio_file:
        raise ValueError("No se recibió ningún archivo de audio.")

    raw_bytes = audio_file.read()
    if len(raw_bytes) < 100:
        raise ValueError("La grabación de audio está vacía o es demasiado corta.")

    lang = str(request.form.get("language") or "es-ES").strip()
    recognizer = sr.Recognizer()
    try:
        with sr.AudioFile(BytesIO(raw_bytes)) as source:
            audio_data = recognizer.record(source)
        text = recognizer.recognize_google(audio_data, language=lang)
        return jsonify({"ok": True, "text": text, "language": lang, "engine": "google-speech"})
    except sr.UnknownValueError:
        return jsonify({"ok": True, "text": "", "language": lang, "warning": "No se detectó voz comprensible."})
    except sr.RequestError as exc:
        return jsonify({"ok": False, "error": f"Servicio de transcripción no disponible: {exc}"}), 503
    except Exception as exc:
        raise ValueError(f"Audio no válido para transcripción (se espera WAV PCM): {exc}") from exc


@api_bp.post("/inbox/approve")
def approve_draft():
    orch = _orch()
    data = _json_body()
    draft_path = str(data.get("draft_path") or "").strip()
    target_folder = str(data.get("target_folder") or "Notas/Conceptos").strip()
    if not draft_path:
        raise ValueError("Debes indicar 'draft_path'.")
    try:
        return jsonify(orch.knowledge.approve_draft(draft_path, target_folder))
    except FileExistsError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": "file_exists"}), 409


@api_bp.get("/conversations")
def list_conversations():
    orch = _orch()
    return jsonify({"ok": True, "conversations": orch.context_manager.list_conversations()})


@api_bp.post("/conversations")
def create_conversation():
    orch = _orch()
    data = _json_body()
    conv = orch.context_manager.create_conversation(
        title=str(data.get("title") or "Nueva conversación"),
        mode=str(data.get("mode") or "agent"),
        model=str(data.get("model") or orch.config.openrouter_model),
    )
    return jsonify({"ok": True, "conversation": conv})


@api_bp.get("/conversations/<conv_id>")
def get_conversation(conv_id: str):
    orch = _orch()
    conv = orch.context_manager.get_conversation(conv_id)
    if not conv:
        return jsonify({"ok": False, "error": "Conversación no encontrada."}), 404
    return jsonify({"ok": True, "conversation": conv})


@api_bp.delete("/conversations/<conv_id>")
def delete_conversation(conv_id: str):
    orch = _orch()
    deleted = orch.context_manager.delete_conversation(conv_id)
    return jsonify({"ok": deleted})


@api_bp.post("/chat")
def chat():
    orch = _orch()
    data = _json_body()
    message = str(data.get("message") or "").strip()
    if not message:
        raise ValueError("El mensaje no puede estar vacío.")
    result = orch.agent.handle_message(
        message=message,
        conversation_id=data.get("conversation_id"),
        mode=str(data.get("mode") or "agent"),
        model=data.get("model"),
        request_id=data.get("request_id"),
        save_user_message=bool(data.get("save_user_message", True)),
    )
    status = 200 if result.get("ok") else (499 if result.get("cancelled") else 400)
    return jsonify(result), status


@api_bp.post("/chat/cancel")
def cancel_chat():
    orch = _orch()
    data = _json_body()
    rid = str(data.get("request_id") or "").strip()
    cancelled = orch.agent.cancel_request(rid) if rid else False
    return jsonify({"ok": True, "cancelled": cancelled})


@api_bp.get("/confirmations")
def list_confirmations():
    orch = _orch()
    return jsonify({"ok": True, "confirmations": orch.permissions.list_confirmations("pending")})


@api_bp.post("/confirmations/<conf_id>/resolve")
def resolve_confirmation(conf_id: str):
    orch = _orch()
    data = _json_body()
    approved = bool(data.get("approved", False))
    try:
        return jsonify(orch.agent.resolve_confirmation(conf_id, approved))
    except (ToolValidationError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@api_bp.get("/connections/suggestions")
def list_suggestions():
    orch = _orch()
    status = request.args.get("status", "pending")
    return jsonify({"ok": True, "suggestions": orch.connections.list_suggestions(status=status)})


@api_bp.post("/connections/scan")
def scan_connections():
    orch = _orch()
    suggestions = orch.connections.scan_and_generate_suggestions(max_suggestions=25)
    return jsonify({"ok": True, "suggestions": suggestions})


@api_bp.post("/connections/suggestions/<int:sug_id>/resolve")
def resolve_suggestion(sug_id: int):
    orch = _orch()
    data = _json_body()
    action = "accept" if data.get("action") == "accept" else "dismiss"
    res = orch.connections.resolve_suggestion(sug_id, action)
    if res.get("note_updated"):
        orch.indexer.index_single_file(res["note_updated"])
    return jsonify({"ok": True, **res})


@api_bp.get("/connections/orphans")
def get_orphans():
    orch = _orch()
    return jsonify({"ok": True, "orphans": orch.connections.find_orphan_notes()})


@api_bp.get("/graph")
def get_graph():
    orch = _orch()
    return jsonify({"ok": True, **orch.canvas.get_graph_overview()})


@api_bp.post("/graph/ai-network")
def build_ai_network():
    orch = _orch()
    data = _json_body()
    res = orch.canvas.generate_ai_network(
        focus_topic=str(data.get("focus_topic") or ""),
        max_notes=max(2, min(60, int(data.get("max_notes", 36)))),
        model=str(data.get("model") or "").strip() or None,
    )
    return jsonify(res)


@api_bp.post("/graph/ai-edges/<int:edge_id>/materialize")
def materialize_ai_edge(edge_id: int):
    orch = _orch()
    res = orch.canvas.materialize_ai_edge(edge_id)
    orch.indexer.index_single_file(res["source_path"])
    return jsonify(res)


@api_bp.delete("/graph/ai-edges/<int:edge_id>")
def delete_ai_edge(edge_id: int):
    orch = _orch()
    return jsonify({"ok": orch.canvas.delete_ai_edge(edge_id)})


@api_bp.get("/canvas")
def list_canvases():
    orch = _orch()
    return jsonify({"ok": True, "canvases": orch.canvas.list_canvases()})


@api_bp.delete("/canvas")
def delete_canvas():
    orch = _orch()
    rel_path = request.args.get("path", "") or str(_json_body().get("path", ""))
    if not rel_path:
        raise ValueError("Debes indicar la ruta del archivo .canvas a eliminar.")
    return jsonify(orch.canvas.delete_canvas(rel_path))


@api_bp.get("/canvas/read")
def read_canvas():
    orch = _orch()
    path = request.args.get("path", "")
    return jsonify({"ok": True, **orch.canvas.read_canvas(path)})


@api_bp.post("/canvas/generate")
def generate_canvas():
    orch = _orch()
    data = _json_body()
    res = orch.canvas.generate_canvas(
        topic=str(data.get("topic") or "Mapa de Conocimiento"),
        target_path=str(data.get("path") or ""),
        note_paths=data.get("note_paths"),
    )
    return jsonify(res)


@api_bp.get("/daily")
def list_daily():
    orch = _orch()
    return jsonify({"ok": True, "notes": orch.daily.list_daily_notes()})


@api_bp.post("/daily/open")
def open_daily():
    orch = _orch()
    data = _json_body()
    return jsonify(orch.daily.create_or_get_daily_note(data.get("date")))


@api_bp.post("/daily/summary")
def summarize_daily():
    orch = _orch()
    data = _json_body()
    return jsonify(orch.daily.generate_daily_summary(data.get("date")))


@api_bp.post("/weekly-review")
def generate_weekly_review():
    orch = _orch()
    data = _json_body()
    return jsonify(orch.weekly_review.generate(use_ai=bool(data.get("use_ai", True)), save_report=True))


@api_bp.get("/projects")
def list_projects():
    orch = _orch()
    status = request.args.get("status", "")
    return jsonify({"ok": True, "projects": orch.projects.list_projects(status_filter=status)})


@api_bp.post("/projects")
def create_project():
    orch = _orch()
    data = _json_body()
    try:
        res = orch.projects.create_project(
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            objectives=data.get("objectives") or [],
            initial_tasks=data.get("tasks") or [],
        )
        return jsonify(res)
    except FileExistsError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": "file_exists"}), 409


@api_bp.post("/projects/toggle-task")
def toggle_project_task():
    orch = _orch()
    data = _json_body()
    return jsonify(orch.projects.toggle_task(str(data["path"]), int(data["line_number"])))


@api_bp.post("/projects/analyze")
def analyze_project():
    orch = _orch()
    data = _json_body()
    return jsonify(orch.projects.analyze_project(str(data["path"]), str(data.get("action") or "next_steps")))


@api_bp.post("/study/generate")
def generate_study():
    orch = _orch()
    data = _json_body()
    return jsonify(
        orch.study.generate_study_material(
            action=str(data.get("action") or "explain"),
            topic=str(data.get("topic") or ""),
            level=str(data.get("level") or "intermedio"),
            note_paths=data.get("note_paths"),
        )
    )


@api_bp.post("/study/save")
def save_study():
    orch = _orch()
    data = _json_body()
    return jsonify(
        orch.study.save_study_note(
            title=str(data.get("title") or "Material de estudio"),
            markdown_body=str(data.get("markdown") or ""),
            folder=str(data.get("folder") or "Notas/Estudio"),
        )
    )


@api_bp.post("/compiler/compile")
def compile_notes():
    orch = _orch()
    data = _json_body()
    return jsonify(
        orch.compiler.compile_knowledge(
            title=str(data.get("title") or ""),
            note_paths=data.get("note_paths"),
            topic_query=str(data.get("topic_query") or ""),
            save_to_vault=bool(data.get("save", True)),
            target_folder=str(data.get("target_folder") or "Notas"),
        )
    )


@api_bp.post("/ideas/generate")
def generate_ideas():
    orch = _orch()
    data = _json_body()
    return jsonify(
        orch.compiler.generate_ideas(
            focus_topic=str(data.get("focus_topic") or ""),
            mode=str(data.get("mode") or "cross_domain"),
            save_draft=bool(data.get("save_draft", True)),
        )
    )


@api_bp.get("/analytics")
def get_analytics():
    orch = _orch()
    return jsonify({"ok": True, **orch.analytics.get_dashboard_and_analytics()})


@api_bp.post("/analytics/snapshot")
def take_snapshot():
    orch = _orch()
    return jsonify({"ok": True, "snapshot": orch.analytics.record_snapshot()})


@api_bp.get("/automations")
def get_automations():
    orch = _orch()
    return jsonify({"ok": True, **orch.scheduler.get_status_and_logs()})


@api_bp.post("/automations/toggles")
def update_automations():
    orch = _orch()
    data = _json_body()
    updated = orch.scheduler.update_toggles(data)
    orch.config.save_updates({"automations": updated})
    return jsonify({"ok": True, "toggles": updated})


@api_bp.post("/automations/run")
def run_automation():
    orch = _orch()
    data = _json_body()
    job = str(data.get("job") or "").strip()
    return jsonify(orch.scheduler.run_job(job, trigger_type="manual"))


@api_bp.get("/audit-logs")
def get_audit_logs():
    orch = _orch()
    with orch.db.connection() as conn:
        rows = conn.execute(
            "SELECT id, action, level, target_path, backup_path, approved_by, created_at FROM audit_logs ORDER BY id DESC LIMIT 40"
        ).fetchall()
    return jsonify({"ok": True, "logs": [dict(r) for r in rows]})


@api_bp.post("/cache/clear")
def clear_cache():
    orch = _orch()
    removed = orch.db.clear_ai_cache()
    return jsonify({"ok": True, "removed": removed})


@api_bp.get("/jobs")
def list_background_jobs():
    orch = _orch()
    status_filter = str(request.args.get("status") or "").strip() or None
    limit = max(1, min(50, int(request.args.get("limit", 12))))
    return jsonify({"ok": True, "jobs": orch.jobs.list_jobs(status=status_filter, limit=limit)})


@api_bp.get("/jobs/<job_id>")
def get_background_job(job_id: str):
    orch = _orch()
    job = orch.jobs.get_job(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Tarea no encontrada."}), 404
    return jsonify({"ok": True, "job": job})


@api_bp.post("/jobs/<job_id>/cancel")
def cancel_background_job(job_id: str):
    orch = _orch()
    job = orch.jobs.cancel_job(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Tarea no encontrada."}), 404
    return jsonify({"ok": True, "job": job})


@api_bp.post("/jobs/<job_id>/ack")
def ack_background_job(job_id: str):
    orch = _orch()
    acknowledged = orch.jobs.acknowledge_job(job_id)
    return jsonify({"ok": True, "acknowledged": acknowledged})


@api_bp.post("/jobs/start/<kind>")
def start_background_job(kind: str):
    """Launches a long-running task in the backend so tab switches or reloads never drop it."""
    orch = _orch()
    clean_kind = str(kind or "").strip().lower()

    if clean_kind == "ingest":
        mode, kwargs = _parse_ingest_request(orch)
        if mode == "file":
            fname = str(kwargs.get("filename") or "archivo")
            label = f"Analizando por completo «{fname}» y estructurando el conocimiento..."
            payload_meta = {"filename": fname}
            fn = lambda _upd, _ev: orch.ingestion.ingest_uploaded_file(**kwargs)
        else:
            url_val = str(kwargs.get("url") or "").strip()
            title_hint = str(kwargs.get("title_hint") or "").strip()
            label = (
                f"Extrayendo y estructurando «{title_hint or url_val[:60]}» en Obsidian..."
                if url_val
                else "Analizando contenido, creando descripción, etiquetas y estructura..."
            )
            payload_meta = {"url": url_val, "title": title_hint}
            fn = lambda _upd, _ev: orch.ingestion.ingest_content(**kwargs)
        job = orch.jobs.start_job(kind="ingest", label=label, fn=fn, payload=payload_meta)
        return jsonify({"ok": True, "job": job}), 202

    data = _json_body()

    if clean_kind == "web_search":
        query = str(data.get("query") or "").strip()
        if not query:
            raise ValueError("Debes escribir una consulta para buscar en internet.")
        max_results = max(1, min(10, int(data.get("max_results", 6))))
        job = orch.jobs.start_job(
            kind="web_search",
            label=f"Buscando en internet sobre «{query}»...",
            payload={"query": query},
            fn=lambda _upd, _ev: {
                "ok": True,
                "query": query,
                "results": orch.web_research.search_web(query, max_results=max_results),
            },
        )
        return jsonify({"ok": True, "job": job}), 202

    if clean_kind == "web_research":
        query = str(data.get("query") or "").strip()
        if not query:
            raise ValueError("Debes escribir un tema para investigar en internet.")
        max_sources = max(1, min(5, int(data.get("max_sources", 4))))
        req_model = str(data.get("model") or "").strip() or None
        job = orch.jobs.start_job(
            kind="web_research",
            label=f"Leyendo múltiples fuentes y sintetizando guía sobre «{query}»...",
            payload={"query": query},
            fn=lambda _upd, _ev: orch.web_research.research_and_save(
                query,
                max_sources=max_sources,
                save_to_vault=True,
                model=req_model,
            ),
        )
        return jsonify({"ok": True, "job": job}), 202

    if clean_kind == "chat":
        message = str(data.get("message") or "").strip()
        if not message:
            raise ValueError("El mensaje no puede estar vacío.")
        mode = str(data.get("mode") or "agent").strip()
        req_model = str(data.get("model") or "").strip() or None
        save_user = bool(data.get("save_user_message", True))
        req_id = str(data.get("request_id") or f"req_{uuid.uuid4().hex[:12]}").strip()

        conv_id = data.get("conversation_id")
        if not conv_id or not orch.context_manager.get_conversation(conv_id):
            primary_model, _ = orch.model_manager.select_models_for_task(
                "rag" if mode == "rag" else "agent",
                req_model,
            )
            conv = orch.context_manager.create_conversation(
                title="Nuevo chat",
                mode=mode,
                model=primary_model,
            )
            conv_id = conv["id"]

        if save_user:
            orch.context_manager.add_message(conv_id, "user", message)

        def _run_chat(_upd, _ev):
            chat_res = orch.agent.handle_message(
                message=message,
                conversation_id=conv_id,
                mode=mode,
                model=req_model,
                request_id=req_id,
                save_user_message=False,
            )
            try:
                hits = orch.search_engine.search(message, limit=5)
            except Exception:
                hits = []
            merged = list(chat_res.get("sources") or [])
            seen = {s.get("path") for s in merged if isinstance(s, dict)}
            for hit in hits:
                h_path = hit.get("path") if isinstance(hit, dict) else getattr(hit, "path", None)
                if h_path and h_path not in seen:
                    merged.append(
                        {
                            "note": hit.get("title") if isinstance(hit, dict) else getattr(hit, "title", h_path),
                            "path": h_path,
                            "wikilink": hit.get("wikilink") if isinstance(hit, dict) else getattr(hit, "wikilink", ""),
                        }
                    )
                    seen.add(h_path)
            chat_res["merged_sources"] = merged[:6]
            return chat_res

        job = orch.jobs.start_job(
            kind="chat",
            label=f"Consultando conocimiento: «{message[:60]}»...",
            request_id=req_id,
            payload={"conversation_id": conv_id, "message": message, "mode": mode},
            fn=_run_chat,
        )
        return jsonify({"ok": True, "job": job, "conversation_id": conv_id, "request_id": req_id}), 202

    if clean_kind == "ai_network":
        focus_topic = str(data.get("focus_topic") or "")
        max_notes = max(2, min(60, int(data.get("max_notes", 36))))
        req_model = str(data.get("model") or "").strip() or None
        job = orch.jobs.start_job(
            kind="ai_network",
            label="Generando red de relaciones con IA...",
            payload={"focus_topic": focus_topic},
            fn=lambda _upd, _ev: orch.canvas.generate_ai_network(
                focus_topic=focus_topic,
                max_notes=max_notes,
                model=req_model,
            ),
        )
        return jsonify({"ok": True, "job": job}), 202

    raise ValueError(f"Tipo de tarea desconocido: {clean_kind}")
