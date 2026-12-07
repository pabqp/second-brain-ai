/* =========================================================
   SECOND BRAIN AI — Interactive Physics Map (AI Network),
   Vault Explorer, Note CRUD & Tools Hub
   ========================================================= */

(function (SB) {
  "use strict";

  let mapAnimId = null;
  let mapListenerController = null;

  SB.registerJobHandler("ai_network", {
    onStart() {
      const btn = document.getElementById("map-ai-btn");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Analizando red...";
      }
    },
    onDone(res) {
      SB.toast(`Red generada: ${res.created_edges} relaciones (${res.ai_used ? res.model_used : "modo local"})`);
      const stage = document.getElementById("stage-map");
      if (stage && SB.state.activeStage === "map") {
        renderInteractiveMap(stage, res);
      }
    },
    onError(err) {
      SB.toast(err.message, "error");
      const btn = document.getElementById("map-ai-btn");
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Red con IA";
      }
    },
  });

  /* ---- Interactive Knowledge Map & AI Relation Network ---- */
  SB.renderMapStage = async function () {
    const stage = document.getElementById("stage-map");
    if (!stage) return;
    if (mapAnimId) {
      cancelAnimationFrame(mapAnimId);
      mapAnimId = null;
    }
    if (mapListenerController) {
      mapListenerController.abort();
      mapListenerController = null;
    }

    stage.innerHTML = `<div class="skeleton" style="height:420px"></div>`;
    try {
      const data = await SB.api("/api/graph");
      renderInteractiveMap(stage, data);
    } catch (err) {
      stage.innerHTML = `<div class="field-hint">${SB.esc(err.message)}</div>`;
    }
  };

  function renderInteractiveMap(stage, data) {
    const rawNodes = data.nodes || [];
    const wikilinkEdges = data.edges || [];
    const aiEdges = data.ai_edges || [];
    const canvases = data.canvases || [];

    let edgeFilter = "all"; // "all" | "wikilink" | "ai"
    let selectedNode = null;

    stage.innerHTML = `
      <div class="stage-bar">
        <div>
          <h2>Mapa de Conocimiento y Red de Relaciones</h2>
          <div class="field-hint">${rawNodes.length} notas · ${wikilinkEdges.length} enlaces directos · ${aiEdges.length} relaciones generadas por IA</div>
        </div>
        <div class="stage-toolbar">
          <input id="map-focus-input" class="mono-input" type="text" placeholder="Enfoque opcional..." style="width:165px;padding:6px 10px" />
          <button id="map-ai-btn" class="btn-mono-white btn-sm" type="button">Red con IA</button>
          <button id="map-export-canvas" class="btn-mono-outline btn-sm" type="button">Exportar .canvas</button>
          <button id="map-recenter-btn" class="btn-mono-ghost btn-sm" type="button">Centrar</button>
        </div>
      </div>

      <div class="stage-toolbar">
        <button class="mono-pill white map-filter-btn" data-filter="all" type="button">Todas (${wikilinkEdges.length + aiEdges.length})</button>
        <button class="mono-pill map-filter-btn" data-filter="wikilink" type="button">Solo enlaces reales (${wikilinkEdges.length})</button>
        <button class="mono-pill map-filter-btn" data-filter="ai" type="button">Solo red IA (${aiEdges.length})</button>
      </div>

      <div class="map-viewport" id="map-viewport">
        <canvas id="map-canvas"></canvas>
        <div class="map-legend">
          <span>● Notas guardadas (arrastrar / zoom / clic)</span>
          <span>— Enlace Obsidian</span>
          <span>┈ Relación IA</span>
        </div>
        <div id="map-inspector" class="map-inspector hidden"></div>
      </div>

      ${
        canvases.length
          ? `<div>
               <div class="field-label" style="margin-bottom:8px">Archivos .canvas guardados en Obsidian</div>
               <div class="note-grid">
                 ${canvases
                   .map(
                     (c) => `<div class="note-card">
                       <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
                         <div class="note-card-title">${SB.esc(c.name)}.canvas</div>
                         <button class="card-delete-btn del-canvas-btn" data-path="${SB.esc(c.path)}" type="button">Eliminar</button>
                       </div>
                       <div class="note-card-meta">${c.nodes} nodos · ${c.edges} aristas</div>
                       <div style="margin-top:8px"><button class="btn-mono-ghost btn-xs view-canvas-btn" data-path="${SB.esc(c.path)}" type="button">Ver JSON</button></div>
                     </div>`
                   )
                   .join("")}
               </div>
             </div>`
          : ""
      }
    `;

    const canvas = stage.querySelector("#map-canvas");
    const viewport = stage.querySelector("#map-viewport");
    const inspector = stage.querySelector("#map-inspector");

    if (!rawNodes.length) {
      viewport.innerHTML = `<div class="field-hint" style="padding:60px 20px;text-align:center">Tu bóveda aún no tiene notas indexadas. Añade notas, archivos o webs en Inicio para visualizar el mapa.</div>`;
    } else {
      setupPhysicsCanvas(canvas, viewport, rawNodes, wikilinkEdges, aiEdges, () => edgeFilter, (node) => {
        selectedNode = node;
        renderInspector(inspector, node, wikilinkEdges, aiEdges);
      });
    }

    stage.querySelectorAll(".map-filter-btn").forEach((btn) => {
      btn.onclick = () => {
        edgeFilter = btn.dataset.filter;
        stage.querySelectorAll(".map-filter-btn").forEach((b) => b.classList.toggle("white", b === btn));
      };
    });

    stage.querySelector("#map-ai-btn").onclick = async () => {
      const btn = stage.querySelector("#map-ai-btn");
      btn.disabled = true;
      btn.textContent = "Analizando red...";
      try {
        const focus = stage.querySelector("#map-focus-input").value.trim();
        await SB.jobs.run("ai_network", {
          body: { focus_topic: focus, model: SB.getSelectedModel() },
        });
      } catch (err) {
        SB.toast(err.message, "error");
        btn.disabled = false;
        btn.textContent = "Red con IA";
      }
    };

    stage.querySelector("#map-export-canvas").onclick = async () => {
      const topic = stage.querySelector("#map-focus-input").value.trim() || "Red de Conocimiento";
      try {
        const res = await SB.api("/api/canvas/generate", { method: "POST", body: { topic } });
        SB.toast(`Canvas exportado: ${res.path}`);
        SB.renderMapStage();
      } catch (err) {
        SB.toast(err.message, "error");
      }
    };

    stage.querySelector("#map-recenter-btn").onclick = () => {
      if (canvas.__recenter) canvas.__recenter();
    };

    stage.querySelectorAll(".del-canvas-btn").forEach((b) => {
      b.onclick = async () => {
        if (!confirm(`¿Eliminar '${b.dataset.path}'? Se creará respaldo en backups/.`)) return;
        await SB.api(`/api/canvas?path=${encodeURIComponent(b.dataset.path)}`, { method: "DELETE" });
        SB.toast("Canvas eliminado");
        SB.renderMapStage();
      };
    });

    stage.querySelectorAll(".view-canvas-btn").forEach((b) => {
      b.onclick = async () => {
        const r = await SB.api(`/api/canvas/read?path=${encodeURIComponent(b.dataset.path)}`);
        SB.openModal(b.dataset.path, `<pre class="diff-box" style="max-height:420px">${SB.esc(JSON.stringify(r.canvas, null, 2))}</pre>`);
      };
    });
  }

  function renderInspector(inspector, node, wikilinkEdges, aiEdges) {
    if (!node) {
      inspector.classList.add("hidden");
      return;
    }
    const relatedAi = aiEdges.filter((e) => e.source === node.id || e.target === node.id);
    const relatedReal = wikilinkEdges.filter((e) => e.source === node.id || e.target === node.id);

    inspector.classList.remove("hidden");
    inspector.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:8px">
        <strong style="color:var(--text-white);font-size:14px">${SB.esc(node.title)}</strong>
        <button id="insp-close" class="mono-close-btn" type="button" style="padding:0 5px">&times;</button>
      </div>
      <div class="field-hint" style="margin-bottom:8px">${SB.esc(node.id)}</div>
      ${node.description ? `<p style="font-size:12px;color:var(--text-secondary);margin:0 0 8px">${SB.esc(node.description)}</p>` : ""}
      <div class="pill-row">${(node.tags || []).map((t) => `<span class="mono-pill">#${SB.esc(t)}</span>`).join("")}</div>

      <div style="display:flex;gap:6px;flex-wrap:wrap;margin:10px 0">
        <button id="insp-open" class="btn-mono-white btn-xs" type="button">Abrir / Editar</button>
        <button id="insp-del" class="btn-mono-outline btn-xs" type="button">Eliminar</button>
      </div>

      ${
        relatedReal.length
          ? `<div class="field-label" style="margin:8px 0 4px">Enlaces reales (${relatedReal.length})</div>` +
            relatedReal
              .slice(0, 6)
              .map((e) => {
                const other = e.source === node.id ? e.target : e.source;
                return `<div class="field-hint" style="margin-bottom:3px">• ${SB.esc(other.split("/").pop())}</div>`;
              })
              .join("")
          : ""
      }

      ${
        relatedAi.length
          ? `<div class="field-label" style="margin:10px 0 6px">Red IA (${relatedAi.length})</div>` +
            relatedAi
              .slice(0, 5)
              .map((e) => {
                const other = e.source === node.id ? e.target : e.source;
                return `
                  <div style="border:1px solid var(--border);border-radius:6px;padding:7px;margin-bottom:6px;background:#111111">
                    <div style="font-size:12px;color:var(--text-white)">${SB.esc(e.relation_type)} → ${SB.esc(other.split("/").pop())}</div>
                    <div class="field-hint" style="margin:3px 0 6px">${SB.esc(e.reason)}</div>
                    <div style="display:flex;gap:6px">
                      <button class="btn-mono-outline btn-xs mat-edge-btn" data-eid="${e.id}" type="button">Enlazar en Obsidian</button>
                      <button class="card-delete-btn del-edge-btn" data-eid="${e.id}" type="button">Quitar</button>
                    </div>
                  </div>`;
              })
              .join("")
          : ""
      }
    `;

    inspector.querySelector("#insp-close").onclick = () => inspector.classList.add("hidden");
    inspector.querySelector("#insp-open").onclick = () => SB.openNoteModal(node.id);
    inspector.querySelector("#insp-del").onclick = () => SB.deleteNoteWithConfirm(node.id);

    inspector.querySelectorAll(".mat-edge-btn").forEach((b) => {
      b.onclick = async () => {
        await SB.api(`/api/graph/ai-edges/${b.dataset.eid}/materialize`, { method: "POST" });
        SB.toast("Enlace [[wikilink]] añadido con copia de seguridad");
        SB.renderMapStage();
      };
    });
    inspector.querySelectorAll(".del-edge-btn").forEach((b) => {
      b.onclick = async () => {
        await SB.api(`/api/graph/ai-edges/${b.dataset.eid}`, { method: "DELETE" });
        SB.toast("Relación eliminada");
        SB.renderMapStage();
      };
    });
  }

  function setupPhysicsCanvas(canvas, container, rawNodes, wikilinkEdges, aiEdges, getFilter, onSelect) {
    const dpr = window.devicePixelRatio || 1;
    let width = container.clientWidth || 800;
    let height = container.clientHeight || 480;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    const ctx = canvas.getContext("2d");

    const nodes = rawNodes.map((n, idx) => {
      const a = (2 * Math.PI * idx) / Math.max(1, rawNodes.length);
      const r = 90 + (idx % 4) * 38;
      return {
        ...n,
        x: Math.cos(a) * r,
        y: Math.sin(a) * r,
        vx: 0,
        vy: 0,
        radius: Math.min(13, 5 + n.degree * 1.4),
      };
    });
    const nodeMap = new Map(nodes.map((n) => [n.id, n]));

    let camX = 0, camY = 0, zoom = 1;
    let hovered = null;
    let dragging = null;
    let panning = false;
    let lastMouse = { x: 0, y: 0 };
    let dragMoved = false;

    canvas.__recenter = () => {
      camX = 0;
      camY = 0;
      zoom = 1;
    };

    const toWorld = (clientX, clientY) => {
      const rect = canvas.getBoundingClientRect();
      const sx = clientX - rect.left;
      const sy = clientY - rect.top;
      return {
        x: (sx - width / 2 - camX) / zoom,
        y: (sy - height / 2 - camY) / zoom,
      };
    };

    const findNodeAt = (wx, wy) => {
      for (let i = nodes.length - 1; i >= 0; i--) {
        const n = nodes[i];
        const dx = wx - n.x, dy = wy - n.y;
        if (dx * dx + dy * dy <= (n.radius + 7) * (n.radius + 7)) return n;
      }
      return null;
    };

    canvas.addEventListener("mousedown", (e) => {
      const w = toWorld(e.clientX, e.clientY);
      const hit = findNodeAt(w.x, w.y);
      lastMouse = { x: e.clientX, y: e.clientY };
      dragMoved = false;
      if (hit) {
        dragging = hit;
      } else {
        panning = true;
      }
    });

    mapListenerController = new AbortController();
    const sig = mapListenerController.signal;

    window.addEventListener(
      "mousemove",
      (e) => {
        if (dragging) {
          dragMoved = true;
          const w = toWorld(e.clientX, e.clientY);
          dragging.x = w.x;
          dragging.y = w.y;
          dragging.vx = 0;
          dragging.vy = 0;
        } else if (panning) {
          dragMoved = true;
          camX += e.clientX - lastMouse.x;
          camY += e.clientY - lastMouse.y;
          lastMouse = { x: e.clientX, y: e.clientY };
        } else if (e.target === canvas) {
          const w = toWorld(e.clientX, e.clientY);
          hovered = findNodeAt(w.x, w.y);
          canvas.style.cursor = hovered ? "pointer" : "grab";
        }
      },
      { signal: sig }
    );

    window.addEventListener(
      "mouseup",
      (e) => {
        if (dragging && !dragMoved) {
          onSelect(dragging);
        } else if (panning && !dragMoved && e.target === canvas) {
          onSelect(null);
        }
        dragging = null;
        panning = false;
      },
      { signal: sig }
    );

    canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.09 : 0.91;
        zoom = Math.max(0.35, Math.min(2.6, zoom * factor));
      },
      { passive: false }
    );

    const allSimEdges = [...wikilinkEdges, ...aiEdges];

    function stepPhysics() {
      const nCount = nodes.length;
      for (let i = 0; i < nCount; i++) {
        const a = nodes[i];
        // Center attraction
        a.vx += -a.x * 0.0025;
        a.vy += -a.y * 0.0025;
        for (let j = i + 1; j < nCount; j++) {
          const b = nodes[j];
          let dx = a.x - b.x;
          let dy = a.y - b.y;
          let d2 = dx * dx + dy * dy + 1;
          if (d2 < 16000) {
            const rep = 950 / d2;
            const d = Math.sqrt(d2);
            const fx = (dx / d) * rep;
            const fy = (dy / d) * rep;
            a.vx += fx;
            a.vy += fy;
            b.vx -= fx;
            b.vy -= fy;
          }
        }
      }

      for (const e of allSimEdges) {
        const s = nodeMap.get(e.source);
        const t = nodeMap.get(e.target);
        if (!s || !t) continue;
        const dx = t.x - s.x;
        const dy = t.y - s.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const desired = e.kind === "ai" ? 135 : 105;
        const force = (d - desired) * 0.012;
        const fx = (dx / d) * force;
        const fy = (dy / d) * force;
        s.vx += fx;
        s.vy += fy;
        t.vx -= fx;
        t.vy -= fy;
      }

      for (const n of nodes) {
        if (n === dragging) continue;
        n.vx *= 0.84;
        n.vy *= 0.84;
        n.x += n.vx;
        n.y += n.vy;
      }
    }

    function draw() {
      if (!document.body.contains(canvas)) return;
      const newW = container.clientWidth || width;
      const newH = container.clientHeight || height;
      if (newW !== width || newH !== height) {
        width = newW;
        height = newH;
        canvas.width = width * dpr;
        canvas.height = height * dpr;
      }

      stepPhysics();
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = "#050505";
      ctx.fillRect(0, 0, width, height);

      ctx.translate(width / 2 + camX, height / 2 + camY);
      ctx.scale(zoom, zoom);

      const filter = getFilter();
      const activeId = hovered?.id;

      // Draw Wikilinks (solid)
      if (filter === "all" || filter === "wikilink") {
        for (const e of wikilinkEdges) {
          const s = nodeMap.get(e.source);
          const t = nodeMap.get(e.target);
          if (!s || !t) continue;
          const highlighted = activeId && (s.id === activeId || t.id === activeId);
          ctx.beginPath();
          ctx.setLineDash([]);
          ctx.strokeStyle = highlighted ? "#FFFFFF" : "rgba(255,255,255,0.28)";
          ctx.lineWidth = highlighted ? 1.8 : 1.0;
          ctx.moveTo(s.x, s.y);
          ctx.lineTo(t.x, t.y);
          ctx.stroke();
        }
      }

      // Draw AI Relations (dashed + subtle relation label when hovered/zoomed)
      if (filter === "all" || filter === "ai") {
        for (const e of aiEdges) {
          const s = nodeMap.get(e.source);
          const t = nodeMap.get(e.target);
          if (!s || !t) continue;
          const highlighted = activeId && (s.id === activeId || t.id === activeId);
          ctx.beginPath();
          ctx.setLineDash([5, 4]);
          ctx.strokeStyle = highlighted ? "#FFFFFF" : "rgba(180,180,180,0.42)";
          ctx.lineWidth = highlighted ? 1.8 : 1.1;
          ctx.moveTo(s.x, s.y);
          ctx.lineTo(t.x, t.y);
          ctx.stroke();

          if (highlighted || zoom > 1.15) {
            ctx.setLineDash([]);
            ctx.fillStyle = "#A3A3A3";
            ctx.font = "10px sans-serif";
            ctx.textAlign = "center";
            ctx.fillText(e.relation_type, (s.x + t.x) / 2, (s.y + t.y) / 2 - 4);
          }
        }
      }

      // Draw Nodes
      ctx.setLineDash([]);
      for (const n of nodes) {
        const isHot = hovered && hovered.id === n.id;
        ctx.beginPath();
        ctx.arc(n.x, n.y, isHot ? n.radius + 2 : n.radius, 0, Math.PI * 2);
        ctx.fillStyle = n.degree > 0 || isHot ? "#FFFFFF" : "#666666";
        ctx.fill();
        ctx.strokeStyle = "#000000";
        ctx.lineWidth = 1.5;
        ctx.stroke();

        ctx.fillStyle = isHot ? "#FFFFFF" : "#9A9A9A";
        ctx.font = `${isHot ? "600 " : ""}11px sans-serif`;
        ctx.textAlign = "center";
        ctx.fillText(n.stem.slice(0, 22), n.x, n.y + n.radius + 13);
      }

      ctx.restore();
      if (document.hidden || stageHidden()) {
        mapAnimId = null;
        return;
      }
      mapAnimId = requestAnimationFrame(draw);
    }

    function stageHidden() {
      const mapStage = document.getElementById("stage-map");
      return !mapStage || mapStage.classList.contains("hidden");
    }

    function resumePhysicsLoop() {
      if (!document.body.contains(canvas)) return;
      if (document.hidden || stageHidden()) return;
      if (mapAnimId === null) {
        mapAnimId = requestAnimationFrame(draw);
      }
    }

    document.addEventListener(
      "visibilitychange",
      () => {
        if (document.hidden) {
          dragging = null;
          panning = false;
          if (mapAnimId !== null) {
            cancelAnimationFrame(mapAnimId);
            mapAnimId = null;
          }
        } else {
          resumePhysicsLoop();
        }
      },
      { signal: sig }
    );

    window.addEventListener(
      "blur",
      () => {
        dragging = null;
        panning = false;
      },
      { signal: sig }
    );

    if (!document.hidden && !stageHidden()) {
      mapAnimId = requestAnimationFrame(draw);
    }
  }

  /* ---- Focused Vault Explorer Modal (with Delete Buttons on Cards) ---- */
  SB.openVaultModal = async function (initialQuery = "") {
    const body = SB.openModal(
      "Bóveda de Obsidian",
      `
      <div style="display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap">
        <input id="vault-search-inp" class="mono-input" style="flex:1;min-width:180px" type="text" value="${SB.esc(initialQuery)}" placeholder="Buscar por título, descripción, etiqueta o palabra clave..." />
        <button id="vault-cleanup-btn" class="btn-mono-outline btn-sm" type="button" title="Limpiar archivos residuales y organizar carpetas">Organizar</button>
        <button id="vault-new-btn" class="btn-mono-white btn-sm" type="button">+ Nueva</button>
      </div>
      <div id="vault-cards-wrap" class="note-grid"></div>
      `
    );

    const loadCards = async (q = "") => {
      const wrap = body.querySelector("#vault-cards-wrap");
      const url = q ? `/api/search?q=${encodeURIComponent(q)}&limit=30` : `/api/notes?limit=30`;
      const data = await SB.api(url);
      const items = data.results || data.notes || [];
      if (!items.length) {
        wrap.innerHTML = `<div class="field-hint">Sin notas coincidentes.</div>`;
        return;
      }
      wrap.innerHTML = items
        .map(
          (n) => `
          <div class="note-card" data-open-note="${SB.esc(n.path)}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
              <div class="note-card-title">${SB.esc(n.title)}</div>
              <button class="card-delete-btn vault-del-card" data-del-path="${SB.esc(n.path)}" type="button" title="Eliminar nota">Eliminar</button>
            </div>
            <div class="note-card-meta">${SB.esc(n.folder || "/")} · ${n.word_count || 0}p</div>
            <div class="field-hint" style="margin-top:6px;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical">${SB.esc(n.excerpt || "")}</div>
            ${
              (n.tags || []).length
                ? `<div class="pill-row note-card-tags">${(n.tags || [])
                    .slice(0, 5)
                    .map((t) => `<button type="button" class="mono-pill" data-tag-search="${SB.esc(t)}">#${SB.esc(t)}</button>`)
                    .join("")}</div>`
                : ""
            }
          </div>`
        )
        .join("");

      wrap.querySelectorAll(".vault-del-card").forEach((btn) => {
        btn.onclick = async (ev) => {
          ev.stopPropagation();
          await SB.deleteNoteWithConfirm(btn.dataset.delPath, () => loadCards(body.querySelector("#vault-search-inp").value.trim()));
        };
      });
    };

    await loadCards(initialQuery);
    let timer = null;
    body.querySelector("#vault-search-inp").oninput = (ev) => {
      clearTimeout(timer);
      timer = setTimeout(() => loadCards(ev.target.value.trim()), 140);
    };

    body.querySelector("#vault-cleanup-btn").onclick = async () => {
      const btn = body.querySelector("#vault-cleanup-btn");
      btn.disabled = true;
      try {
        const r = await SB.api("/api/vault/cleanup", { method: "POST" });
        SB.toast(
          `Bóveda organizada (${(r.moved || []).length} movidas, ${(r.removed_residuals || []).length} residuales, ${(r.removed_empty_dirs || []).length} vacías)`
        );
        await SB.refreshTopStatus();
        await loadCards(body.querySelector("#vault-search-inp").value.trim());
      } catch (err) {
        SB.toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    };

    body.querySelector("#vault-new-btn").onclick = () => {
      const editorBody = SB.openModal(
        "Nueva nota",
        `
        <div class="field-group"><label class="field-label">Ruta (.md)</label><input id="nn-path" class="mono-input" value="Notas/Conceptos/Nueva nota.md" /></div>
        <div class="field-group"><label class="field-label">Markdown</label><textarea id="nn-body" class="mono-textarea code" rows="12"># Nueva nota\n\n</textarea></div>
        <button id="nn-save" class="btn-mono-white btn-sm" type="button">Crear</button>
        `
      );
      editorBody.querySelector("#nn-save").onclick = async () => {
        const res = await SB.api("/api/notes", {
          method: "POST",
          body: {
            path: editorBody.querySelector("#nn-path").value.trim(),
            content: editorBody.querySelector("#nn-body").value,
            overwrite: false,
          },
        });
        SB.toast("Nota creada");
        await SB.refreshTopStatus();
        SB.openNoteModal(res.path);
      };
    };
  };

  /* ---- Note Reader / Editor Modal ---- */
  SB.openNoteModal = async function (relPath) {
    const body = SB.openModal(relPath, `<div class="skeleton" style="height:220px"></div>`);
    try {
      const data = await SB.api(`/api/notes/detail?path=${encodeURIComponent(relPath)}`);
      const n = data.note;

      const renderRead = () => {
        const tags = (n.tags || []).map((t) => `<span class="mono-pill">#${SB.esc(t)}</span>`).join("");
        const bl = (n.backlinks || [])
          .map((b) => `<button type="button" class="mono-pill" data-open-note="${SB.esc(b.path)}">${SB.esc(b.title)}</button>`)
          .join("");
        body.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
            <div class="pill-row" style="margin:0">${tags}</div>
            <div style="display:flex;gap:8px">
              <button id="nm-edit" class="btn-mono-outline btn-sm" type="button">Editar</button>
              <button id="nm-del" class="btn-mono-ghost btn-sm" type="button">Eliminar</button>
            </div>
          </div>
          ${SB.renderMarkdown(n.raw_content, { collapseAppendix: true })}
          ${bl ? `<div style="margin-top:16px;padding-top:12px;border-top:1px solid var(--border)"><div class="field-label" style="margin-bottom:6px">Backlinks</div><div class="pill-row">${bl}</div></div>` : ""}
        `;

        body.querySelector("#nm-edit").onclick = () => {
          body.innerHTML = `
            <textarea id="nm-raw" class="mono-textarea code" rows="18">${SB.esc(n.raw_content)}</textarea>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
              <button id="nm-cancel" class="btn-mono-ghost btn-sm" type="button">Cancelar</button>
              <button id="nm-save" class="btn-mono-white btn-sm" type="button">Guardar cambios</button>
            </div>
          `;
          body.querySelector("#nm-cancel").onclick = renderRead;
          body.querySelector("#nm-save").onclick = async () => {
            await SB.api("/api/notes", {
              method: "POST",
              body: { path: n.path, content: body.querySelector("#nm-raw").value, overwrite: true },
            });
            SB.toast("Guardado con copia de seguridad");
            SB.openNoteModal(n.path);
          };
        };

        body.querySelector("#nm-del").onclick = async () => {
          await SB.deleteNoteWithConfirm(n.path, () => SB.closeModal());
        };
      };
      renderRead();
    } catch (err) {
      body.innerHTML = `<div class="field-hint">${SB.esc(err.message)}</div>`;
    }
  };

  /* ---- Tools Hub Modal ---- */
  SB.openToolsModal = function () {
    const body = SB.openModal(
      "Herramientas del Segundo Cerebro",
      `
      <div class="tools-grid">
        <button class="tool-tile" data-tool="daily" type="button">
          <div class="tool-tile-title">Daily Note & Weekly Review</div>
          <div class="tool-tile-desc">Abrir memoria de hoy, resumir el día o generar informe semanal.</div>
        </button>
        <button class="tool-tile" data-tool="map" type="button">
          <div class="tool-tile-title">Mapa & Red de Relaciones IA</div>
          <div class="tool-tile-desc">Explorar el grafo interactivo, generar relaciones con IA y exportar .canvas.</div>
        </button>
        <button class="tool-tile" data-tool="study" type="button">
          <div class="tool-tile-title">Estudio & Lagunas</div>
          <div class="tool-tile-desc">Explicaciones por nivel, flashcards, tests y conceptos sin desarrollar.</div>
        </button>
        <button class="tool-tile" data-tool="projects" type="button">
          <div class="tool-tile-title">Proyectos y Tareas</div>
          <div class="tool-tile-desc">Gestionar proyectos Markdown, tareas y planes de trabajo IA.</div>
        </button>
        <button class="tool-tile" data-tool="ideas" type="button">
          <div class="tool-tile-title">Generador de Ideas</div>
          <div class="tool-tile-desc">Cruzar ámbitos distintos y rescatar ideas antiguas.</div>
        </button>
        <button class="tool-tile" data-tool="compiler" type="button">
          <div class="tool-tile-title">Compilador de Conocimiento</div>
          <div class="tool-tile-desc">Unificar varias notas en una guía estructurada con citas.</div>
        </button>
        <button class="tool-tile" data-tool="stats" type="button">
          <div class="tool-tile-title">Estadísticas Animadas</div>
          <div class="tool-tile-desc">Gráficos múltiples de evolución, radar CODE, calor y etiquetas.</div>
        </button>
        <button class="tool-tile" data-tool="history" type="button">
          <div class="tool-tile-title">Historial de Chats</div>
          <div class="tool-tile-desc">Retomar o eliminar conversaciones guardadas en SQLite.</div>
        </button>
      </div>
      `
    );

    body.querySelectorAll(".tool-tile").forEach((tile) => {
      tile.onclick = () => {
        const t = tile.dataset.tool;
        if (t === "daily") openDailyTool();
        else if (t === "map") {
          SB.closeModal();
          SB.switchStage("map");
        } else if (t === "stats") {
          SB.closeModal();
          SB.switchStage("stats");
        } else if (t === "study") openStudyTool();
        else if (t === "projects") openProjectsTool();
        else if (t === "ideas") openIdeasTool();
        else if (t === "compiler") openCompilerTool();
        else if (t === "history") openHistoryTool();
      };
    });
  };

  async function openDailyTool() {
    const today = new Date().toISOString().slice(0, 10);
    const body = SB.openModal(
      "Daily Note & Weekly Review",
      `
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <input id="d-date" class="mono-input" type="date" value="${today}" style="width:auto" />
        <button id="d-open" class="btn-mono-white btn-sm" type="button">Abrir / Crear Daily Note</button>
        <button id="d-sum" class="btn-mono-outline btn-sm" type="button">Resumen del día</button>
        <button id="d-week" class="btn-mono-outline btn-sm" type="button">Weekly Review</button>
      </div>
      <div id="d-out"></div>
      `
    );
    body.querySelector("#d-open").onclick = async () => {
      const r = await SB.api("/api/daily/open", { method: "POST", body: { date: body.querySelector("#d-date").value } });
      body.querySelector("#d-out").innerHTML = `<div class="field-hint" style="margin-bottom:8px">${SB.esc(r.path)}</div>${SB.renderMarkdown(r.content)}`;
      await SB.refreshTopStatus();
    };
    body.querySelector("#d-sum").onclick = async () => {
      const r = await SB.api("/api/daily/summary", { method: "POST", body: { date: body.querySelector("#d-date").value } });
      body.querySelector("#d-out").innerHTML = SB.renderMarkdown(r.summary);
    };
    body.querySelector("#d-week").onclick = async () => {
      const r = await SB.api("/api/weekly-review", { method: "POST", body: { use_ai: true } });
      body.querySelector("#d-out").innerHTML = `<div class="field-hint" style="margin-bottom:8px">${SB.esc(r.path)}</div>${SB.renderMarkdown(r.markdown)}`;
    };
  }

  function openStudyTool() {
    const body = SB.openModal(
      "Asistente de Estudio",
      `
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
        <input id="st-topic" class="mono-input" placeholder="Tema a estudiar..." style="flex:1" />
        <select id="st-level" class="mono-select" style="width:auto">
          <option value="principiante">Principiante</option>
          <option value="intermedio" selected>Intermedio</option>
          <option value="avanzado">Avanzado</option>
        </select>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button class="btn-mono-white btn-sm st-btn" data-act="explain" type="button">Explicar</button>
        <button class="btn-mono-outline btn-sm st-btn" data-act="flashcards" type="button">Flashcards</button>
        <button class="btn-mono-outline btn-sm st-btn" data-act="quiz" type="button">Test</button>
        <button class="btn-mono-outline btn-sm st-btn" data-act="learning_path" type="button">Ruta</button>
        <button class="btn-mono-ghost btn-sm st-btn" data-act="gaps" type="button">Detectar lagunas</button>
      </div>
      <div id="st-out"></div>
      `
    );

    body.querySelectorAll(".st-btn").forEach((btn) => {
      btn.onclick = async () => {
        const act = btn.dataset.act;
        const topic = body.querySelector("#st-topic").value.trim();
        if (act !== "gaps" && !topic) return SB.toast("Indica un tema");
        body.querySelector("#st-out").innerHTML = `<div class="skeleton" style="height:100px"></div>`;
        const res = await SB.api("/api/study/generate", {
          method: "POST",
          body: { action: act, topic, level: body.querySelector("#st-level").value },
        });
        SB.renderStudyOutputModal(`Estudio · ${topic || "Lagunas"}`, act, res, body.querySelector("#st-out"));
      };
    });
  }

  SB.renderStudyOutputModal = function (title, act, res, targetEl = null) {
    const out = targetEl || SB.openModal(title, "");
    if (act === "gaps") {
      const missing = (res.gaps?.missing_concepts || []).map((m) => `<span class="mono-pill">[[${SB.esc(m.concept)}]] (${m.mention_count})</span>`).join("");
      out.innerHTML = `<div class="field-label" style="margin-bottom:8px">Conceptos mencionados sin nota propia</div><div class="pill-row">${missing || "Ninguno"}</div>`;
      return;
    }
    if (act === "flashcards") {
      const cards = res.items || [];
      out.innerHTML = `<div class="flashcard-grid">${cards.map((c, i) => `<div class="flashcard" data-i="${i}"><span class="field-hint">Pregunta #${i + 1}</span><strong>${SB.esc(c.front)}</strong><span class="field-hint">${SB.esc(c.source || "")}</span></div>`).join("")}</div>`;
      out.querySelectorAll(".flashcard").forEach((card) => {
        let flipped = false;
        const c = cards[Number(card.dataset.i)];
        card.onclick = () => {
          flipped = !flipped;
          card.querySelector("strong").textContent = flipped ? c.back : c.front;
          card.querySelector("span").textContent = flipped ? "Respuesta" : `Pregunta #${Number(card.dataset.i) + 1}`;
        };
      });
      return;
    }
    if (act === "quiz") {
      const qs = res.items || [];
      if (!qs.length) {
        out.innerHTML = SB.renderMarkdown(res.markdown || "No se pudieron generar preguntas.");
        return;
      }
      out.innerHTML = `
        <div style="display:flex;flex-direction:column;gap:12px">
          ${qs
            .map(
              (q, qi) => `
              <div style="border:1px solid var(--border);border-radius:8px;padding:12px;background:var(--bg-elevated)">
                <div style="font-weight:600;margin-bottom:8px">${qi + 1}. ${SB.esc(q.question)}</div>
                ${(q.options || [])
                  .map(
                    (opt, oi) =>
                      `<label style="display:flex;gap:8px;align-items:center;margin:4px 0;cursor:pointer;font-size:13px">
                        <input type="radio" name="mq_${qi}" value="${oi}" style="width:auto" />
                        <span>${SB.esc(opt)}</span>
                      </label>`
                  )
                  .join("")}
                <div class="field-hint" id="mq_fb_${qi}" style="margin-top:6px"></div>
              </div>`
            )
            .join("")}
        </div>
        <button id="mq-grade" class="btn-mono-white btn-sm" style="margin-top:12px" type="button">Corregir test</button>
      `;
      out.querySelector("#mq-grade").onclick = () => {
        let score = 0;
        qs.forEach((q, qi) => {
          const picked = out.querySelector(`input[name="mq_${qi}"]:checked`);
          const fb = out.querySelector(`#mq_fb_${qi}`);
          const ok = picked && Number(picked.value) === Number(q.correct_index);
          if (ok) score++;
          fb.textContent = `${ok ? "Correcta" : "Incorrecta"} · ${q.explanation || ""}`;
          fb.style.color = ok ? "#FFFFFF" : "#9A9A9A";
        });
        SB.toast(`Puntuación: ${score}/${qs.length}`);
      };
      return;
    }
    out.innerHTML = SB.renderMarkdown(res.content || res.markdown || "");
  };

  async function openProjectsTool() {
    const body = SB.openModal("Proyectos", `<div class="skeleton" style="height:180px"></div>`);
    const res = await SB.api("/api/projects");
    const projects = res.projects || [];
    body.innerHTML = `
      <div style="display:flex;gap:8px;margin-bottom:14px">
        <input id="np-name" class="mono-input" placeholder="Nombre de nuevo proyecto..." />
        <button id="np-add" class="btn-mono-white btn-sm" type="button">+ Crear</button>
      </div>
      <div class="note-grid">
        ${projects.map((p) => `
          <div class="note-card">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
              <div class="note-card-title" data-open-note="${SB.esc(p.note_path)}" style="cursor:pointer">${SB.esc(p.name)}</div>
              <button class="card-delete-btn p-del-btn" data-path="${SB.esc(p.note_path)}" type="button">Eliminar</button>
            </div>
            <div class="note-card-meta" style="margin-bottom:8px">${SB.esc(p.status)} · ${p.completed_tasks}/${p.completed_tasks + p.pending_tasks} tareas</div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button class="btn-mono-outline btn-xs p-ai-btn" data-path="${SB.esc(p.note_path)}" data-act="next_steps" type="button">Próximos pasos</button>
              <button class="btn-mono-ghost btn-xs" data-open-note="${SB.esc(p.note_path)}" type="button">Abrir</button>
            </div>
          </div>`).join("") || `<div class="field-hint">No hay proyectos aún.</div>`}
      </div>
      <div id="p-ai-out" style="margin-top:14px"></div>
    `;
    body.querySelector("#np-add").onclick = async () => {
      const name = body.querySelector("#np-name").value.trim();
      if (!name) return;
      await SB.api("/api/projects", { method: "POST", body: { name } });
      SB.toast("Proyecto creado");
      openProjectsTool();
    };
    body.querySelectorAll(".p-del-btn").forEach((b) => {
      b.onclick = () => SB.deleteNoteWithConfirm(b.dataset.path, () => openProjectsTool());
    });
    body.querySelectorAll(".p-ai-btn").forEach((b) => {
      b.onclick = async () => {
        body.querySelector("#p-ai-out").innerHTML = `<div class="skeleton" style="height:80px"></div>`;
        const a = await SB.api("/api/projects/analyze", {
          method: "POST",
          body: { path: b.dataset.path, action: b.dataset.act },
        });
        body.querySelector("#p-ai-out").innerHTML = SB.renderMarkdown(a.analysis);
      };
    });
  }

  async function openIdeasTool() {
    const body = SB.openModal(
      "Generador de Ideas",
      `
      <div style="display:flex;gap:8px;margin-bottom:14px">
        <input id="id-focus" class="mono-input" placeholder="Enfoque opcional (ej: automatización + diseño)..." />
        <button id="id-gen" class="btn-mono-white btn-sm" type="button">Generar</button>
      </div>
      <div id="id-out"></div>
      `
    );
    body.querySelector("#id-gen").onclick = async () => {
      body.querySelector("#id-out").innerHTML = `<div class="skeleton" style="height:110px"></div>`;
      const r = await SB.api("/api/ideas/generate", {
        method: "POST",
        body: { focus_topic: body.querySelector("#id-focus").value.trim(), save_draft: true },
      });
      body.querySelector("#id-out").innerHTML = `${r.saved_path ? `<div class="field-hint" style="margin-bottom:8px">Guardado en ${SB.esc(r.saved_path)}</div>` : ""}${SB.renderMarkdown(r.content)}`;
    };
  }

  function openCompilerTool() {
    const body = SB.openModal(
      "Compilador de Conocimiento",
      `
      <div class="field-group"><label class="field-label">Título del documento</label><input id="cp-title" class="mono-input" placeholder="Ej: Guía completa de Python" /></div>
      <div class="field-group"><label class="field-label">Tema para reunir notas relacionadas</label><input id="cp-topic" class="mono-input" placeholder="Ej: Python APIs" /></div>
      <button id="cp-run" class="btn-mono-white btn-sm" type="button">Compilar en borrador</button>
      <div id="cp-out" style="margin-top:14px"></div>
      `
    );
    body.querySelector("#cp-run").onclick = async () => {
      body.querySelector("#cp-out").innerHTML = `<div class="skeleton" style="height:100px"></div>`;
      const r = await SB.api("/api/compiler/compile", {
        method: "POST",
        body: {
          title: body.querySelector("#cp-title").value.trim(),
          topic_query: body.querySelector("#cp-topic").value.trim(),
          save: true,
        },
      });
      body.querySelector("#cp-out").innerHTML = `<div class="field-hint" style="margin-bottom:8px">Guardado: ${SB.esc(r.saved_path)} (${r.source_count} fuentes)</div>${SB.renderMarkdown(r.markdown)}`;
    };
  }

  async function openHistoryTool() {
    const body = SB.openModal("Conversaciones guardadas", `<div class="skeleton" style="height:140px"></div>`);
    const data = await SB.api("/api/conversations");
    const convs = data.conversations || [];
    body.innerHTML = convs.length
      ? `<div class="note-grid">${convs
          .map(
            (c) => `<div class="note-card conv-pick" data-id="${SB.esc(c.id)}">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
                <div class="note-card-title">${SB.esc(c.title)}</div>
                <button class="card-delete-btn conv-del-btn" data-id="${SB.esc(c.id)}" type="button">Eliminar</button>
              </div>
              <div class="note-card-meta">${c.message_count} mensajes · ${SB.esc(c.updated_at.slice(0, 10))}</div>
            </div>`
          )
          .join("")}</div>`
      : `<div class="field-hint">No hay conversaciones guardadas todavía.</div>`;

    body.querySelectorAll(".conv-del-btn").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.stopPropagation();
        await SB.api(`/api/conversations/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
        if (SB.state.activeConvId === btn.dataset.id) SB.state.activeConvId = null;
        SB.toast("Conversación eliminada");
        openHistoryTool();
      };
    });

    body.querySelectorAll(".conv-pick").forEach((card) => {
      card.onclick = async () => {
        const res = await SB.api(`/api/conversations/${encodeURIComponent(card.dataset.id)}`);
        SB.state.activeConvId = res.conversation.id;
        await SB.switchStage("home");
        const stage = document.getElementById("result-stage");
        stage.classList.remove("hidden");
        stage.innerHTML = `<div class="chat-thread">${(res.conversation.messages || [])
          .map(
            (m) => `<div class="chat-entry ${m.role === "user" ? "user" : ""}">
              <div class="chat-entry-meta"><span>${m.role === "user" ? "Tú" : "SECOND BRAIN"}</span><span>${SB.esc(m.model || "")}</span></div>
              ${m.role === "user" ? SB.esc(m.content) : SB.renderMarkdown(m.content)}
            </div>`
          )
          .join("")}</div>`;
        SB.closeModal();
      };
    });
  }
})(window.SB);
