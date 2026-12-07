"""Entry point for SECOND BRAIN AI local server."""

from __future__ import annotations

import os
import threading
import webbrowser

from config import Config
from interface.routes import create_app


def _schedule_browser_open(url: str) -> None:
    """Opens the local web UI automatically so setup forms appear cleanly."""
    if os.environ.get("SECOND_BRAIN_NO_BROWSER", "").strip() == "1":
        return
    timer = threading.Timer(0.9, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def main() -> None:
    cfg = Config.load()
    missing = cfg.missing_fields()
    app = create_app(cfg, start_background=True)
    url = f"http://{cfg.flask_host}:{cfg.flask_port}"

    print("=" * 60)
    print("  SECOND BRAIN AI — Local Knowledge Engine")
    print(f"  Disponible en: {url}")
    print(f"  Archivo config: {cfg.config_path}")
    print(f"  Bóveda Obsidian: {cfg.obsidian_vault_path or '(pendiente de configurar)'}")
    if missing:
        print("-" * 60)
        print("  [!] Faltan datos configurables en config.json:")
        for item in missing:
            print(f"      - {item['label']}: {item['reason']}")
        print("  Se abrirá automáticamente el formulario de configuración.")
        _schedule_browser_open(f"{url}/?setup=1")
    print("=" * 60)

    app.run(
        host=cfg.flask_host,
        port=cfg.flask_port,
        debug=cfg.flask_debug,
        use_reloader=False,
        threaded=True,
    )


if __name__ == "__main__":
    main()
