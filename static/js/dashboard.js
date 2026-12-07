/* =========================================================
   SECOND BRAIN AI — Animated Monochrome Statistics,
   Settings & Setup Wizard
   ========================================================= */

(function (SB) {
  "use strict";

  function animateNumbers(rootEl) {
    rootEl.querySelectorAll("[data-count-to]").forEach((el) => {
      const target = Number(el.dataset.countTo || 0);
      const duration = 680;
      const start = performance.now();
      const tick = (now) => {
        const p = Math.min(1, (now - start) / duration);
        const eased = 1 - Math.pow(1 - p, 3);
        el.textContent = Math.round(target * eased).toLocaleString("es-ES");
        if (p < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }

  function buildAnimatedTimelineSvg(pts) {
    if (!pts || !pts.length) {
      return `<div class="field-hint" style="padding:32px 0;text-align:center">Guarda una instantánea hoy para iniciar la curva de crecimiento.</div>`;
    }
    const w = 520, h = 170, padX = 24, padY = 22;
    const maxVal = Math.max(1, ...pts.map((p) => p.total_notes));
    const coords = pts.map((p, idx) => {
      const x = pts.length === 1 ? w / 2 : padX + (idx * (w - padX * 2)) / (pts.length - 1);
      const y = h - padY - (p.total_notes / maxVal) * (h - padY * 2);
      return { x, y, p };
    });
    const linePts = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
    const areaPts = `${coords[0].x.toFixed(1)},${h - padY} ${linePts} ${coords[coords.length - 1].x.toFixed(1)},${h - padY}`;

    return `
      <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:175px;overflow:visible">
        <defs>
          <linearGradient id="monoAreaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.24"/>
            <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.0"/>
          </linearGradient>
        </defs>
        <line x1="${padX}" y1="${h - padY}" x2="${w - padX}" y2="${h - padY}" stroke="#222222" stroke-width="1"/>
        <polygon points="${areaPts}" fill="url(#monoAreaGrad)" />
        <polyline class="svg-draw-line" fill="none" stroke="#FFFFFF" stroke-width="2.2" points="${linePts}" />
        ${coords
          .map(
            (c) => `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4" fill="#000000" stroke="#FFFFFF" stroke-width="1.8">
              <title>${SB.esc(c.p.snapshot_date)}: ${c.p.total_notes} notas · ${c.p.total_words} palabras</title>
            </circle>`
          )
          .join("")}
      </svg>
      <div class="field-hint">Último registro: ${SB.esc(pts[pts.length - 1].snapshot_date)} (${pts[pts.length - 1].total_notes} notas)</div>
    `;
  }

  function buildRadarSvg(radar) {
    if (!radar || !radar.length) return "";
    const size = 230, cx = size / 2, cy = size / 2, rMax = 74;
    const count = radar.length;
    const pt = (idx, ratio) => {
      const a = (2 * Math.PI * idx) / count - Math.PI / 2;
      return [cx + Math.cos(a) * rMax * ratio, cy + Math.sin(a) * rMax * ratio];
    };

    const rings = [0.25, 0.5, 0.75, 1.0].map((ratio) => {
      const poly = radar.map((_, i) => pt(i, ratio).map((v) => v.toFixed(1)).join(",")).join(" ");
      return `<polygon points="${poly}" fill="none" stroke="#222222" stroke-width="1"/>`;
    }).join("");

    const spokes = radar.map((_, i) => {
      const [x, y] = pt(i, 1.0);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#1D1D1D" stroke-width="1"/>`;
    }).join("");

    const dataPts = radar.map((d, i) => pt(i, Math.max(0.08, d.value / 100)).map((v) => v.toFixed(1)).join(",")).join(" ");

    const labels = radar.map((d, i) => {
      const [lx, ly] = pt(i, 1.24);
      return `<text x="${lx.toFixed(1)}" y="${(ly + 4).toFixed(1)}" text-anchor="middle" fill="#A3A3A3" font-size="10">${SB.esc(d.axis)} (${d.value}%)</text>`;
    }).join("");

    return `
      <svg viewBox="0 0 ${size} ${size}" style="width:100%;max-height:220px">
        ${rings}${spokes}
        <polygon class="radar-poly" points="${dataPts}" fill="rgba(255,255,255,0.16)" stroke="#FFFFFF" stroke-width="2"/>
        ${labels}
      </svg>
    `;
  }

  function buildDonutSvg(items, totalLabel) {
    if (!items || !items.length) {
      return `<div class="field-hint" style="padding:32px 0;text-align:center">Sin datos clasificados aún.</div>`;
    }
    const shades = ["#FFFFFF", "#CCCCCC", "#999999", "#6B6B6B", "#474747", "#2E2E2E"];
    const total = Math.max(1, items.reduce((a, b) => a + b.count, 0));
    const r = 54, circ = 2 * Math.PI * r;
    let offset = 0;

    const segs = items.slice(0, 6).map((item, idx) => {
      const len = (item.count / total) * circ;
      const stroke = shades[idx % shades.length];
      const segHtml = `<circle class="donut-seg" cx="75" cy="75" r="${r}" fill="none" stroke="${stroke}" stroke-width="12" stroke-dasharray="0 ${circ.toFixed(2)}" data-target-dash="${len.toFixed(2)} ${(circ - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 75 75)"><title>${SB.esc(item.category || item.kind)}: ${item.count}</title></circle>`;
      offset += len;
      return segHtml;
    }).join("");

    const legend = items.slice(0, 6).map((item, idx) => `
      <div style="display:flex;align-items:center;justify-content:space-between;font-size:12px;margin-bottom:5px">
        <span style="display:flex;align-items:center;gap:7px">
          <span style="width:8px;height:8px;border-radius:2px;background:${shades[idx % shades.length]}"></span>
          <span>${SB.esc(item.category || item.kind)}</span>
        </span>
        <span class="field-hint">${item.count}</span>
      </div>
    `).join("");

    return `
      <div style="display:grid;grid-template-columns:155px 1fr;gap:14px;align-items:center">
        <svg viewBox="0 0 150 150" style="width:150px;height:150px">
          <circle cx="75" cy="75" r="${r}" fill="none" stroke="#161616" stroke-width="12"/>
          ${segs}
          <text x="75" y="73" text-anchor="middle" fill="#FFFFFF" font-size="18" font-weight="600">${total}</text>
          <text x="75" y="89" text-anchor="middle" fill="#777777" font-size="10">${SB.esc(totalLabel)}</text>
        </svg>
        <div>${legend}</div>
      </div>
    `;
  }

  SB.renderStatsStage = async function () {
    const stage = document.getElementById("stage-stats");
    if (!stage) return;
    stage.innerHTML = `<div class="skeleton" style="height:340px"></div>`;

    try {
      const data = await SB.api("/api/analytics");
      const s = data.summary;
      const maxTag = Math.max(1, ...(data.top_tags || []).map((t) => t.count));
      const maxConcept = Math.max(1, ...(data.top_concepts || []).map((c) => c.backlinks));
      const heatmap = data.activity_heatmap || [];
      const maxHeat = Math.max(1, ...heatmap.map((h) => h.count));

      stage.innerHTML = `
        <div class="stage-bar">
          <div>
            <h2>Estadísticas del Segundo Cerebro</h2>
            <div class="field-hint">Métricas en tiempo real calculadas directamente desde tu bóveda e índice SQLite.</div>
          </div>
          <div class="stage-toolbar">
            <button id="stats-snapshot-btn" class="btn-mono-outline btn-sm" type="button">Guardar instantánea de hoy</button>
            <button id="stats-refresh-btn" class="btn-mono-white btn-sm" type="button">Actualizar</button>
          </div>
        </div>

        <div class="stats-kpi-grid">
          <div class="stats-card">
            <div class="field-label">Notas indexadas</div>
            <div class="kpi-num" data-count-to="${s.total_notes}">0</div>
            <div class="field-hint">+${s.new_notes_7d} nuevas · ${s.modified_notes_7d} editadas (7d)</div>
          </div>
          <div class="stats-card">
            <div class="field-label">Palabras de conocimiento</div>
            <div class="kpi-num" data-count-to="${s.total_words}">0</div>
            <div class="field-hint">${s.inbox_unprocessed} en inbox · ${s.ai_drafts} borradores</div>
          </div>
          <div class="stats-card">
            <div class="field-label">Conexiones & Red IA</div>
            <div class="kpi-num" data-count-to="${s.total_links + (s.ai_relations || 0)}">0</div>
            <div class="field-hint">${s.total_links} wikilinks · ${s.ai_relations || 0} enlaces IA · ${s.orphan_notes} huérfanas</div>
          </div>
          <div class="stats-card">
            <div class="field-label">Proyectos y Tareas</div>
            <div class="kpi-num" data-count-to="${s.active_projects}">0</div>
            <div class="field-hint">${s.completed_tasks} hechas · ${s.pending_tasks} pendientes</div>
          </div>
        </div>

        <div class="stats-grid-2">
          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Evolución temporal de la bóveda</h3>
              <span class="field-hint">${(data.timeline || []).length} registros</span>
            </div>
            ${buildAnimatedTimelineSvg(data.timeline || [])}
          </div>

          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Equilibrio CODE & Zettelkasten</h3>
              <span class="field-hint">Salud estructural</span>
            </div>
            ${buildRadarSvg(data.code_radar || [])}
          </div>
        </div>

        <div class="stats-grid-2">
          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Distribución por categorías</h3>
              <span class="field-hint">PARA + Zettelkasten</span>
            </div>
            ${buildDonutSvg(data.categories || [], "notas")}
          </div>

          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Mapa de calor de actividad (12 semanas)</h3>
              <span class="field-hint">Menos ■ ■ ■ ■ Más</span>
            </div>
            <div class="heatmap-grid" id="stats-heatmap">
              ${heatmap
                .map((h) => {
                  const ratio = h.count / maxHeat;
                  const lvl = h.count === 0 ? 0 : ratio > 0.75 ? 4 : ratio > 0.45 ? 3 : ratio > 0.2 ? 2 : 1;
                  return `<div class="heat-cell lvl-${lvl}" title="${SB.esc(h.date)}: ${h.count} notas activas"></div>`;
                })
                .join("")}
            </div>
          </div>
        </div>

        <div class="stats-grid-2">
          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Etiquetas más usadas</h3>
              <span class="field-hint">Top ${(data.top_tags || []).length}</span>
            </div>
            ${
              (data.top_tags || [])
                .map(
                  (t) => `<div class="anim-bar-row tag-jump" data-tag="${SB.esc(t.tag)}">
                    <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">#${SB.esc(t.tag)}</span>
                    <div class="anim-bar-track"><div class="anim-bar-fill" data-width="${(t.count / maxTag) * 100}%"></div></div>
                    <span style="text-align:right;color:var(--text-secondary)">${t.count}</span>
                  </div>`
                )
                .join("") || `<div class="field-hint">Sin etiquetas registradas aún.</div>`
            }
          </div>

          <div class="stats-card">
            <div class="chart-head">
              <h3 class="chart-title">Conceptos centrales y tipos</h3>
              <span class="field-hint">Más referenciados</span>
            </div>
            ${
              (data.top_concepts || [])
                .map(
                  (c) => `<div class="anim-bar-row" data-open-note="${SB.esc(c.path)}">
                    <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${SB.esc(c.title)}</span>
                    <div class="anim-bar-track"><div class="anim-bar-fill" data-width="${(c.backlinks / maxConcept) * 100}%"></div></div>
                    <span style="text-align:right;color:var(--text-secondary)">${c.backlinks}</span>
                  </div>`
                )
                .join("") || buildDonutSvg(data.media_breakdown || [], "tipos")
            }
          </div>
        </div>
      `;

      // Trigger smooth staggered animations on next frame
      animateNumbers(stage);
      requestAnimationFrame(() => {
        stage.querySelectorAll(".anim-bar-fill").forEach((bar, i) => {
          setTimeout(() => {
            bar.style.width = bar.dataset.width || "0%";
          }, i * 35);
        });
        stage.querySelectorAll(".donut-seg").forEach((seg, i) => {
          setTimeout(() => {
            seg.setAttribute("stroke-dasharray", seg.dataset.targetDash || "0 999");
          }, i * 70);
        });
        stage.querySelectorAll(".heat-cell").forEach((cell, i) => {
          setTimeout(() => cell.classList.add("visible"), Math.min(450, i * 4));
        });
      });

      stage.querySelector("#stats-refresh-btn").onclick = () => SB.renderStatsStage();
      stage.querySelector("#stats-snapshot-btn").onclick = async () => {
        await SB.api("/api/analytics/snapshot", { method: "POST" });
        SB.toast("Instantánea guardada");
        SB.renderStatsStage();
      };
      stage.querySelectorAll(".tag-jump").forEach((row) => {
        row.onclick = () => SB.openVaultModal(row.dataset.tag);
      });
    } catch (err) {
      stage.innerHTML = `<div class="field-hint">${SB.esc(err.message)}</div>`;
    }
  };

  /* =========================================================
     Setup Wizard & Settings Modal
     ========================================================= */
  SB.openSetupWizard = async function () {
    let cfg = SB.state.config || {};
    try {
      const fresh = await SB.api("/api/config");
      if (fresh?.config) {
        cfg = fresh.config;
        SB.state.config = cfg;
      }
    } catch (_) {}

    const missing = Array.isArray(cfg.missing_fields) ? cfg.missing_fields : [];
    const missingSet = new Set(missing.map((m) => m.key));
    const advancedKeys = [
      "openrouter_fallback_model",
      "flask_host",
      "flask_port",
      "ai_max_tokens",
      "ai_temperature",
      "embeddings_backend",
      "daily_settings",
      "search_settings",
      "permission_settings",
      "automations",
    ];
    const openAdvancedByDefault = advancedKeys.some((k) => missingSet.has(k));

    const alertHtml = missing.length
      ? `
      <div class="setup-alert-box" id="wiz-missing-banner">
        <div class="setup-alert-title">Se detectaron datos pendientes o inválidos en <code>${SB.esc(cfg.config_file || "config.json")}</code></div>
        <ul class="setup-alert-list">
          ${missing.map((m) => `<li><strong>${SB.esc(m.label)}</strong>: ${SB.esc(m.reason)}</li>`).join("")}
        </ul>
      </div>`
      : `<p class="field-hint" style="margin-top:0">Conecta tu bóveda de Obsidian, tu API Key de OpenRouter y los parámetros del sistema. Toda la configuración se guarda de forma portable en <code>${SB.esc(cfg.config_file || "config.json")}</code>.</p>`;

    const body = SB.openModal(
      "Configuración de SECOND BRAIN AI",
      `
      ${alertHtml}
      <div class="field-group">
        <label class="field-label">1. Ruta de la bóveda de Obsidian *</label>
        <div class="input-action-row">
          <input id="wiz-vault" class="mono-input ${missingSet.has("obsidian_vault_path") ? "field-missing" : ""}" type="text" value="${SB.esc(cfg.obsidian_vault_path || "")}" placeholder="Ej: C:\\Users\\TuUsuario\\Documents\\MiBoveda" />
          <button id="wiz-check-path" class="btn-mono-outline btn-sm" type="button">Comprobar</button>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span id="wiz-vault-hint" class="field-hint" style="margin:0">Introduce la ruta completa de la carpeta de tu bóveda.</span>
          <label style="display:flex;align-items:center;gap:6px;font-size:11px;color:var(--text-secondary);cursor:pointer">
            <input id="wiz-create-vault" type="checkbox" style="width:auto" /> Crear carpeta si no existe
          </label>
        </div>
      </div>

      <div class="field-group">
        <label class="field-label">2. API Key de OpenRouter * ${cfg.openrouter_configured ? `(actual: ${SB.esc(cfg.openrouter_key_masked)})` : ""}</label>
        <div class="input-action-row">
          <input id="wiz-key" class="mono-input ${missingSet.has("openrouter_api_key") ? "field-missing" : ""}" type="password" placeholder="${cfg.openrouter_configured ? "sk-or-v1-... (vacío para conservar la actual)" : "sk-or-v1-... (obligatoria para funciones con IA)"}" />
          <button id="wiz-toggle-key" class="btn-mono-ghost btn-sm" type="button">Mostrar</button>
        </div>
      </div>

      <div class="field-group">
        <label class="field-label">3. Modelo principal de IA</label>
        <select id="wiz-model" class="mono-select ${missingSet.has("openrouter_model") ? "field-missing" : ""}"><option value="${SB.esc(cfg.openrouter_model || "auto")}">${SB.esc(SB.shortModelLabel(cfg.openrouter_model || "auto"))}</option></select>
      </div>

      <details id="wiz-advanced" class="setup-advanced" ${openAdvancedByDefault ? "open" : ""}>
        <summary>Todos los parámetros del programa (config.json)</summary>
        <div class="field-group">
          <label class="field-label">Modelo alternativo (respaldo)</label>
          <select id="wiz-fallback" class="mono-select ${missingSet.has("openrouter_fallback_model") ? "field-missing" : ""}">
            <option value="${SB.esc(cfg.openrouter_fallback_model || "nvidia/nemotron-3.5-lightning:free")}">${SB.esc(SB.shortModelLabel(cfg.openrouter_fallback_model || "nvidia/nemotron-3.5-lightning:free"))}</option>
          </select>
        </div>
        <div class="setup-grid-2">
          <div class="field-group">
            <label class="field-label">Host servidor local</label>
            <input id="wiz-host" class="mono-input ${missingSet.has("flask_host") ? "field-missing" : ""}" type="text" value="${SB.esc(cfg.flask_host || "127.0.0.1")}" />
          </div>
          <div class="field-group">
            <label class="field-label">Puerto servidor local</label>
            <input id="wiz-port" class="mono-input ${missingSet.has("flask_port") ? "field-missing" : ""}" type="number" min="1" max="65535" value="${SB.esc(String(cfg.flask_port ?? 5000))}" />
          </div>
          <div class="field-group">
            <label class="field-label">Tokens máximos IA</label>
            <input id="wiz-max-tokens" class="mono-input ${missingSet.has("ai_max_tokens") ? "field-missing" : ""}" type="number" min="256" max="32768" value="${SB.esc(String(cfg.ai_max_tokens ?? 2048))}" />
          </div>
          <div class="field-group">
            <label class="field-label">Temperatura IA (0.0 – 1.5)</label>
            <input id="wiz-temp" class="mono-input ${missingSet.has("ai_temperature") ? "field-missing" : ""}" type="number" min="0" max="1.5" step="0.05" value="${SB.esc(String(cfg.ai_temperature ?? 0.3))}" />
          </div>
          <div class="field-group">
            <label class="field-label">Motor de embeddings</label>
            <select id="wiz-emb" class="mono-select ${missingSet.has("embeddings_backend") ? "field-missing" : ""}">
              <option value="auto" ${(cfg.embeddings_backend || "auto") === "auto" ? "selected" : ""}>auto (recomendado)</option>
              <option value="local_hash" ${cfg.embeddings_backend === "local_hash" ? "selected" : ""}>local_hash (ligero sin dependencias)</option>
              <option value="sentence_transformers" ${cfg.embeddings_backend === "sentence_transformers" ? "selected" : ""}>sentence_transformers</option>
            </select>
          </div>
          <div class="field-group">
            <label class="field-label">Carpeta de Daily Notes</label>
            <input id="wiz-daily-folder" class="mono-input ${missingSet.has("daily_settings") ? "field-missing" : ""}" type="text" value="${SB.esc(cfg.daily_settings?.folder || "Diario")}" />
          </div>
        </div>
      </details>

      <div id="wiz-status" class="field-hint" style="margin-bottom:12px"></div>
      <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <button id="wiz-test" class="btn-mono-outline btn-sm" type="button">Probar conexión OpenRouter</button>
        <button id="wiz-save" class="btn-mono-white btn-sm" type="button">Guardar e indexar</button>
      </div>
      `
    );

    try {
      const mRes = await SB.getModels();
      const sel = body.querySelector("#wiz-model");
      const fbSel = body.querySelector("#wiz-fallback");
      sel.innerHTML = SB.buildModelOptionsHtml(mRes.models || [], { includeAuto: true });
      sel.value = cfg.openrouter_model || "auto";
      fbSel.innerHTML = SB.buildModelOptionsHtml(mRes.models || [], { includeAuto: false });
      fbSel.value = cfg.openrouter_fallback_model || "nvidia/nemotron-3.5-lightning:free";
    } catch (_) {}

    const keyInp = body.querySelector("#wiz-key");
    const toggleKeyBtn = body.querySelector("#wiz-toggle-key");
    toggleKeyBtn.onclick = () => {
      const isHidden = keyInp.type === "password";
      keyInp.type = isHidden ? "text" : "password";
      toggleKeyBtn.textContent = isHidden ? "Ocultar" : "Mostrar";
    };

    const verifyVaultPath = async () => {
      const hint = body.querySelector("#wiz-vault-hint");
      const vaultVal = body.querySelector("#wiz-vault").value.trim();
      if (!vaultVal) {
        hint.textContent = "Introduce la ruta completa de la carpeta de tu bóveda.";
        return false;
      }
      try {
        const res = await SB.api("/api/setup/check-path", {
          method: "POST",
          body: { obsidian_vault_path: vaultVal },
        });
        hint.textContent = res.message || "";
        return Boolean(res.valid);
      } catch (err) {
        hint.textContent = err.message;
        return false;
      }
    };

    body.querySelector("#wiz-check-path").onclick = verifyVaultPath;
    if (cfg.obsidian_vault_path) {
      verifyVaultPath();
    }

    body.querySelector("#wiz-test").onclick = async () => {
      const status = body.querySelector("#wiz-status");
      status.textContent = "Verificando conexión con OpenRouter...";
      try {
        const key = keyInp.value.trim();
        const res = await SB.api("/api/setup/test-connection", {
          method: "POST",
          body: key ? { openrouter_api_key: key } : {},
        });
        const rem = res.free_model_daily_requests?.remaining ?? "N/D";
        status.textContent = `Conexión correcta · Peticiones gratuitas restantes hoy: ${rem}`;
      } catch (err) {
        status.textContent = err.message;
      }
    };

    body.querySelector("#wiz-save").onclick = async () => {
      const status = body.querySelector("#wiz-status");
      const vaultPath = body.querySelector("#wiz-vault").value.trim();
      const createVaultDir = Boolean(body.querySelector("#wiz-create-vault").checked);
      const key = keyInp.value.trim();
      const portVal = Number(body.querySelector("#wiz-port").value);
      const maxTokVal = Number(body.querySelector("#wiz-max-tokens").value);
      const tempVal = Number(body.querySelector("#wiz-temp").value);

      if (!vaultPath) {
        status.textContent = "Debes indicar la ruta de tu bóveda de Obsidian.";
        body.querySelector("#wiz-vault").focus();
        return;
      }
      if (!key && !cfg.openrouter_configured) {
        status.textContent = "Debes introducir una API Key de OpenRouter válida.";
        keyInp.focus();
        return;
      }
      if (!Number.isInteger(portVal) || portVal < 1 || portVal > 65535) {
        status.textContent = "El puerto debe estar entre 1 y 65535.";
        body.querySelector("#wiz-port").focus();
        return;
      }

      const saveBtn = body.querySelector("#wiz-save");
      saveBtn.disabled = true;
      status.textContent = "Guardando config.json e indexando bóveda...";

      const payload = {
        obsidian_vault_path: vaultPath,
        create_vault_dir: createVaultDir,
        openrouter_model: body.querySelector("#wiz-model").value || "auto",
        openrouter_fallback_model: body.querySelector("#wiz-fallback").value || cfg.openrouter_fallback_model,
        flask_host: body.querySelector("#wiz-host").value.trim() || "127.0.0.1",
        flask_port: portVal,
        ai_max_tokens: Number.isFinite(maxTokVal) ? maxTokVal : 2048,
        ai_temperature: Number.isFinite(tempVal) ? tempVal : 0.3,
        embeddings_backend: body.querySelector("#wiz-emb").value || "auto",
        daily_settings: {
          ...(cfg.daily_settings || {}),
          folder: body.querySelector("#wiz-daily-folder").value.trim() || "Diario",
        },
        run_index: true,
      };
      if (key) payload.openrouter_api_key = key;

      try {
        const res = await SB.api("/api/config", { method: "POST", body: payload });
        SB.closeModal();
        SB.toast(
          res.restart_required
            ? "config.json guardado. Reinicia el servidor para aplicar el nuevo host/puerto."
            : "Configuración guardada en config.json e índice actualizado"
        );
        await SB.refreshTopStatus();
        await SB.populateOmniModelSelect();
      } catch (err) {
        status.textContent = err.message;
        SB.toast(err.message, "error");
      } finally {
        saveBtn.disabled = false;
      }
    };
  };

  SB.openSettingsModal = async function () {
    const body = SB.openModal("Ajustes", `<div class="skeleton" style="height:220px"></div>`);
    try {
      const [cfgRes, modelsRes, autoRes] = await Promise.all([
        SB.api("/api/config"),
        SB.getModels(),
        SB.api("/api/automations"),
      ]);
      const cfg = cfgRes.config;
      const models = modelsRes.models || [];
      const taskRecs = modelsRes.task_recommendations || [];
      const toggles = autoRes.toggles || {};
      const searchCfg = cfgRes.search_settings || cfg.search_settings || {};
      const permCfg = cfgRes.permission_settings || cfg.permission_settings || {};
      const dailyCfg = cfgRes.daily_settings || cfg.daily_settings || {};

      const primaryOpts = SB.buildModelOptionsHtml(models, { includeAuto: true });
      const fallbackOpts = SB.buildModelOptionsHtml(models, { includeAuto: false });
      const recSummary = taskRecs
        .map((t) => `<div style="display:flex;justify-content:space-between;gap:8px;font-size:11px;padding:3px 0;border-bottom:1px solid #161616"><span>${SB.esc(t.label)}</span><code style="color:var(--text-white)">${SB.esc(t.primary)}</code></div>`)
        .join("");

      body.innerHTML = `
        <div class="field-group">
          <label class="field-label">Bóveda de Obsidian</label>
          <input id="set-vault" class="mono-input" type="text" value="${SB.esc(cfg.obsidian_vault_path)}" />
        </div>
        <div class="field-group">
          <label class="field-label">API Key de OpenRouter (actual: ${SB.esc(cfg.openrouter_key_masked || "no configurada")})</label>
          <input id="set-key" class="mono-input" type="password" placeholder="Nueva clave solo si deseas cambiarla" />
        </div>
        <div class="field-group">
          <label class="field-label">Modelo principal</label>
          <select id="set-model" class="mono-select">${primaryOpts}</select>
          ${recSummary ? `<div id="set-auto-guide" style="margin-top:8px;padding:8px 10px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--bg-black)"><div class="field-hint" style="margin:0 0 4px">Selección automática por especialidad:</div>${recSummary}</div>` : ""}
        </div>
        <div class="field-group">
          <label class="field-label">Modelo alternativo (respaldo)</label>
          <select id="set-fallback" class="mono-select">${fallbackOpts}</select>
        </div>

        <details class="setup-advanced">
          <summary>Parámetros avanzados en config.json (${SB.esc(cfg.config_file || "config.json")})</summary>
          <div class="setup-grid-2">
            <div class="field-group">
              <label class="field-label">Host local</label>
              <input id="set-host" class="mono-input" type="text" value="${SB.esc(cfg.flask_host || "127.0.0.1")}" />
            </div>
            <div class="field-group">
              <label class="field-label">Puerto local</label>
              <input id="set-port" class="mono-input" type="number" min="1" max="65535" value="${SB.esc(String(cfg.flask_port ?? 5000))}" />
            </div>
            <div class="field-group">
              <label class="field-label">Tokens máximos IA</label>
              <input id="set-max-tokens" class="mono-input" type="number" min="256" max="32768" value="${SB.esc(String(cfg.ai_max_tokens ?? 2048))}" />
            </div>
            <div class="field-group">
              <label class="field-label">Temperatura IA</label>
              <input id="set-temp" class="mono-input" type="number" min="0" max="1.5" step="0.05" value="${SB.esc(String(cfg.ai_temperature ?? 0.3))}" />
            </div>
            <div class="field-group">
              <label class="field-label">Embeddings</label>
              <select id="set-emb" class="mono-select">
                <option value="auto" ${(cfg.embeddings_backend || "auto") === "auto" ? "selected" : ""}>auto</option>
                <option value="local_hash" ${cfg.embeddings_backend === "local_hash" ? "selected" : ""}>local_hash</option>
                <option value="sentence_transformers" ${cfg.embeddings_backend === "sentence_transformers" ? "selected" : ""}>sentence_transformers</option>
              </select>
            </div>
            <div class="field-group">
              <label class="field-label">Carpeta Daily Notes</label>
              <input id="set-daily-folder" class="mono-input" type="text" value="${SB.esc(dailyCfg.folder || "Diario")}" />
            </div>
          </div>
          <div class="switch-row">
            <span style="font-size:12px">Búsqueda semántica híbrida</span>
            <input type="checkbox" id="set-enable-semantic" ${searchCfg.enable_semantic !== false ? "checked" : ""} style="width:auto" />
          </div>
          <div class="switch-row">
            <span style="font-size:12px">Confirmar antes de sobrescribir notas</span>
            <input type="checkbox" id="set-confirm-overwrite" ${permCfg.require_confirm_overwrite !== false ? "checked" : ""} style="width:auto" />
          </div>
          <div class="switch-row">
            <span style="font-size:12px">Confirmar acciones destructivas / eliminaciones del agente</span>
            <input type="checkbox" id="set-confirm-destructive" ${permCfg.require_confirm_destructive !== false ? "checked" : ""} style="width:auto" />
          </div>
        </details>

        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px">
          <button id="set-save" class="btn-mono-white btn-sm" type="button">Guardar</button>
          <button id="set-test" class="btn-mono-outline btn-sm" type="button">Probar OpenRouter</button>
          <button id="set-init-para" class="btn-mono-outline btn-sm" type="button">Crear estructura limpia</button>
          <button id="set-cleanup-vault" class="btn-mono-outline btn-sm" type="button">Organizar y limpiar bóveda</button>
          <button id="set-rebuild" class="btn-mono-ghost btn-sm" type="button">Reconstruir índice</button>
        </div>

        <div class="field-label" style="margin-bottom:6px">Automatizaciones</div>
        ${[
          ["auto_index_on_change", "Indexación automática en tiempo real (watchdog)"],
          ["auto_daily_note", "Crear Daily Note diaria automáticamente"],
          ["auto_weekly_review", "Generar Weekly Review semanal automáticamente"],
          ["auto_connection_scan", "Detectar conexiones en segundo plano"],
          ["auto_snapshot", "Registrar instantánea histórica automática"],
        ]
          .map(
            ([k, lbl]) => `
            <div class="switch-row">
              <span style="font-size:12px">${SB.esc(lbl)}</span>
              <input type="checkbox" class="set-auto-cb" data-key="${k}" ${toggles[k] ? "checked" : ""} style="width:auto" />
            </div>`
          )
          .join("")}
      `;

      body.querySelector("#set-model").value = cfg.openrouter_model || "auto";
      body.querySelector("#set-fallback").value = cfg.openrouter_fallback_model;

      body.querySelector("#set-save").onclick = async () => {
        const payload = {
          obsidian_vault_path: body.querySelector("#set-vault").value.trim(),
          openrouter_model: body.querySelector("#set-model").value,
          openrouter_fallback_model: body.querySelector("#set-fallback").value,
          flask_host: body.querySelector("#set-host").value.trim() || "127.0.0.1",
          flask_port: Number(body.querySelector("#set-port").value) || 5000,
          ai_max_tokens: Number(body.querySelector("#set-max-tokens").value) || 2048,
          ai_temperature: Number(body.querySelector("#set-temp").value),
          embeddings_backend: body.querySelector("#set-emb").value || "auto",
          daily_settings: {
            folder: body.querySelector("#set-daily-folder").value.trim() || "Diario",
          },
          search_settings: {
            enable_semantic: Boolean(body.querySelector("#set-enable-semantic").checked),
          },
          permission_settings: {
            require_confirm_overwrite: Boolean(body.querySelector("#set-confirm-overwrite").checked),
            require_confirm_destructive: Boolean(body.querySelector("#set-confirm-destructive").checked),
          },
        };
        const key = body.querySelector("#set-key").value.trim();
        if (key) payload.openrouter_api_key = key;
        try {
          const res = await SB.api("/api/config", { method: "POST", body: payload });
          SB.toast(
            res.restart_required
              ? "Ajustes guardados en config.json. Reinicia el servidor para aplicar el nuevo puerto/host."
              : "Ajustes guardados en config.json"
          );
          await SB.refreshTopStatus();
          await SB.populateOmniModelSelect();
        } catch (err) {
          SB.toast(err.message, "error");
        }
      };

      body.querySelector("#set-test").onclick = async () => {
        try {
          const r = await SB.api("/api/setup/test-connection", { method: "POST", body: {} });
          const rem = r.free_model_daily_requests?.remaining ?? "N/D";
          SB.toast(`OpenRouter OK · Restantes hoy: ${rem}`);
        } catch (err) {
          SB.toast(err.message, "error");
        }
      };

      body.querySelector("#set-init-para").onclick = async () => {
        const r = await SB.api("/api/setup/init-structure", { method: "POST" });
        SB.toast(`Estructura verificada (${r.created_folders.length} carpetas nuevas)`);
      };

      body.querySelector("#set-cleanup-vault").onclick = async () => {
        const btn = body.querySelector("#set-cleanup-vault");
        btn.disabled = true;
        try {
          const r = await SB.api("/api/vault/cleanup", { method: "POST" });
          SB.toast(
            `Bóveda organizada: ${(r.moved || []).length} movidas, ${(r.removed_residuals || []).length} residuales eliminados, ${(r.removed_empty_dirs || []).length} carpetas vacías quitadas`
          );
          await SB.refreshTopStatus();
        } catch (err) {
          SB.toast(err.message, "error");
        } finally {
          btn.disabled = false;
        }
      };

      body.querySelector("#set-rebuild").onclick = async () => {
        const r = await SB.api("/api/index/rebuild", { method: "POST" });
        SB.toast(`Índice reconstruido (${r.stats.total_files} archivos)`);
        await SB.refreshTopStatus();
      };

      body.querySelectorAll(".set-auto-cb").forEach((cb) => {
        cb.onchange = async () => {
          await SB.api("/api/automations/toggles", {
            method: "POST",
            body: { [cb.dataset.key]: cb.checked },
          });
          SB.toast("Automatización actualizada");
        };
      });
    } catch (err) {
      body.innerHTML = `<div class="field-hint">${SB.esc(err.message)}</div>`;
    }
  };
})(window.SB);
