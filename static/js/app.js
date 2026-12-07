/* =========================================================
   SECOND BRAIN AI — Monochrome Core, Markdown & Voice VAD
   ========================================================= */

window.SB = window.SB || {};

(function (SB) {
  "use strict";

  const STORAGE_KEY = "sb_workspace_v1";

  SB.state = {
    config: window.__INITIAL_CONFIG__ || {},
    models: [],
    taskRecommendations: [],
    activeConvId: null,
    activeStage: "home",
    vaultRevision: window.__INITIAL_STATUS__?.revision ?? null,
    totalNotes: window.__INITIAL_STATUS__?.total_notes ?? null,
  };

  SB.loadWorkspaceState = function () {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_) {
      return {};
    }
  };

  SB.saveWorkspaceState = function (patch) {
    try {
      const current = SB.loadWorkspaceState();
      const next = { ...current, ...patch, updatedAt: Date.now() };
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      return next;
    } catch (_) {
      return null;
    }
  };

  SB.switchStage = async function (stageName) {
    if (!["home", "map", "stats"].includes(stageName)) stageName = "home";
    SB.state.activeStage = stageName;
    SB.saveWorkspaceState({ activeStage: stageName });
    document.querySelectorAll("[data-stage]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.stage === stageName);
    });
    document.getElementById("stage-home")?.classList.toggle("hidden", stageName !== "home");
    document.getElementById("stage-map")?.classList.toggle("hidden", stageName !== "map");
    document.getElementById("stage-stats")?.classList.toggle("hidden", stageName !== "stats");

    if (stageName === "map" && typeof SB.renderMapStage === "function") {
      await SB.renderMapStage();
    } else if (stageName === "stats" && typeof SB.renderStatsStage === "function") {
      await SB.renderStatsStage();
    }
  };

  SB.deleteNoteWithConfirm = async function (relPath, onDeleted = null) {
    if (!confirm(`¿Eliminar '${relPath}'? Se creará copia de seguridad automática en backups/.`)) return false;
    try {
      await SB.api(`/api/notes?path=${encodeURIComponent(relPath)}&delete_asset=1`, { method: "DELETE" });
      SB.toast(`Eliminado: ${relPath}`);
      await SB.refreshTopStatus();
      if (typeof onDeleted === "function") await onDeleted();
      if (SB.state.activeStage === "map" && typeof SB.renderMapStage === "function") await SB.renderMapStage();
      if (SB.state.activeStage === "stats" && typeof SB.renderStatsStage === "function") await SB.renderStatsStage();
      return true;
    } catch (err) {
      SB.toast(err.message, "error");
      return false;
    }
  };

  SB.esc = function (str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  };

  SB.toast = function (message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 180ms ease";
      setTimeout(() => el.remove(), 200);
    }, 3400);
  };

  SB.api = async function (url, options = {}) {
    const opts = { ...options };
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
      opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      opts.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(url, opts);
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = { ok: false, error: `HTTP ${resp.status}` };
    }
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.error || `Error HTTP ${resp.status}`);
      err.payload = data;
      err.status = resp.status;
      throw err;
    }
    return data;
  };

  let _modelsPromise = null;
  SB.getModels = async function (forceRefresh = false) {
    if (!forceRefresh && SB.state.models.length) {
      return {
        models: SB.state.models,
        primary_model: SB.state.config.openrouter_model,
        task_recommendations: SB.state.taskRecommendations || [],
      };
    }
    if (!forceRefresh && _modelsPromise) return _modelsPromise;
    _modelsPromise = SB.api(`/api/models${forceRefresh ? "?refresh=1" : ""}`)
      .then((res) => {
        SB.state.models = res.models || [];
        SB.state.taskRecommendations = res.task_recommendations || [];
        return res;
      })
      .finally(() => {
        _modelsPromise = null;
      });
    return _modelsPromise;
  };

  SB.shortModelLabel = function (model) {
    if (!model || model === "auto") return "IA: Automático (Mejor)";
    const id = typeof model === "string" ? model : model.id || "";
    const customNames = {
      "nvidia/nemotron-3-ultra-550b-a55b:free": "Nemotron 3 Ultra 550B · Razonamiento",
      "baidu/ernie-5.5-flash-preview:free": "ERNIE 5.5 Flash · Estructuración / Web",
      "nvidia/nemotron-3.5-super-vl:free": "Nemotron 3.5 Super VL · Visión / PDF",
      "google/gemma-4-31b-it:free": "Gemma 4 31B · Multimodal",
      "nvidia/nemotron-3.5-lightning:free": "Nemotron 3.5 Lightning · Rápido 1M",
      "google/gemma-4-26b-a4b-it:free": "Gemma 4 26B · Rápido VL",
      "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": "Nemotron 3 Nano Omni",
      "particle-ai/particle-1:free": "Particle-1 · Técnico / Código",
      "openrouter/free": "OpenRouter Free Router",
    };
    if (customNames[id]) return customNames[id];
    return typeof model === "object" && model.name ? model.name.replace(/\s*\(free\)/i, "") : id;
  };

  SB.buildModelOptionsHtml = function (models, { includeAuto = true, compact = false } = {}) {
    const rec = [];
    const othersFree = [];
    const othersPaid = [];
    for (const m of models || []) {
      if (m.recommended) rec.push(m);
      else if (m.is_free) othersFree.push(m);
      else othersPaid.push(m);
    }

    const fmt = (m) => {
      const lbl = compact ? SB.shortModelLabel(m) : `${m.is_free ? "★ " : ""}${SB.shortModelLabel(m)} (${m.id})`;
      return `<option value="${SB.esc(m.id)}">${SB.esc(lbl)}</option>`;
    };

    const parts = [];
    if (includeAuto) {
      parts.push(
        `<option value="auto">${compact ? "IA: Automático (Mejor)" : "★ Automático — Mejor modelo gratuito según tarea"}</option>`
      );
    }
    if (rec.length) {
      parts.push(`<optgroup label="Recomendados gratuitos">${rec.map(fmt).join("")}</optgroup>`);
    }
    if (othersFree.length) {
      parts.push(`<optgroup label="Otros gratuitos">${othersFree.map(fmt).join("")}</optgroup>`);
    }
    if (othersPaid.length) {
      parts.push(`<optgroup label="Otros modelos OpenRouter">${othersPaid.slice(0, 80).map(fmt).join("")}</optgroup>`);
    }
    return parts.join("");
  };

  SB.getSelectedModel = function () {
    const sel = document.getElementById("omni-model-select");
    return (sel && sel.value) || SB.state.config?.openrouter_model || "auto";
  };

  SB.populateOmniModelSelect = async function () {
    const sel = document.getElementById("omni-model-select");
    if (!sel) return;
    const current = SB.state.config?.openrouter_model || "auto";
    try {
      const mRes = await SB.getModels();
      const models = mRes.models || [];
      sel.innerHTML = SB.buildModelOptionsHtml(models, { includeAuto: true, compact: true });
      if (![...sel.options].some((o) => o.value === current)) {
        const extra = document.createElement("option");
        extra.value = current;
        extra.textContent = SB.shortModelLabel(current);
        sel.appendChild(extra);
      }
      sel.value = current;
    } catch (_) {
      sel.value = current;
    }
  };

  SB.renderMarkdown = function (rawText, options = {}) {
    const collapseAppendix = Boolean(options && options.collapseAppendix);
    let text = String(rawText ?? "");
    text = text.replace(/^\ufeff?---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)/, "");

    const codeBlocks = [];
    text = text.replace(/```([A-Za-z0-9_-]*)\r?\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(
        `<div class="code-block-wrap">
          <div class="code-block-head"><span>${SB.esc(lang || "código")}</span><button type="button" class="btn-mono-ghost btn-xs copy-code-btn">Copiar</button></div>
          <pre><code>${SB.esc(code.trimEnd())}</code></pre>
        </div>`
      );
      return `@@CODEBLOCK_${idx}@@`;
    });

    const inlineFormat = (line) => {
      const tokens = [];
      const stash = (html) => {
        const key = `\u0000MDTOK_${tokens.length}\u0000`;
        tokens.push(html);
        return key;
      };

      let work = String(line ?? "");
      work = work.replace(/`([^`]+)`/g, (_, code) => stash(`<code>${SB.esc(code)}</code>`));
      work = work.replace(/!\[\[([^\]]+)\]\]/g, (_, inner) => {
        const name = inner.split("|")[0].trim();
        return stash(`<span class="md-embed">Adjunto: ${SB.esc(name)}</span>`);
      });
      work = work.replace(/\[\[([^\]]+)\]\]/g, (_, inner) => {
        const target = inner.split("|")[0].split("#")[0].trim();
        const label = inner.includes("|") ? inner.split("|")[1].trim() : target;
        return stash(
          `<button type="button" class="wikilink-btn" data-wikilink="${SB.esc(target)}">[[${SB.esc(label)}]]</button>`
        );
      });
      work = work.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/gi, (_, label, url) =>
        stash(
          `<a class="md-link" href="${SB.esc(url)}" target="_blank" rel="noopener noreferrer">${SB.esc(label)}</a>`
        )
      );
      work = work.replace(/(^|[\s(])#([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]*(?:\/[A-Za-zÀ-ÿ0-9_-]+)*)/g, (_, pre, tag) =>
        `${pre}${stash(
          `<button type="button" class="md-hashtag" data-tag-search="${SB.esc(tag)}">#${SB.esc(tag)}</button>`
        )}`
      );

      let s = SB.esc(work);
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
      s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
      s = s.replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
      s = s.replace(/\u0000MDTOK_(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] ?? "");
      return s;
    };

    const splitTableRow = (rowLine) => {
      let clean = rowLine.trim();
      if (clean.startsWith("|")) clean = clean.slice(1);
      if (clean.endsWith("|") && !clean.endsWith("\\|")) clean = clean.slice(0, -1);
      const cells = [];
      let cur = "";
      for (let k = 0; k < clean.length; k++) {
        if (clean[k] === "\\" && clean[k + 1] === "|") {
          cur += "|";
          k++;
        } else if (clean[k] === "|") {
          cells.push(cur.trim());
          cur = "";
        } else {
          cur += clean[k];
        }
      }
      cells.push(cur.trim());
      return cells;
    };

    const isTableSeparator = (line) => {
      const t = line.trim();
      return t.includes("|") && /^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*\|?)?$/.test(t);
    };

    const lines = text.split(/\r?\n/);
    const htmlLines = [];
    let listTag = null; // "ul" | "ol" | null
    let inAppendix = false;

    const closeList = () => {
      if (listTag) {
        htmlLines.push(`</${listTag}>`);
        listTag = null;
      }
    };
    const closeAppendix = () => {
      closeList();
      if (inAppendix) {
        htmlLines.push("</div></details>");
        inAppendix = false;
      }
    };

    for (let i = 0; i < lines.length; i++) {
      const rawLine = lines[i];
      const trimmed = rawLine.trim();

      const cbMatch = trimmed.match(/^@@CODEBLOCK_(\d+)@@$/);
      if (cbMatch) {
        closeList();
        htmlLines.push(codeBlocks[Number(cbMatch[1])]);
        continue;
      }
      if (!trimmed) {
        closeList();
        continue;
      }

      // Markdown tables (header + separator + body rows)
      if (trimmed.startsWith("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
        closeList();
        const headers = splitTableRow(trimmed);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim().startsWith("|")) {
          bodyRows.push(splitTableRow(lines[i]));
          i++;
        }
        i--;
        const thead = `<thead><tr>${headers.map((h) => `<th>${inlineFormat(h)}</th>`).join("")}</tr></thead>`;
        const tbody = bodyRows.length
          ? `<tbody>${bodyRows
              .map(
                (r) =>
                  `<tr>${headers.map((_, ci) => `<td>${inlineFormat(r[ci] ?? "")}</td>`).join("")}</tr>`
              )
              .join("")}</tbody>`
          : "";
        htmlLines.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
        continue;
      }

      // Horizontal rules
      if (/^(?:---|\*\*\*|___)\s*$/.test(trimmed)) {
        closeList();
        const nextNonEmpty = lines.slice(i + 1).find((ln) => ln.trim());
        if (
          collapseAppendix &&
          nextNonEmpty &&
          /^(?:##\s+(?:Contenido íntegro extraído|Fuentes verificadas y evidencia extraída)|>\s*\[![^\]]+\]-)/i.test(nextNonEmpty.trim())
        ) {
          continue;
        }
        htmlLines.push(`<hr class="md-hr" />`);
        continue;
      }

      // Headings
      if (trimmed.startsWith("#### ")) {
        closeList();
        htmlLines.push(`<h4>${inlineFormat(trimmed.slice(5))}</h4>`);
        continue;
      }
      if (trimmed.startsWith("### ")) {
        closeList();
        htmlLines.push(`<h3>${inlineFormat(trimmed.slice(4))}</h3>`);
        continue;
      }
      if (trimmed.startsWith("## ")) {
        const headingText = trimmed.slice(3).trim();
        closeAppendix();
        if (
          collapseAppendix &&
          /^(?:Contenido íntegro extraído|Fuentes verificadas y evidencia extraída)/i.test(headingText)
        ) {
          inAppendix = true;
          htmlLines.push(
            `<details class="md-appendix"><summary>${inlineFormat(headingText)} <span class="md-appendix-hint">(ver completo)</span></summary><div class="md-appendix-body">`
          );
          continue;
        }
        htmlLines.push(`<h2>${inlineFormat(headingText)}</h2>`);
        continue;
      }
      if (trimmed.startsWith("# ")) {
        closeAppendix();
        htmlLines.push(`<h1>${inlineFormat(trimmed.slice(2))}</h1>`);
        continue;
      }

      // Callouts (> [!type] title) and multi-line blockquotes
      if (trimmed.startsWith(">")) {
        closeList();
        const qLines = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          qLines.push(lines[i].trim().replace(/^>\s?/, ""));
          i++;
        }
        i--;
        const firstQ = qLines[0] || "";
        const calloutMatch = firstQ.match(/^\[!([a-zA-Z0-9_-]+)\]([-+])?\s*(.*)$/);
        if (calloutMatch) {
          const cType = calloutMatch[1].toLowerCase();
          const foldFlag = calloutMatch[2] || "";
          const defaultTitles = {
            abstract: "Síntesis rápida",
            tip: "Clave práctica",
            important: "Importante",
            warning: "Atención",
            note: "Nota",
            info: "Información",
          };
          const cTitle = calloutMatch[3].trim() || defaultTitles[cType] || cType;
          const innerMd = qLines.slice(1).join("\n").trim();
          const innerHtml = innerMd ? SB.renderMarkdown(innerMd, { collapseAppendix: false }) : "";
          if (foldFlag === "-") {
            htmlLines.push(
              `<details class="md-appendix"><summary>${inlineFormat(cTitle)} <span class="md-appendix-hint">(clic para desplegar)</span></summary><div class="md-appendix-body">${innerHtml}</div></details>`
            );
          } else {
            htmlLines.push(
              `<div class="md-callout md-callout-${SB.esc(cType)}"><div class="md-callout-title">${inlineFormat(cTitle)}</div>${innerHtml ? `<div class="md-callout-body">${innerHtml}</div>` : ""}</div>`
            );
          }
        } else {
          htmlLines.push(`<blockquote>${qLines.map((x) => inlineFormat(x)).join("<br>")}</blockquote>`);
        }
        continue;
      }

      // Checklists (- [ ] / - [x]) and unordered lists
      const taskMatch = trimmed.match(/^[-*]\s+\[( |x|X)\]\s+(.*)$/);
      if (taskMatch) {
        if (listTag !== "ul") {
          closeList();
          htmlLines.push(`<ul class="md-checklist">`);
          listTag = "ul";
        }
        const checked = taskMatch[1].toLowerCase() === "x";
        htmlLines.push(
          `<li class="md-task-item"><span class="md-check ${checked ? "checked" : ""}" aria-hidden="true">${checked ? "✓" : ""}</span><span>${inlineFormat(taskMatch[2])}</span></li>`
        );
        continue;
      }
      if (/^[-*•]\s+/.test(trimmed)) {
        if (listTag !== "ul") {
          closeList();
          htmlLines.push("<ul>");
          listTag = "ul";
        }
        htmlLines.push(`<li>${inlineFormat(trimmed.replace(/^[-*•]\s+/, ""))}</li>`);
        continue;
      }

      // Ordered lists
      const olMatch = trimmed.match(/^\d+[.)]\s+(.*)$/);
      if (olMatch) {
        if (listTag !== "ol") {
          closeList();
          htmlLines.push("<ol>");
          listTag = "ol";
        }
        htmlLines.push(`<li>${inlineFormat(olMatch[1])}</li>`);
        continue;
      }

      closeList();
      htmlLines.push(`<p>${inlineFormat(trimmed)}</p>`);
    }
    closeAppendix();
    return `<div class="md-render">${htmlLines.join("\n")}</div>`;
  };

  SB.openModal = function (title, html) {
    document.getElementById("mono-modal-title").textContent = title;
    const body = document.getElementById("mono-modal-body");
    body.innerHTML = html;
    document.getElementById("mono-modal").classList.remove("hidden");
    return body;
  };

  SB.closeModal = function () {
    document.getElementById("mono-modal").classList.add("hidden");
  };

  SB.openConfirmationModal = function (conf, onResolved) {
    const modal = document.getElementById("confirm-modal");
    const body = document.getElementById("confirm-modal-body");
    const approveBtn = document.getElementById("confirm-approve-btn");
    const rejectBtn = document.getElementById("confirm-reject-btn");
    const closeBtn = document.getElementById("confirm-modal-close");

    body.innerHTML = `
      <div class="field-group">
        <span class="mono-pill white">Nivel ${SB.esc(conf.level)} · ${SB.esc(conf.tool_name)}</span>
      </div>
      <p style="margin-top:0">${SB.esc(conf.description)}</p>
      <div class="field-label" style="margin-bottom:6px">Vista previa</div>
      <div class="diff-box">${SB.esc(conf.preview_diff || JSON.stringify(conf.args, null, 2))}</div>
    `;
    modal.classList.remove("hidden");

    const close = () => modal.classList.add("hidden");
    closeBtn.onclick = close;

    const resolve = async (approved) => {
      approveBtn.disabled = true;
      rejectBtn.disabled = true;
      try {
        const res = await SB.api(`/api/confirmations/${encodeURIComponent(conf.id)}/resolve`, {
          method: "POST",
          body: { approved },
        });
        close();
        SB.toast(approved ? "Cambio aplicado con copia de seguridad" : "Acción cancelada");
        await SB.refreshTopStatus();
        if (onResolved) await onResolved(res);
      } catch (err) {
        SB.toast(err.message, "error");
      } finally {
        approveBtn.disabled = false;
        rejectBtn.disabled = false;
      }
    };
    approveBtn.onclick = () => resolve(true);
    rejectBtn.onclick = () => resolve(false);
  };

  SB.applyStatusPayload = function (cfg, totalNotes, pendingCount, revision = null) {
    if (cfg) SB.state.config = cfg;
    const prevRevision = SB.state.vaultRevision;
    const prevTotal = SB.state.totalNotes;
    if (typeof revision === "number") SB.state.vaultRevision = revision;
    if (typeof totalNotes === "number") SB.state.totalNotes = totalNotes;

    const activeCfg = SB.state.config || {};
    const dot = document.getElementById("vault-status-dot");
    const txt = document.getElementById("vault-status-text");
    if (dot && txt) {
      if (activeCfg.vault_configured) {
        dot.className = "status-dot ok";
        txt.textContent = activeCfg.obsidian_vault_path;
      } else {
        dot.className = "status-dot warn";
        txt.textContent = "Sin bóveda";
      }
    }
    if (typeof totalNotes === "number") {
      const badge = document.getElementById("note-count-badge");
      if (badge) badge.textContent = String(totalNotes);
    }
    const pill = document.getElementById("pending-conf-pill");
    if (pill && typeof pendingCount === "number") {
      if (pendingCount > 0) {
        pill.classList.remove("hidden");
        document.getElementById("pending-conf-count").textContent = String(pendingCount);
      } else {
        pill.classList.add("hidden");
      }
    }

    const vaultChangedRemotely =
      (prevRevision !== null && typeof revision === "number" && revision !== prevRevision) ||
      (prevTotal !== null && typeof totalNotes === "number" && totalNotes !== prevTotal);
    return vaultChangedRemotely;
  };

  let _statusInflight = null;
  let _lastStatusFetchAt = 0;

  SB.refreshTopStatus = async function ({ force = false, syncViews = false } = {}) {
    const now = Date.now();
    if (!force && now - _lastStatusFetchAt < 1200) return null;
    if (_statusInflight) return _statusInflight;

    _lastStatusFetchAt = now;
    _statusInflight = (async () => {
      try {
        const data = await SB.api("/api/status");
        const changed = SB.applyStatusPayload(
          data.config,
          data.total_notes,
          data.pending_confirmations,
          data.revision
        );
        if (syncViews && changed) {
          if (SB.state.activeStage === "map" && typeof SB.renderMapStage === "function") {
            SB.renderMapStage();
          } else if (SB.state.activeStage === "stats" && typeof SB.renderStatsStage === "function") {
            SB.renderStatsStage();
          }
        }
        if (Array.isArray(data.jobs) && data.jobs.length && SB.jobs && !SB.jobs.isWatching()) {
          SB.jobs.bootstrapResume(data.jobs);
        }
        return data;
      } catch (_) {
        return null;
      } finally {
        _statusInflight = null;
      }
    })();
    return _statusInflight;
  };

  /* =========================================================
     Durable Tab-Resilient Background Job Controller
     ========================================================= */
  const _jobHandlers = {};
  SB.registerJobHandler = function (kind, handler) {
    _jobHandlers[kind] = handler;
  };

  SB.jobs = (function () {
    let currentWatch = null; // { id, kind, callbacks }
    let pollTimer = null;
    let pollInflight = false;

    function clearTimer() {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
    }

    function clearActiveStorage(jobId) {
      const saved = SB.loadWorkspaceState();
      if (!jobId || saved.activeJobId === jobId) {
        SB.saveWorkspaceState({ activeJobId: null, activeJobKind: null, activeJobLabel: null });
      }
    }

    async function ackJob(jobId) {
      if (!jobId) return;
      try {
        await fetch(`/api/jobs/${encodeURIComponent(jobId)}/ack`, { method: "POST", keepalive: true });
      } catch (_) {}
    }

    async function dispatchTerminalJob(job, explicitCallbacks = null) {
      clearTimer();
      const jobId = job.id;
      const kind = job.kind;
      const saved = SB.loadWorkspaceState();
      if (saved.lastCompletedJobId === jobId && !explicitCallbacks) {
        clearActiveStorage(jobId);
        await ackJob(jobId);
        return;
      }

      SB.saveWorkspaceState({ lastCompletedJobId: jobId });
      clearActiveStorage(jobId);
      currentWatch = null;

      await ackJob(jobId);

      const modHandler = _jobHandlers[kind];
      if (job.status === "cancelled") {
        if (explicitCallbacks?.onCancel) explicitCallbacks.onCancel(job);
        else if (modHandler?.onCancel) modHandler.onCancel(job);
        else SB.toast("Detenido");
        return;
      }

      if (job.status === "error") {
        const msg = job.error || job.result?.error || "Error al completar la tarea";
        if (explicitCallbacks?.onError) explicitCallbacks.onError(new Error(msg), job);
        else if (modHandler?.onError) modHandler.onError(new Error(msg), job);
        else SB.toast(msg, "error");
        return;
      }

      if (explicitCallbacks?.onDone) {
        await explicitCallbacks.onDone(job.result || {}, job);
      } else if (modHandler?.onDone) {
        await modHandler.onDone(job.result || {}, job);
      }
    }

    async function pollOnce() {
      if (!currentWatch || pollInflight) return;
      pollInflight = true;
      const watchRef = currentWatch;
      try {
        const res = await SB.api(`/api/jobs/${encodeURIComponent(watchRef.id)}`);
        if (!currentWatch || currentWatch.id !== watchRef.id) return;
        const job = res.job;
        if (job.status === "running") {
          const cb = watchRef.callbacks?.onProgress || _jobHandlers[job.kind]?.onProgress;
          if (cb) cb(job);
          scheduleNext();
        } else {
          await dispatchTerminalJob(job, watchRef.callbacks);
        }
      } catch (err) {
        if (err && err.status === 404) {
          clearActiveStorage(watchRef.id);
          if (watchRef.callbacks?.onError) watchRef.callbacks.onError(err);
          currentWatch = null;
          clearTimer();
        } else if (currentWatch && currentWatch.id === watchRef.id) {
          // Transient error (e.g. offline/sleep wake): retry gently instead of aborting!
          scheduleNext(2000);
        }
      } finally {
        pollInflight = false;
      }
    }

    function scheduleNext(customMs = null) {
      clearTimer();
      if (!currentWatch) return;
      const delay = customMs !== null ? customMs : document.hidden ? 2200 : 650;
      pollTimer = setTimeout(() => {
        pollOnce();
      }, delay);
    }

    function watch(job, callbacks = null) {
      if (!job || !job.id) return;
      clearTimer();
      currentWatch = { id: job.id, kind: job.kind, callbacks };
      SB.saveWorkspaceState({
        activeJobId: job.id,
        activeJobKind: job.kind,
        activeJobLabel: job.label || "",
      });
      const modHandler = _jobHandlers[job.kind];
      if (callbacks?.onStart) callbacks.onStart(job);
      else if (modHandler?.onStart) modHandler.onStart(job);

      if (job.status === "running") {
        scheduleNext(450);
      } else {
        pollOnce();
      }
    }

    async function run(kind, { body = {}, callbacks = {} } = {}) {
      const startRes = await SB.api(`/api/jobs/start/${encodeURIComponent(kind)}`, {
        method: "POST",
        body,
      });
      const job = startRes.job;
      if (callbacks.onAccepted) {
        callbacks.onAccepted(startRes);
      }
      watch(job, callbacks);
      return startRes;
    }

    async function cancelActive() {
      if (!currentWatch) return false;
      const id = currentWatch.id;
      try {
        const res = await SB.api(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" });
        if (res.job) {
          await dispatchTerminalJob(res.job, currentWatch?.callbacks || null);
        }
        return true;
      } catch (_) {
        return false;
      }
    }

    async function bootstrapResume(initialJobs = []) {
      const saved = SB.loadWorkspaceState();
      const candidates = Array.isArray(initialJobs) ? [...initialJobs] : [];
      if (saved.activeJobId && !candidates.some((j) => j.id === saved.activeJobId)) {
        candidates.unshift({ id: saved.activeJobId, kind: saved.activeJobKind, label: saved.activeJobLabel });
      }
      if (!candidates.length) return;

      const target = candidates[0];
      if (!target || !target.id) return;
      if (currentWatch && currentWatch.id === target.id) return;

      try {
        const res = await SB.api(`/api/jobs/${encodeURIComponent(target.id)}`);
        const job = res.job;
        if (!job) {
          clearActiveStorage(target.id);
          return;
        }
        if (job.status === "running") {
          watch(job);
        } else if (!job.acknowledged && saved.lastCompletedJobId !== job.id) {
          await dispatchTerminalJob(job);
        } else {
          clearActiveStorage(job.id);
        }
      } catch (_) {
        clearActiveStorage(target.id);
      }
    }

    return {
      run,
      watch,
      cancelActive,
      bootstrapResume,
      pollNow: () => pollOnce(),
      isWatching: () => Boolean(currentWatch),
      activeJobId: () => currentWatch?.id || null,
    };
  })();

  /* =========================================================
     Dual-Engine Voice Dictation with Automatic VAD Silence Stop
     ========================================================= */
  function encodeWav16k(floatSamples, inputSampleRate) {
    const targetRate = 16000;
    const ratio = inputSampleRate / targetRate;
    const newLen = Math.max(1, Math.round(floatSamples.length / ratio));
    const pcm = new Int16Array(newLen);
    for (let i = 0; i < newLen; i++) {
      const idx = Math.min(floatSamples.length - 1, Math.round(i * ratio));
      const s = Math.max(-1, Math.min(1, floatSamples[idx]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }

    const buffer = new ArrayBuffer(44 + pcm.length * 2);
    const view = new DataView(buffer);
    const writeStr = (off, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + pcm.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // Mono
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) view.setInt16(44 + i * 2, pcm[i], true);
    return new Blob([buffer], { type: "audio/wav" });
  }

  SB.voice = (function () {
    let active = false;
    let stream = null;
    let audioCtx = null;
    let processor = null;
    let analyser = null;
    let vadTimer = null;
    let recognition = null;
    let chunks = [];
    let speechDetected = false;
    let lastSpeechAt = 0;
    let startedAt = 0;
    let baseText = "";
    let finalTranscript = "";
    let committedFinal = "";
    let interimTranscript = "";
    let speechApiFailed = false;
    let manualStop = false;
    let restartCount = 0;

    const SILENCE_STOP_MS = 1500;
    const NO_SPEECH_TIMEOUT_MS = 10000;
    const RMS_SPEECH_THRESHOLD = 0.022;

    function buildRecognition() {
      const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SpeechRec) return null;
      const rec = new SpeechRec();
      rec.lang = "es-ES";
      rec.interimResults = true;
      rec.continuous = true;

      rec.onresult = (event) => {
        let segFinal = "";
        let segInterim = "";
        for (let i = 0; i < event.results.length; i++) {
          const t = event.results[i][0].transcript;
          if (event.results[i].isFinal) segFinal += t + " ";
          else segInterim += t;
        }
        finalTranscript = `${committedFinal} ${segFinal.trim()}`.trim();
        interimTranscript = segInterim.trim();
        speechDetected = true;
        lastSpeechAt = Date.now();

        const liveJoined = `${finalTranscript} ${interimTranscript}`.trim();
        const input = document.getElementById("omni-input");
        const sep = baseText ? " " : "";
        input.value = `${baseText}${sep}${liveJoined}`.trim();
        input.dispatchEvent(new Event("input"));
        updateUi(true, "Transcribiendo... se detendrá al terminar de hablar");
      };

      rec.onerror = (ev) => {
        if (ev?.error === "not-allowed" || ev?.error === "service-not-allowed") {
          speechApiFailed = true;
        }
      };

      rec.onend = () => {
        if (!active || manualStop) return;
        // Preserve committed text across browser recognition pauses / focus changes
        if (finalTranscript) committedFinal = finalTranscript;
        interimTranscript = "";
        if (!speechApiFailed && !document.hidden && restartCount < 8) {
          restartCount += 1;
          setTimeout(() => {
            if (!active || manualStop || document.hidden) return;
            try {
              recognition = buildRecognition();
              recognition?.start();
            } catch (_) {
              speechApiFailed = true;
            }
          }, 120);
        }
      };
      return rec;
    }

    function updateUi(listening, label = "") {
      const btn = document.getElementById("voice-btn");
      const btnLbl = document.getElementById("voice-btn-label");
      const bar = document.getElementById("voice-status-bar");
      const statusTxt = document.getElementById("voice-status-text");
      if (btn) btn.classList.toggle("recording", listening);
      if (btnLbl) btnLbl.textContent = listening ? "Escuchando..." : "Dictar";
      if (bar) bar.classList.toggle("hidden", !listening);
      if (statusTxt && label) statusTxt.textContent = label;
    }

    function updateWave(rms) {
      const bars = document.querySelectorAll("#voice-status-bar .vbar");
      const level = Math.min(1, rms * 14);
      bars.forEach((b, idx) => {
        const factor = [0.65, 0.9, 1.0, 0.85, 0.6][idx % 5];
        const px = Math.max(3, Math.round(3 + level * 13 * factor));
        b.style.height = `${px}px`;
      });
    }

    async function stop(manual = false) {
      if (!active) return;
      active = false;
      manualStop = manual;
      clearInterval(vadTimer);
      vadTimer = null;

      if (recognition) {
        try {
          recognition.onend = null;
          recognition.stop();
        } catch (_) {}
        recognition = null;
      }

      const sampleRate = audioCtx ? audioCtx.sampleRate : 16000;
      if (processor) {
        try { processor.disconnect(); } catch (_) {}
        processor = null;
      }
      if (audioCtx) {
        try { await audioCtx.close(); } catch (_) {}
        audioCtx = null;
      }
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
        stream = null;
      }

      updateUi(false);

      const input = document.getElementById("omni-input");
      const combined = `${finalTranscript} ${interimTranscript}`.trim();

      if (combined) {
        const sep = baseText && !baseText.endsWith(" ") && !baseText.endsWith("\n") ? " " : "";
        input.value = `${baseText}${sep}${combined}`.trim();
        input.dispatchEvent(new Event("input"));
        SB.toast("Dictado completado");
        return;
      }

      // Backend fallback when Web Speech API was unavailable or didn't emit transcript
      if (chunks.length && (speechDetected || manual || speechApiFailed)) {
        const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
        const merged = new Float32Array(totalLen);
        let offset = 0;
        for (const c of chunks) {
          merged.set(c, offset);
          offset += c.length;
        }
        chunks = [];
        const wavBlob = encodeWav16k(merged, sampleRate);
        const form = new FormData();
        form.append("audio", wavBlob, "dictado.wav");
        form.append("language", "es-ES");

        try {
          SB.toast("Transcribiendo audio...");
          const res = await SB.api("/api/voice/transcribe", { method: "POST", body: form });
          if (res.text) {
            const sep = baseText && !baseText.endsWith(" ") && !baseText.endsWith("\n") ? " " : "";
            input.value = `${baseText}${sep}${res.text}`.trim();
            input.dispatchEvent(new Event("input"));
            SB.toast("Transcripción lista");
          } else {
            SB.toast(res.warning || "No se detectó voz comprensible");
          }
        } catch (err) {
          SB.toast(err.message, "error");
        }
      } else {
        chunks = [];
      }
    }

    async function start() {
      if (active) {
        await stop(true);
        return;
      }

      const input = document.getElementById("omni-input");
      baseText = input.value.trim();
      finalTranscript = "";
      committedFinal = "";
      interimTranscript = "";
      chunks = [];
      speechDetected = false;
      speechApiFailed = false;
      manualStop = false;
      restartCount = 0;
      startedAt = Date.now();
      lastSpeechAt = Date.now();

      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        SB.toast("Tu navegador no permite acceso al micrófono", "error");
        return;
      }

      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      } catch (err) {
        SB.toast("Permiso de micrófono denegado o no disponible", "error");
        return;
      }

      active = true;
      updateUi(true, "Escuchando... empieza a hablar (se detendrá al callar)");

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser);

      // Keep local PCM buffer ready in case backend transcription fallback is needed
      processor = audioCtx.createScriptProcessor(4096, 1, 1);
      source.connect(processor);
      processor.connect(audioCtx.destination);
      processor.onaudioprocess = (ev) => {
        if (!active) return;
        chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
      };

      // Browser Web Speech API for live Spanish streaming when available
      try {
        recognition = buildRecognition();
        if (recognition) recognition.start();
        else speechApiFailed = true;
      } catch (_) {
        speechApiFailed = true;
      }

      const timeData = new Float32Array(analyser.fftSize);
      let lastTickAt = Date.now();
      vadTimer = setInterval(() => {
        if (!active || !analyser) return;
        const now = Date.now();
        const tickDelta = Math.max(0, now - lastTickAt);
        lastTickAt = now;

        // If browser suspended AudioContext in background tab, do not falsely count silence
        if (audioCtx && audioCtx.state === "suspended") {
          startedAt += tickDelta;
          lastSpeechAt += tickDelta;
          audioCtx.resume().catch(() => {});
          if (document.hidden) {
            updateUi(true, "Dictado pausado en segundo plano · volverá al regresar a la pestaña");
          }
          return;
        }

        analyser.getFloatTimeDomainData(timeData);
        let sum = 0;
        for (let i = 0; i < timeData.length; i++) sum += timeData[i] * timeData[i];
        const rms = Math.sqrt(sum / timeData.length);
        updateWave(rms);

        if (rms >= RMS_SPEECH_THRESHOLD) {
          speechDetected = true;
          lastSpeechAt = now;
        }

        if (speechDetected && now - lastSpeechAt >= SILENCE_STOP_MS) {
          stop(false);
        } else if (!speechDetected && now - startedAt >= NO_SPEECH_TIMEOUT_MS) {
          stop(false);
          SB.toast("No se detectó voz");
        }
      }, 120);
    }

    function onTabVisible() {
      if (!active) return;
      if (audioCtx && audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      if (!manualStop && !speechApiFailed && window.SpeechRecognition === undefined && window.webkitSpeechRecognition === undefined) {
        return;
      }
      if (!manualStop && !speechApiFailed && recognition) {
        try {
          // If recognition stopped while tab was hidden, seamlessly restart
          recognition.start();
        } catch (_) {}
      }
      updateUi(true, finalTranscript || interimTranscript ? "Transcribiendo... se detendrá al terminar de hablar" : "Escuchando... empieza a hablar (se detendrá al callar)");
    }

    return { start, stop, onTabVisible, isActive: () => active };
  })();

  /* Global Delegated Handlers */
  document.addEventListener("click", async (ev) => {
    const copyBtn = ev.target.closest(".copy-code-btn");
    if (copyBtn) {
      const code = copyBtn.closest(".code-block-wrap")?.querySelector("pre code");
      if (code) {
        await navigator.clipboard.writeText(code.textContent || "");
        SB.toast("Código copiado");
      }
      return;
    }

    const wlBtn = ev.target.closest("[data-wikilink]");
    if (wlBtn) {
      const target = wlBtn.getAttribute("data-wikilink");
      if (target) {
        try {
          const res = await SB.api(`/api/search?q=${encodeURIComponent(target)}&semantic=0&limit=5`);
          const exact = (res.results || []).find(
            (r) => r.stem.toLowerCase() === target.toLowerCase() || r.title.toLowerCase() === target.toLowerCase()
          ) || (res.results || [])[0];
          if (exact) {
            SB.openNoteModal(exact.path);
          } else {
            SB.toast(`La nota [[${target}]] aún no existe`);
          }
        } catch (err) {
          SB.toast(err.message, "error");
        }
      }
      return;
    }

    const tagTrigger = ev.target.closest("[data-tag-search]");
    if (tagTrigger) {
      ev.stopPropagation();
      const tagVal = tagTrigger.getAttribute("data-tag-search");
      if (tagVal) {
        SB.openVaultModal(`#${tagVal}`);
      }
      return;
    }

    const noteTrigger = ev.target.closest("[data-open-note]");
    if (noteTrigger) {
      const p = noteTrigger.getAttribute("data-open-note");
      if (p) SB.openNoteModal(p);
    }
  });

  document.addEventListener("DOMContentLoaded", async () => {
    const todayStr = new Date().toLocaleDateString("es-ES", {
      weekday: "long",
      day: "numeric",
      month: "long",
    });
    const sub = document.getElementById("stage-date");
    if (sub) sub.textContent = `${todayStr} · Añade texto, voz, archivos o webs, o pregunta sobre tu conocimiento.`;

    document.getElementById("voice-btn")?.addEventListener("click", () => SB.voice.start());
    document.getElementById("voice-stop-manual")?.addEventListener("click", () => SB.voice.stop(true));

    document.getElementById("mono-modal-close")?.addEventListener("click", SB.closeModal);
    document.querySelectorAll("[data-stage]").forEach((btn) => {
      btn.addEventListener("click", () => SB.switchStage(btn.dataset.stage));
    });
    document.getElementById("open-vault-drawer-btn")?.addEventListener("click", () => SB.openVaultModal());
    document.getElementById("open-tools-modal-btn")?.addEventListener("click", () => SB.openToolsModal());
    document.getElementById("open-settings-modal-btn")?.addEventListener("click", () => SB.openSettingsModal());

    document.getElementById("pending-conf-pill")?.addEventListener("click", async () => {
      const data = await SB.api("/api/confirmations");
      if (data.confirmations?.length) {
        SB.openConfirmationModal(data.confirmations[0]);
      }
    });

    document.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        SB.openVaultModal();
      } else if (ev.key === "Escape") {
        SB.closeModal();
      }
    });

    document.getElementById("omni-model-select")?.addEventListener("change", async (ev) => {
      const nextModel = ev.target.value || "auto";
      SB.state.config.openrouter_model = nextModel;
      try {
        await SB.api("/api/config", { method: "POST", body: { openrouter_model: nextModel } });
        SB.toast(
          nextModel === "auto"
            ? "Modelo activo: Automático (mejor por tarea)"
            : `Modelo activo: ${SB.shortModelLabel(nextModel)}`
        );
      } catch (err) {
        SB.toast(err.message, "error");
      }
    });

    const initStat = window.__INITIAL_STATUS__ || {};
    SB.applyStatusPayload(
      window.__INITIAL_CONFIG__,
      initStat.total_notes ?? 0,
      initStat.pending_confirmations ?? 0,
      initStat.revision ?? null
    );
    SB.populateOmniModelSelect();
    const urlParams = new URLSearchParams(window.location.search);
    const forceSetup = urlParams.get("setup") === "1";
    const missingFields = Array.isArray(SB.state.config.missing_fields) ? SB.state.config.missing_fields : [];
    if (
      forceSetup ||
      SB.state.config.needs_setup ||
      missingFields.length > 0 ||
      !SB.state.config.vault_configured ||
      !SB.state.config.openrouter_configured
    ) {
      SB.openSetupWizard();
      if (forceSetup && window.history?.replaceState) {
        window.history.replaceState({}, document.title, window.location.pathname);
      }
    }

    const savedState = SB.loadWorkspaceState();
    if (savedState.activeStage && savedState.activeStage !== "home") {
      SB.switchStage(savedState.activeStage);
    }

    function flushDraftToStorage() {
      const inp = document.getElementById("omni-input");
      const modeSel = document.getElementById("omni-chat-mode");
      SB.saveWorkspaceState({
        activeStage: SB.state.activeStage,
        omniDraft: inp ? inp.value : "",
        chatMode: modeSel ? modeSel.value : "agent",
      });
    }

    function handleTabReturn() {
      if (document.hidden) return;
      SB.voice?.onTabVisible?.();
      if (SB.jobs.isWatching()) {
        SB.jobs.pollNow();
      }
      SB.refreshTopStatus({ syncViews: true });
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        flushDraftToStorage();
      } else {
        handleTabReturn();
      }
    });
    window.addEventListener("focus", handleTabReturn);
    window.addEventListener("pageshow", (ev) => {
      if (ev.persisted) handleTabReturn();
    });
    window.addEventListener("pagehide", flushDraftToStorage);
    window.addEventListener("storage", (ev) => {
      if (ev.key !== STORAGE_KEY) return;
      const synced = SB.loadWorkspaceState();
      if (synced.activeJobId && !SB.jobs.isWatching()) {
        SB.jobs.bootstrapResume([{ id: synced.activeJobId, kind: synced.activeJobKind, label: synced.activeJobLabel }]);
      }
    });

    // Run after chat.js/knowledge.js DOMContentLoaded listeners finish restoring DOM & registering job handlers
    Promise.resolve().then(() => {
      SB.jobs.bootstrapResume(initStat.jobs || []);
    });
  });
})(window.SB);
