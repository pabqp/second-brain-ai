"""Flask web routes and application factory for SECOND BRAIN AI."""

from __future__ import annotations

import atexit
import gzip
import time
from typing import Any

from flask import Flask, jsonify, render_template, request

from config import BASE_DIR, Config
from core.orchestrator import Orchestrator
from interface.api import api_bp


def create_app(config: Config | None = None, *, start_background: bool = True) -> Flask:
    """Creates and configures the local-first Flask application."""
    cfg = config or Config.load()
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config["JSON_AS_ASCII"] = False
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB upload limit for multimedia/PDFs

    orchestrator = Orchestrator(cfg, start_background=start_background)
    app.config["ORCHESTRATOR"] = orchestrator

    app.register_blueprint(api_bp)

    asset_version = str(int(time.time()))

    @app.get("/")
    def index():
        with orchestrator.db.connection() as conn:
            row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM notes) AS total_notes,
                    (SELECT COUNT(*) FROM pending_confirmations WHERE status = 'pending') AS pending_confirmations
                """
            ).fetchone()
        initial_status = {
            "total_notes": int(row["total_notes"]),
            "pending_confirmations": int(row["pending_confirmations"]),
            "revision": orchestrator.indexer.revision,
            "jobs": orchestrator.jobs.get_resume_summary(),
        }
        # Pass ONLY non-sensitive public configuration to template
        return render_template(
            "index.html",
            initial_config=cfg.public_dict(),
            initial_status=initial_status,
            asset_version=asset_version,
        )

    @app.after_request
    def add_security_headers(response: Any) -> Any:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/static/"):
            if request.args.get("v") == asset_version:
                response.headers["Cache-Control"] = "public, max-age=86400, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=0, must-revalidate"

        # Fast gzip compression for JSON/HTML/CSS/JS responses > 1KB
        if (
            not response.direct_passthrough
            and response.status_code == 200
            and "gzip" in request.headers.get("Accept-Encoding", "").lower()
            and "Content-Encoding" not in response.headers
            and response.mimetype in {"application/json", "text/html", "text/css", "application/javascript", "text/javascript"}
        ):
            raw_data = response.get_data()
            if len(raw_data) > 1024:
                compressed = gzip.compress(raw_data, compresslevel=5)
                response.set_data(compressed)
                response.headers["Content-Encoding"] = "gzip"
                response.headers["Content-Length"] = str(len(compressed))
                response.headers["Vary"] = "Accept-Encoding"
        return response

    @app.errorhandler(404)
    def not_found(_err: Any):
        return jsonify({"ok": False, "error": "Recurso no encontrado."}), 404

    atexit.register(orchestrator.shutdown)
    return app
