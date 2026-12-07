# SECOND BRAIN AI

Sistema personal de gestión del conocimiento (**PKM — Personal Knowledge Management**) **local-first**, portable, modular y gratuito basado en **Obsidian**, **Python + Flask**, **SQLite (FTS5)** y **OpenRouter**.

- **Fuente de verdad en Obsidian:** todas tus notas, borradores, resúmenes, enlaces `[[wikilinks]]`, tareas y tableros `.canvas` viven en archivos locales dentro de tu bóveda.
- **Índice reconstruible:** `data/index.db` acelera búsquedas híbridas (FTS5 insensible a tildes + embeddings locales), grafos, estadísticas, trabajos en segundo plano y memoria conversacional; si borras la base de datos, se reconstruye desde Obsidian sin perder notas.
- **100 % portable entre ordenadores:** toda la configuración del sistema reside en `config.json`. Al arrancar en otro equipo, si falta cualquier campo o la bóveda no existe en esa máquina, la aplicación lo detecta y abre automáticamente el asistente web de configuración.

---

<img width="1915" height="985" alt="image" src="https://github.com/user-attachments/assets/056ea614-ad69-4476-9eff-a779a18c6669" />

---

## Tabla de contenidos

- [Características principales](#características-principales)
- [Modelos de IA y enrutamiento inteligente](#modelos-de-ia-y-enrutamiento-inteligente)
- [Búsqueda web empírica y análisis multimedia](#búsqueda-web-empírica-y-análisis-multimedia)
- [Organización limpia en Obsidian](#organización-limpia-en-obsidian)
- [Configuración portable (`config.json`)](#configuración-portable-configjson)
- [Instalación y puesta en marcha](#instalación-y-puesta-en-marcha)
- [Mover el programa a otro ordenador](#mover-el-programa-a-otro-ordenador)
- [Arquitectura del proyecto](#arquitectura-del-proyecto)
- [Seguridad y control de cambios](#seguridad-y-control-de-cambios)

---

## Características principales

| Área | Qué incluye |
| --- | --- |
| **Omnibox universal (Inicio)** | Captura de texto libre, pegado de URLs, subida de archivos, dictado por voz con detección automática de silencio (VAD), investigación web, chat en modo **Agente** o **Solo notas (RAG)** y eliminación segura con botón dedicado. |
| **Mapa interactivo y Red IA** | Grafo de físicas en tiempo real con `[[wikilinks]]`, generación de **red de relaciones semánticas con IA** (`Red con IA`), materialización de enlaces reales o descarte individual y exportación directa a archivos `.canvas` de Obsidian. |
| **Estadísticas animadas** | Panel analítico calculado sobre datos reales de SQLite: contadores animados, curva temporal SVG de crecimiento, radar estructural (CODE & Zettelkasten), gráfico donut por categorías, mapa de calor de 12 semanas y rankings de etiquetas y conceptos más referenciados. |
| **Resiliencia en segundo plano** | Trabajos duraderos respaldados por SQLite (`background_jobs`): las tareas largas (análisis de PDFs grandes, chat agente, búsquedas web o redes IA) siguen ejecutándose aunque cambies de pestaña o recargues la página y retoman su resultado automáticamente al volver. |
| **Módulos PKM integrados** | **Daily Notes**, **Weekly Review**, gestor de **Proyectos y tareas Markdown**, asistente de **Estudio** (explicaciones, flashcards, tests y lagunas de conocimiento), **Knowledge Compiler** y generador de ideas cruzadas. |

---

## Modelos de IA y enrutamiento inteligente

En el selector de la interfaz (y en `config.json`) puedes elegir manualmente cualquier modelo disponible en OpenRouter o dejar seleccionado **`auto`** (*Automático — Mejor modelo gratuito según tarea*):

| Especialidad (`auto`) | Modelo principal por defecto | Uso principal |
| --- | --- | --- |
| **Agente y razonamiento / RAG / Estudio / Compilador** | `nvidia/nemotron-3-ultra-550b-a55b:free` | Tool calling complejo, síntesis de notas y explicaciones |
| **Estructuración JSON / Web / Red IA** | `baidu/ernie-5.5-flash-preview:free` | Clasificación en Markdown/YAML, síntesis web y grafo |
| **Visión, OCR, PDF escaneado y vídeo** | `nvidia/nemotron-3.5-super-vl:free` | Imágenes, fotogramas clave de vídeo y OCR por lotes |
| **Alternativos y respaldo automático** | `google/gemma-4-31b-it:free`, `nvidia/nemotron-3.5-lightning:free`, `openrouter/free` | Cooldown automático ante límites o fallos temporales |

El sistema funciona también **sin conexión a OpenRouter** para búsqueda híbrida local, exploración y edición de notas, detección determinista de conexiones, estadísticas, tareas y generación básica de `.canvas`.

---

## Búsqueda web empírica y análisis multimedia

### Investigación web verificada (`modules/web_research.py`)
- Combina resultados web en vivo (`ddgs`), literatura científica revisada por pares (**OpenAlex** y **Europe PMC**) y referencias enciclopédicas (**Wikipedia API**).
- Puntúa fuentes por autoridad del dominio y relevancia real con la consulta, descarga y verifica contenido legible (evitando muros JS/cookies) y genera notas estructuradas con citas en `Notas/Web/`.

### Procesamiento de archivos y hashtags por contenido (`modules/ingestion.py`, `modules/media.py`)
- **PDFs extensos y escaneados:** lectura híbrida con limpieza de ruido tipográfico, resumen Map-Reduce por secciones para cubrir documentos completos y OCR visual por lotes en páginas escaneadas.
- **Imágenes y vídeo:** análisis multimodal de imágenes (con metadatos EXIF) y extracción de fotogramas clave + pista de audio en vídeos (`.mp4`, `.mov`, `.avi`, `.mkv`, `.webm`, `.m4v`).
- **Audio y voz:** conversión con `ffmpeg` (`imageio-ffmpeg`) y transcripción local (`SpeechRecognition`) para archivos `.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`, `.aac`, `.wma`, `.opus` y dictado en vivo.
- **Documentos Office, web y datos:** `.docx`, `.pptx`, `.xlsx`, `.csv`, `.html`/`.htm`, `.md` y código/texto con formato Markdown estructurado (encabezados, tablas, callouts) y **múltiples `#hashtags` generados según el contenido real del documento** para agilizar búsquedas futuras.

---

## Organización limpia en Obsidian

Al pulsar **Crear estructura limpia** o **Organizar y limpiar bóveda** en **Ajustes**, el sistema organiza la bóveda sin tocar `.obsidian/` y elimina stubs residuales o carpetas vacías:

```text
TuBóvedaObsidian/
├── Notas/
│   ├── Conceptos/      # Notas atómicas e ideas destiladas
│   ├── Documentos/     # Resúmenes estructurados de PDFs, Office y multimedia
│   └── Web/            # Investigaciones empíricas y páginas web guardadas
├── Proyectos/          # Proyectos activos con seguimiento de tareas
├── Ideas/              # Semillas y lluvias de ideas
├── Diario/             # Daily Notes y resúmenes semanales
├── Mapas/              # Mapas de conocimiento (.canvas) y MOCs
├── Adjuntos/           # Archivos originales enlazados (![[adjunto]])
├── Borradores/         # Borradores pendientes de revisión (si se solicita)
└── Archivo/            # Material archivado
```

---

## Configuración portable (`config.json`)

Toda la configuración editable del programa se guarda en **`config.json`**:

| Clave en `config.json` | Descripción | Valor por defecto |
| --- | --- | --- |
| `openrouter_api_key` | Clave personal de OpenRouter (`sk-or-v1-...`). Nunca se envía sin enmascarar al frontend ni a los logs. | `""` |
| `obsidian_vault_path` | Ruta local absoluta a tu carpeta de bóveda de Obsidian. | `""` |
| `openrouter_model` | Modelo principal o `"auto"` para selección automática por tarea. | `"auto"` |
| `openrouter_fallback_model` | Modelo de respaldo si el principal alcanza límites. | `"nvidia/nemotron-3.5-lightning:free"` |
| `flask_host` | Dirección local de escucha del servidor web. | `"127.0.0.1"` |
| `flask_port` | Puerto HTTP local (`1–65535`). | `5000` |
| `flask_debug` | Modo depuración de Flask (`true`/`false`). | `false` |
| `allow_non_local_bind` | Permite enlazar fuera de `127.0.0.1`/`localhost` solo si se activa explícitamente. | `false` |
| `ai_max_tokens` | Límite base de tokens de salida (`256–32768`). | `2048` |
| `ai_temperature` | Creatividad de respuesta (`0.0–1.5`). | `0.3` |
| `embeddings_backend` | Motor vectorial (`"auto"`, `"local_hash"` o `"sentence_transformers"`). | `"auto"` |
| `automations` | Toggles automáticos (`auto_index_on_change`, `auto_daily_note`, `auto_weekly_review`, `auto_connection_scan`, `auto_snapshot`). | `{ ... }` |
| `search_settings` | Pesos híbridos FTS/semántico (`hybrid_weight_fts`, `hybrid_weight_semantic`), `enable_semantic`, `max_rag_chunks`, `max_rag_chars`. | `{ ... }` |
| `permission_settings` | Políticas de confirmación (`auto_allow_safe_drafts`, `require_confirm_overwrite`, `require_confirm_destructive`). | `{ ... }` |
| `daily_settings` | Carpeta y plantilla de Daily Notes (`folder`, `template_path`). | `Diario` |

### Detección automática de configuración incompleta

Al iniciar `main.py`:
1. Verifica que exista `config.json`, que todas sus claves sean válidas y que `obsidian_vault_path` exista en el equipo actual.
2. Si falta cualquier parámetro o la bóveda no existe, informa por consola qué falta y **abre automáticamente el navegador en `/?setup=1`**.
3. El formulario web (en el mismo estilo negro monocromático del sistema) resalta los campos pendientes, permite **Comprobar** o crear la carpeta de la bóveda, probar la conexión con OpenRouter y desplegar todos los parámetros avanzados de `config.json`.

---

## Instalación y puesta en marcha

### Requisitos previos
- **Python 3.11 o superior** instalado en el sistema (`python` en PATH).
- Una bóveda de **Obsidian** (o una carpeta vacía; el asistente puede crearla automáticamente).
- *(Opcional pero recomendado)* Una cuenta gratuita en [OpenRouter](https://openrouter.ai/) para generar tu API Key (`sk-or-v1-...`).

### Windows (recomendado)
1. Descarga el repositorio (ZIP o `git clone`).
2. Ejecuta `install.bat`: instala `requirements.txt` en el Python del sistema, comprueba `config.json` y verifica SQLite FTS5.
3. Ejecuta `start.bat` (o `python -B main.py`).
4. Al detectar que falta tu bóveda o clave en `config.json`, el navegador se abrirá automáticamente en **http://127.0.0.1:5000** con el formulario inicial de configuración.

### Ejecución manual (Windows / Linux / macOS)

```bash
pip install -r requirements.txt
python -B main.py
```

---

## Mover el programa a otro ordenador

- **Para cualquier usuario nuevo (GitHub / ZIP):** el repositorio incluye `config.json` con valores por defecto y credenciales vacías. Al ejecutar `start.bat` o `python -B main.py`, se abre automáticamente el asistente web para conectar tu bóveda de Obsidian y tu API Key.
- **Copia directa de carpeta (USB / nube):** si copias toda tu carpeta junto con tu `config.json` personal y en el otro equipo tu bóveda está en una ruta distinta, la app detecta que la carpeta no existe y vuelve a abrir el formulario para actualizarla sin perder el resto de tus ajustes.

---

## Arquitectura del proyecto

```text
SECOND-BRAIN-AI/
├── main.py                  # Entrada CLI, chequeo de config.json y apertura automática del formulario
├── config.py                # Gestor portable config.json, validación de campos y logging seguro
├── config.json              # Configuración editable centralizada del programa
├── requirements.txt         # Dependencias Python (Flask, httpx, pypdf, opencv, ddgs, etc.)
├── install.bat              # Instalador Windows (dependencias globales + config.json + FTS5 check)
├── start.bat                # Lanzador Windows (ejecuta python -B main.py sin entorno virtual)
├── core/
│   ├── orchestrator.py      # Contenedor central del sistema y sincronización config.json <-> SQLite
│   ├── agent.py             # Agente con tool calling y modo RAG con citas
│   ├── jobs.py              # Cola duradera de trabajos en segundo plano (SQLite)
│   ├── permissions.py       # Guardrails de seguridad en 3 niveles
│   └── tool_registry.py     # Catálogo cerrado de herramientas permitidas al agente
├── ai/
│   ├── openrouter.py        # Cliente OpenRouter (truststore SSL, caché, reintentos, enrutado auto)
│   ├── model_manager.py     # Catálogo de modelos, especialidades por tarea y cooldowns
│   ├── prompts.py           # Prompts especializados (ingesta, visión, web, agente, estudio)
│   ├── tool_calling.py      # Normalización robusta de llamadas a herramientas
│   └── context_manager.py   # Historial y contexto conversacional en SQLite
├── memory/
│   ├── vault_manager.py     # Acceso seguro a Obsidian, parser Markdown/YAML y backups
│   ├── database.py          # Esquema SQLite + FTS5 + tablas de caché, relaciones y jobs
│   ├── indexer.py           # Indexación incremental por mtime, tamaño y SHA-256
│   ├── embeddings.py        # Embeddings híbridos locales (hash vectorial / sentence-transformers)
│   ├── search.py            # Motor de búsqueda híbrida (FTS5 + etiquetas + semántica)
│   ├── retrieval.py         # Recuperación RAG acotada en tokens
│   └── connections.py       # Sugerencias de enlaces, duplicados, huérfanas y red IA
├── modules/
│   ├── ingestion.py         # Ingesta unificada, Map-Reduce PDFs, hashtags por contenido y web URLs
│   ├── media.py             # Extractores de PDF, imagen, audio, vídeo y Office (.docx/.pptx/.xlsx)
│   ├── web_research.py      # Búsqueda empírica multi-fuente (ddgs + OpenAlex + Europe PMC + Wikipedia)
│   ├── knowledge.py         # CRUD de notas, Inbox, aprobaciones y limpiador/organizador de bóveda
│   ├── daily.py             # Daily Notes y resúmenes del día
│   ├── study.py             # Explicaciones, flashcards, tests, lagunas y planes de estudio
│   ├── projects.py          # Proyectos y tareas Markdown interactivas
│   ├── analytics.py         # Métricas reales e instantáneas históricas
│   ├── canvas.py            # Generador/lector de archivos .canvas compatibles con Obsidian
│   └── compiler.py          # Compilador temático y generador de ideas cruzadas
├── automation/
│   ├── watcher.py           # Vigilancia en tiempo real de cambios con watchdog
│   ├── scheduler.py         # Tareas programadas (índice, diario, semanal, conexiones, snapshots)
│   ├── weekly_review.py     # Generador de Weekly Review basado en actividad real
│   └── maintenance.py       # Integridad de base de datos, limpieza de caché y respaldos
├── interface/
│   ├── routes.py            # Factoría Flask, compresión gzip y cabeceras de seguridad
│   └── api.py               # API REST local (/api/config, /api/chat, /api/graph, /api/jobs, etc.)
├── templates/
│   └── index.html           # Interfaz web SPA monocromática
└── static/
    ├── css/                 # main.css, components.css
    └── js/                  # app.js, chat.js, dashboard.js, knowledge.js
```

---

## Seguridad y control de cambios

- **Protección contra sobrescritura y borrado:** las acciones destructivas o sobrescrituras del agente exigen confirmación visual (`pending_confirmations`) antes de ejecutarse y guardan copia previa en `backups/`.
- **Protección de `.obsidian/`:** `VaultManager` bloquea lecturas/escrituras fuera de la raíz de la bóveda (*path traversal*) y protege `.obsidian`, `.git` y `.trash`.
- **Cero exposición de secretos:** `SecretMaskingFilter` redacta cualquier clave (`sk-or-v1-...`) en logs y el frontend solo recibe valores enmascarados (`openrouter_key_masked`).
- **Validación SSRF en URLs:** la ingesta de webs bloquea direcciones loopback o privadas locales.
