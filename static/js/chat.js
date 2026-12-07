/* =========================================================
   SECOND BRAIN AI — Universal Omnibox (Durable Jobs + Ask/Search)
   ========================================================= */

(function (SB) {
  "use strict";

  let attachedFile = null;
  let isBusy = false;
  let threadMessages = [];

  function detectUrl(text) {
    const m = String(text || "").match(/https?:\/\/[^\s<>"{}|\\^`\[\]]+/i);
    return m ? m[0] : "";
  }

  function renderAttachments() {
    const box = document.getElementById("omni-attachments");
    const input = document.getElementById("omni-input");
    const urlDetected = detectUrl(input?.value || "");
    const chips = [];

    if (attachedFile) {
      chips.push(
        `<span class="omni-chip">Archivo: ${SB.esc(attachedFile.name)} <button type="button" id="remove-file-chip">&times;</button></span>`
      );
    }
    if (urlDetected) {
      chips.push(`<span class="omni-chip">Web detectada: ${SB.esc(urlDetected.slice(0, 60))}</span>`);
    }

    if (chips.length) {
      box.innerHTML = chips.join("");
      box.classList.remove("hidden");
      document.getElementById("remove-file-chip")?.addEventListener("click", () => {
        attachedFile = null;
        document.getElementById("omni-file-input").value = "";
        renderAttachments();
      });
    } else {
      box.innerHTML = "";
      box.classList.add("hidden");
    }
  }

  function autoResizeTextarea(ta) {
    ta.style.height = "auto";
    ta.style.height = Math.min(280, Math.max(72, ta.scrollHeight)) + "px";
  }

  function setBusy(busy) {
    isBusy = busy;
    document.getElementById("omni-capture-btn").disabled = busy;
    document.getElementById("omni-ask-btn").disabled = busy;
    const webBtn = document.getElementById("omni-web-btn");
    if (webBtn) webBtn.disabled = busy;
    document.getElementById("omni-stop-btn").classList.toggle("hidden", !busy);
  }

  function showLoadingStage(label) {
    const stage = document.getElementById("result-stage");
    stage.classList.remove("hidden");
    stage.innerHTML = `
      <div class="result-card">
        <div class="field-hint loading-job-label" style="margin-bottom:10px">${SB.esc(label)}</div>
        <div class="skeleton" style="width:70%;margin-bottom:8px"></div>
        <div class="skeleton" style="width:45%"></div>
      </div>
    `;
  }

  function renderErrorCard(message) {
    const stage = document.getElementById("result-stage");
    stage.classList.remove("hidden");
    stage.innerHTML = `
      <div class="result-card">
        <div class="field-hint" style="color:var(--text-white)">${SB.esc(message)}</div>
      </div>
    `;
  }

  function persistThread() {
    SB.saveWorkspaceState({
      activeConvId: SB.state.activeConvId,
      threadMessages: threadMessages.slice(-30),
      lastResultView: null,
    });
  }

  async function handleStructureCapture() {
    if (isBusy) return;
    const input = document.getElementById("omni-input");
    const rawText = input.value.trim();

    if (!rawText && !attachedFile) {
      SB.toast("Escribe, dicta, pega una web o adjunta un archivo");
      return;
    }

    setBusy(true);
    const loadingMsg = attachedFile
      ? `Analizando por completo «${attachedFile.name}» (texto, visión o audio) y estructurando el conocimiento...`
      : "Analizando contenido, creando descripción, etiquetas de búsqueda y estructura...";
    showLoadingStage(loadingMsg);

    try {
      const selectedModel = SB.getSelectedModel();
      let body;
      if (attachedFile) {
        const form = new FormData();
        form.append("file", attachedFile);
        form.append("text", rawText);
        form.append("use_ai", "true");
        form.append("model", selectedModel);
        body = form;
      } else {
        body = { text: rawText, use_ai: true, model: selectedModel };
      }

      await SB.jobs.run("ingest", { body });

      input.value = "";
      autoResizeTextarea(input);
      attachedFile = null;
      document.getElementById("omni-file-input").value = "";
      renderAttachments();
      threadMessages = [];
      SB.saveWorkspaceState({ omniDraft: "", threadMessages: [], activeConvId: null, lastResultView: null });
    } catch (err) {
      setBusy(false);
      renderErrorCard(err.message);
    }
  }

  function renderStructuredResult(res) {
    const stage = document.getElementById("result-stage");
    const st = res.structured || {};
    const tagList = (st.tags || []).slice(0, 22);
    const seenLow = new Set(tagList.map((t) => String(t).toLowerCase()));
    const kwList = (st.keywords || []).filter((k) => {
      const low = String(k).toLowerCase();
      if (seenLow.has(low)) return false;
      seenLow.add(low);
      return true;
    }).slice(0, 6);
    const tags = tagList
      .map((t) => `<button type="button" class="mono-pill" data-tag-search="${SB.esc(t)}">#${SB.esc(t)}</button>`)
      .join("");
    const keywords = kwList.map((k) => `<span class="mono-pill">${SB.esc(k)}</span>`).join("");
    const related = (st.related_links || [])
      .map((wl) => {
        const clean = wl.replace(/^\[\[|\]\]$/g, "");
        return `<button type="button" class="wikilink-btn" data-wikilink="${SB.esc(clean)}">${SB.esc(wl)}</button>`;
      })
      .join(" ");

    let activePath = res.note_path || res.draft_path;
    const isDraft = !res.saved_direct;
    const metaBadges = [
      isDraft ? `Borrador: ${activePath}` : `Guardado: ${activePath}`,
      res.media_label || "",
      res.media_specs || "",
      isDraft && res.recommended_folder ? `Sugerido: ${res.recommended_folder}` : "",
      res.model_used ? `IA: ${SB.shortModelLabel(res.model_used)}` : "",
    ]
      .filter(Boolean)
      .map((item) => `<span class="mono-pill">${SB.esc(item)}</span>`)
      .join("");

    // Strip redundant leading H1 + leading abstract/blockquote when displayed inside result-card header
    let bodyMarkdown = String(res.markdown || "")
      .replace(/^\ufeff?---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)/, "")
      .trimStart();
    bodyMarkdown = bodyMarkdown.replace(/^# [^\n]+\r?\n+/, "");
    bodyMarkdown = bodyMarkdown.replace(/^(?:> [^\n]*(?:\r?\n|$))+/, "").trimStart();

    const primaryAction = isDraft
      ? `<button id="approve-save-btn" class="btn-mono-white btn-sm" type="button">Guardar en ${SB.esc(res.recommended_folder)}</button>
         <button id="edit-draft-btn" class="btn-mono-outline btn-sm" type="button">Editar nota</button>`
      : `<button id="edit-draft-btn" class="btn-mono-white btn-sm" type="button">Abrir / Editar nota</button>`;

    stage.classList.remove("hidden");
    stage.innerHTML = `
      <div class="result-card">
        <div class="result-header">
          <div>
            <h2 class="result-title">${SB.esc(st.title || "Nota estructurada")}</h2>
            <div class="pill-row result-meta-bar" style="margin:6px 0 0">${metaBadges}</div>
          </div>
          <button id="clear-stage-btn" class="btn-mono-ghost btn-xs" type="button">Limpiar</button>
        </div>

        ${res.ai_warning ? `<div class="field-hint" style="margin-bottom:10px">${SB.esc(res.ai_warning)}</div>` : ""}

        <div class="result-desc">${SB.esc(st.description || "")}</div>

        <div class="pill-row">${tags}${keywords}</div>
        ${related ? `<div style="margin:8px 0;font-size:12px;color:var(--text-secondary)">Relaciones: ${related}</div>` : ""}

        <div style="margin-top:14px">${SB.renderMarkdown(bodyMarkdown, { collapseAppendix: true })}</div>

        <div class="result-actions">
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${primaryAction}
            <button id="quick-flashcards-btn" class="btn-mono-ghost btn-sm" type="button">Flashcards</button>
            <button id="quick-canvas-btn" class="btn-mono-ghost btn-sm" type="button">Mapa .canvas</button>
          </div>
          <button id="delete-draft-btn" class="btn-mono-ghost btn-sm" type="button">Eliminar</button>
        </div>
      </div>
    `;

    document.getElementById("clear-stage-btn").onclick = () => {
      stage.classList.add("hidden");
      stage.innerHTML = "";
      SB.saveWorkspaceState({ lastResultView: null });
    };

    document.getElementById("delete-draft-btn").onclick = async () => {
      const ok = await SB.deleteNoteWithConfirm(activePath, () => {
        stage.classList.add("hidden");
        stage.innerHTML = "";
        SB.saveWorkspaceState({ lastResultView: null });
      });
      if (ok) SB.toast(isDraft ? "Borrador eliminado" : "Nota eliminada");
    };

    const approveBtn = document.getElementById("approve-save-btn");
    if (approveBtn) {
      approveBtn.onclick = async () => {
        approveBtn.disabled = true;
        try {
          const out = await SB.api("/api/inbox/approve", {
            method: "POST",
            body: { draft_path: activePath, target_folder: res.recommended_folder },
          });
          activePath = out.to;
          approveBtn.textContent = `Guardado en ${out.to}`;
          SB.saveWorkspaceState({
            lastResultView: {
              kind: "structured",
              data: { ...res, note_path: out.to, saved_direct: true },
            },
          });
          SB.toast(`Guardado en ${out.to}`);
          await SB.refreshTopStatus({ force: true });
        } catch (err) {
          SB.toast(err.message, "error");
          approveBtn.disabled = false;
        }
      };
    }

    document.getElementById("edit-draft-btn").onclick = () => SB.openNoteModal(activePath);

    document.getElementById("quick-flashcards-btn").onclick = async () => {
      try {
        SB.toast("Generando flashcards...");
        const fc = await SB.api("/api/study/generate", {
          method: "POST",
          body: { action: "flashcards", topic: st.title, note_paths: [activePath] },
        });
        SB.renderStudyOutputModal(`Flashcards · ${st.title}`, "flashcards", fc);
      } catch (err) {
        SB.toast(err.message, "error");
      }
    };

    document.getElementById("quick-canvas-btn").onclick = async () => {
      try {
        const cv = await SB.api("/api/canvas/generate", {
          method: "POST",
          body: { topic: st.title, note_paths: [activePath] },
        });
        SB.toast(`Canvas creado: ${cv.path}`);
      } catch (err) {
        SB.toast(err.message, "error");
      }
    };
  }

  function renderWebSearchResults(query, results) {
    const stage = document.getElementById("result-stage");
    stage.classList.remove("hidden");

    const itemsHtml = results.length
      ? results
          .map(
            (r, idx) => `
            <div class="chat-entry" style="margin-bottom:10px">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">
                <div style="flex:1;min-width:200px">
                  <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:3px">
                    <span class="mono-pill">${SB.esc(r.source_badge || "Web")}</span>
                    <span style="font-size:14px;font-weight:600;color:var(--text-white)">${SB.esc(r.title)}</span>
                  </div>
                  <div class="field-hint" style="margin:2px 0 6px;word-break:break-all">${SB.esc(r.source_domain || r.url)}</div>
                  <div style="font-size:13px;color:var(--text-secondary);line-height:1.45">${SB.esc(r.snippet || "")}</div>
                </div>
                <div style="display:flex;gap:6px;flex-shrink:0">
                  <a class="btn-mono-ghost btn-xs" href="${SB.esc(r.url)}" target="_blank" rel="noopener noreferrer">Abrir</a>
                  <button type="button" class="btn-mono-outline btn-xs web-save-one-btn" data-idx="${idx}">Guardar esta web</button>
                </div>
              </div>
            </div>
          `
          )
          .join("")
      : `<div class="field-hint">No se encontraron resultados web para esa consulta.</div>`;

    stage.innerHTML = `
      <div class="result-card">
        <div class="result-header">
          <div>
            <h2 class="result-title">Resultados verificados · «${SB.esc(query)}»</h2>
            <div class="field-hint" style="margin-top:3px">${results.length} fuentes clasificadas por rigor (estudios revisados, enciclopedia, docs y web)</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${results.length ? `<button id="web-research-save-btn" class="btn-mono-white btn-sm" type="button">Investigar y guardar síntesis IA</button>` : ""}
            <button id="web-clear-btn" class="btn-mono-ghost btn-xs" type="button">Limpiar</button>
          </div>
        </div>
        <div style="margin-top:10px">${itemsHtml}</div>
      </div>
    `;

    stage.querySelector("#web-clear-btn").onclick = () => {
      stage.classList.add("hidden");
      stage.innerHTML = "";
      SB.saveWorkspaceState({ lastResultView: null });
    };

    stage.querySelectorAll(".web-save-one-btn").forEach((btn) => {
      btn.onclick = async () => {
        const hit = results[Number(btn.dataset.idx)];
        if (!hit || isBusy) return;
        setBusy(true);
        showLoadingStage(`Extrayendo y estructurando «${hit.title}» en Obsidian...`);
        try {
          await SB.jobs.run("ingest", {
            body: { url: hit.url, title: hit.title, use_ai: true, model: SB.getSelectedModel() },
          });
        } catch (err) {
          setBusy(false);
          SB.toast(err.message, "error");
        }
      };
    });

    const researchBtn = stage.querySelector("#web-research-save-btn");
    if (researchBtn) {
      researchBtn.onclick = async () => {
        if (isBusy) return;
        setBusy(true);
        showLoadingStage(`Leyendo múltiples fuentes y sintetizando guía sobre «${query}»...`);
        try {
          await SB.jobs.run("web_research", {
            body: { query, max_sources: 4, model: SB.getSelectedModel() },
          });
        } catch (err) {
          setBusy(false);
          SB.toast(err.message, "error");
        }
      };
    }
  }

  async function handleWebSearch() {
    if (isBusy) return;
    const input = document.getElementById("omni-input");
    const query = input.value.trim();
    if (!query) {
      SB.toast("Escribe o dicta un tema para buscar en internet");
      return;
    }

    setBusy(true);
    showLoadingStage(`Buscando en internet sobre «${query}»...`);

    try {
      await SB.jobs.run("web_search", {
        body: { query, max_results: 6 },
      });
    } catch (err) {
      setBusy(false);
      renderErrorCard(err.message);
    }
  }

  async function handleAskOrSearch(customText = null) {
    if (isBusy) return;
    const input = document.getElementById("omni-input");
    const question = (customText !== null ? customText : input.value).trim();
    if (!question) {
      SB.toast("Escribe o dicta una pregunta o búsqueda");
      return;
    }

    if (customText === null) {
      input.value = "";
      autoResizeTextarea(input);
      renderAttachments();
      SB.saveWorkspaceState({ omniDraft: "" });
    }

    setBusy(true);
    threadMessages.push({ role: "user", content: question });
    persistThread();
    renderAskThread(true);

    const mode = document.getElementById("omni-chat-mode")?.value || "agent";
    try {
      await SB.jobs.run("chat", {
        body: {
          message: question,
          conversation_id: SB.state.activeConvId,
          mode,
          model: SB.getSelectedModel(),
        },
        callbacks: {
          onAccepted: (res) => {
            if (res.conversation_id) {
              SB.state.activeConvId = res.conversation_id;
              persistThread();
            }
          },
        },
      });
    } catch (err) {
      setBusy(false);
      threadMessages.push({ role: "assistant", content: `Error: ${err.message}`, model: "error" });
      persistThread();
      renderAskThread(false);
    }
  }

  function renderAskThread(loading) {
    const stage = document.getElementById("result-stage");
    stage.classList.remove("hidden");

    const entries = threadMessages
      .map((m, idx) => {
        const isUser = m.role === "user";
        const body = isUser ? `<div style="white-space:pre-wrap">${SB.esc(m.content)}</div>` : SB.renderMarkdown(m.content);
        const sources = (m.sources || []).length
          ? `<div class="pill-row">${m.sources
              .map((s) => `<button type="button" class="mono-pill" data-open-note="${SB.esc(s.path)}">${SB.esc(s.note || s.path)}</button>`)
              .join("")}</div>`
          : "";
        const confs = (m.pending_confirmations || []).length
          ? `<div style="margin-top:10px">${m.pending_confirmations
              .map(
                (c) => `<button type="button" class="btn-mono-white btn-sm inline-conf-btn" data-conf-id="${SB.esc(c.id)}">Confirmar: ${SB.esc(c.tool_name)}</button>`
              )
              .join(" ")}</div>`
          : "";
        const actions = !isUser
          ? `<div style="display:flex;gap:8px;margin-top:10px">
               <button type="button" class="btn-mono-ghost btn-xs copy-ans-btn" data-idx="${idx}">Copiar</button>
             </div>`
          : "";
        return `
          <div class="chat-entry ${isUser ? "user" : ""}">
            <div class="chat-entry-meta">
              <span>${isUser ? "Tú" : "SECOND BRAIN"}</span>
              <span>${m.model ? SB.esc(m.model) : ""}</span>
            </div>
            ${body}
            ${sources}
            ${confs}
            ${actions}
          </div>
        `;
      })
      .join("");

    const loadingCard = loading
      ? `<div class="chat-entry"><div class="skeleton" style="width:72%;margin-bottom:8px"></div><div class="skeleton" style="width:48%"></div></div>`
      : "";

    stage.innerHTML = `
      <div class="chat-thread">${entries}${loadingCard}</div>
      <div style="display:flex;justify-content:flex-end">
        <button id="reset-chat-btn" class="btn-mono-ghost btn-xs" type="button">Limpiar conversación</button>
      </div>
    `;

    stage.querySelectorAll(".copy-ans-btn").forEach((b) => {
      b.onclick = async () => {
        const msg = threadMessages[Number(b.dataset.idx)];
        if (msg) {
          await navigator.clipboard.writeText(msg.content);
          SB.toast("Respuesta copiada");
        }
      };
    });

    stage.querySelectorAll(".inline-conf-btn").forEach((b) => {
      b.onclick = async () => {
        const res = await SB.api("/api/confirmations");
        const conf = (res.confirmations || []).find((x) => x.id === b.dataset.confId);
        if (conf) {
          SB.openConfirmationModal(conf, () => SB.refreshTopStatus({ force: true }));
        }
      };
    });

    document.getElementById("reset-chat-btn").onclick = () => {
      threadMessages = [];
      SB.state.activeConvId = null;
      stage.classList.add("hidden");
      stage.innerHTML = "";
      SB.saveWorkspaceState({ activeConvId: null, threadMessages: [], lastResultView: null });
    };
  }

  /* Register Durable Background Job Handlers */
  SB.registerJobHandler("ingest", {
    onStart(job) {
      setBusy(true);
      showLoadingStage(job.label || "Analizando contenido y estructurando conocimiento...");
    },
    onDone: async (res) => {
      setBusy(false);
      threadMessages = [];
      SB.saveWorkspaceState({
        activeConvId: null,
        threadMessages: [],
        lastResultView: { kind: "structured", data: res },
      });
      renderStructuredResult(res);
      await SB.refreshTopStatus({ force: true });
      if (res.source_url) {
        SB.toast("Web guardada y estructurada en Obsidian");
      }
    },
    onCancel() {
      setBusy(false);
      SB.toast("Detenido");
    },
    onError(err) {
      setBusy(false);
      renderErrorCard(err.message);
    },
  });

  SB.registerJobHandler("web_search", {
    onStart(job) {
      setBusy(true);
      showLoadingStage(job.label || "Buscando en internet...");
    },
    onDone(res) {
      setBusy(false);
      const query = res.query || "";
      const results = res.results || [];
      SB.saveWorkspaceState({ lastResultView: { kind: "web_search", query, results } });
      renderWebSearchResults(query, results);
    },
    onCancel() {
      setBusy(false);
      SB.toast("Detenido");
    },
    onError(err) {
      setBusy(false);
      renderErrorCard(err.message);
    },
  });

  SB.registerJobHandler("web_research", {
    onStart(job) {
      setBusy(true);
      showLoadingStage(job.label || "Leyendo múltiples fuentes y sintetizando guía en Obsidian...");
    },
    onDone: async (synth, job) => {
      setBusy(false);
      const query = job?.payload?.query || synth.title || "";
      const enriched = {
        ...synth,
        note_path: synth.note_path,
        draft_path: synth.note_path,
        saved_direct: true,
        recommended_folder: synth.recommended_folder || "Notas/Web",
        structured: synth.structured || {
          title: synth.title,
          description: `Investigación empírica sobre ${query} (${(synth.sources || []).length} fuentes verificadas).`,
          tags: ["web", "investigacion"],
          keywords: query.split(/\s+/).filter(Boolean).slice(0, 6),
          related_links: [],
        },
      };
      threadMessages = [];
      SB.saveWorkspaceState({
        activeConvId: null,
        threadMessages: [],
        lastResultView: { kind: "structured", data: enriched },
      });
      renderStructuredResult(enriched);
      await SB.refreshTopStatus({ force: true });
      SB.toast(`Guía web guardada en ${synth.note_path}`);
    },
    onCancel() {
      setBusy(false);
      SB.toast("Detenido");
    },
    onError(err) {
      setBusy(false);
      renderErrorCard(err.message);
      SB.toast(err.message, "error");
    },
  });

  SB.registerJobHandler("chat", {
    onStart(job) {
      setBusy(true);
      const userText = job?.payload?.message || "";
      const last = threadMessages[threadMessages.length - 1];
      if (userText && (!last || last.role !== "user" || last.content !== userText)) {
        threadMessages.push({ role: "user", content: userText });
      }
      if (job?.payload?.conversation_id) {
        SB.state.activeConvId = job.payload.conversation_id;
      }
      renderAskThread(true);
    },
    onDone: async (chatRes) => {
      setBusy(false);
      if (chatRes.conversation_id) SB.state.activeConvId = chatRes.conversation_id;
      const ans = chatRes.answer || "";
      const last = threadMessages[threadMessages.length - 1];
      if (!(last && last.role === "assistant" && last.content === ans)) {
        threadMessages.push({
          role: "assistant",
          content: ans,
          model: chatRes.model_used,
          sources: chatRes.merged_sources || chatRes.sources || [],
          tool_calls: chatRes.tool_calls || [],
          pending_confirmations: chatRes.pending_confirmations || [],
        });
      }
      persistThread();
      renderAskThread(false);
      await SB.refreshTopStatus({ force: true });
    },
    onCancel() {
      setBusy(false);
      renderAskThread(false);
      SB.toast("Detenido");
    },
    onError(err) {
      setBusy(false);
      threadMessages.push({ role: "assistant", content: `Error: ${err.message}`, model: "error" });
      persistThread();
      renderAskThread(false);
    },
  });

  document.addEventListener("DOMContentLoaded", () => {
    const input = document.getElementById("omni-input");
    const modeSel = document.getElementById("omni-chat-mode");
    const card = document.getElementById("omnibox-card");
    const dropOverlay = document.getElementById("drop-overlay");
    const fileInput = document.getElementById("omni-file-input");

    // Restore unsent draft, conversation, or last viewed result across tab discards/reloads
    const saved = SB.loadWorkspaceState();
    if (saved.omniDraft && input) {
      input.value = saved.omniDraft;
      autoResizeTextarea(input);
      renderAttachments();
    }
    if (saved.chatMode && modeSel) {
      modeSel.value = saved.chatMode;
    }
    if (saved.activeConvId) {
      SB.state.activeConvId = saved.activeConvId;
    }
    if (Array.isArray(saved.threadMessages) && saved.threadMessages.length) {
      threadMessages = saved.threadMessages;
      renderAskThread(false);
    } else if (saved.lastResultView?.kind === "structured" && saved.lastResultView.data) {
      renderStructuredResult(saved.lastResultView.data);
    } else if (saved.lastResultView?.kind === "web_search") {
      renderWebSearchResults(saved.lastResultView.query || "", saved.lastResultView.results || []);
    }

    input.addEventListener("input", () => {
      autoResizeTextarea(input);
      renderAttachments();
      SB.saveWorkspaceState({ omniDraft: input.value });
    });

    if (modeSel) {
      modeSel.addEventListener("change", () => {
        SB.saveWorkspaceState({ chatMode: modeSel.value });
      });
    }

    // Enter submits Ask/Search when in conversation or Capture when file/URL attached; Shift+Enter inserts newline
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        if (attachedFile || detectUrl(input.value)) {
          handleStructureCapture();
        } else if (threadMessages.length > 0) {
          handleAskOrSearch();
        } else if (input.value.trim().endsWith("?")) {
          handleAskOrSearch();
        } else {
          handleStructureCapture();
        }
      }
    });

    fileInput.addEventListener("change", () => {
      if (fileInput.files.length) {
        attachedFile = fileInput.files[0];
        renderAttachments();
      }
    });

    // Drag & Drop directly onto the omnibox
    ["dragenter", "dragover"].forEach((evt) => {
      card.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        card.classList.add("drag-active");
        dropOverlay.classList.remove("hidden");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      card.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        card.classList.remove("drag-active");
        dropOverlay.classList.add("hidden");
      });
    });
    card.addEventListener("drop", (e) => {
      const files = e.dataTransfer?.files;
      if (files && files.length) {
        attachedFile = files[0];
        renderAttachments();
      }
    });

    document.getElementById("omni-capture-btn").onclick = handleStructureCapture;
    document.getElementById("omni-ask-btn").onclick = () => handleAskOrSearch();
    const webBtn = document.getElementById("omni-web-btn");
    if (webBtn) webBtn.onclick = handleWebSearch;
    document.getElementById("omni-stop-btn").onclick = async () => {
      await SB.jobs.cancelActive();
    };
  });
})(window.SB);
