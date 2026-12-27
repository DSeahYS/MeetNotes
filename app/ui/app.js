(() => {
  "use strict";

  const PRESET_MODELS = ["gemma4:12b", "qwen3.5:9b", "qwen3.5:4b"];
  const WHISPER_MODELS = ["turbo", "large-v3", "distil-large-v3", "medium", "small", "base.en"];

  const state = {
    booted: false,
    view: "live",
    sessionState: "IDLE",
    elapsedS: 0,
    activeMeeting: null,
    segments: [],
    liveSummary: null,
    draftTitle: "Untitled meeting",
    draftFolderId: "",
    draftTemplateId: "general",
    scratchpadDraft: "",
    liveImages: [],
    draftImages: [],
    audioLevels: { mic: 0, loopback: 0 },
    audioMonitorActive: false,
    audioDevices: { mics: [], loopbacks: [] },
    settings: {},
    ollamaStatus: { running: false, models: [], error: "" },
    whisperStatus: { device: "", compute_type: "", loaded_model: "", available_models: WHISPER_MODELS },
    overlayVisible: false,
    overlayStealth: false,
    overlayStealthSupported: true,
    hotkeyStatus: "",
    folders: [],
    selectedFolderId: null,
    folderDetail: null,
    folderPreview: null,
    folderChatPending: false,
    folderChatStreamId: null,
    templates: [],
    selectedTemplateId: null,
    meetings: [],
    historyFolderFilter: "",
    historyQuery: "",
    selectedMeetingId: null,
    selectedMeetingDetail: null,
    historySearchTimer: null,
    historyTab: "minutes",
    historyMinutesEditing: false,
    historyTemplateId: "general",
    editingSegmentId: null,
    modelPulls: {},
    transcriptAutoScroll: true,
    confirmState: {},
    pendingEvents: [],
    scratchpadTimer: null,
    elapsedTimer: null,
    lastElapsedTick: 0,
    streamingChatEl: null,
    liveSideTab: "summary",
    liveChatMessages: [],
    liveChatPending: false,
    liveChatEpoch: 0,
    streamingLiveChatEl: null,
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function normState(s) {
    return String(s || "IDLE").toUpperCase();
  }

  function normKind(k) {
    return String(k || "SPEECH").toUpperCase();
  }

  function normalizeMeetingImage(item) {
    if (!item || typeof item !== "object") return null;
    const img = item.image && typeof item.image === "object" ? item.image : item;
    return { ...img, thumb_url: item.thumb_url ?? img.thumb_url ?? "", data_url: item.data_url ?? img.data_url ?? "" };
  }

  function upsertMeetingImage(list, item) {
    const norm = normalizeMeetingImage(item);
    if (!norm) return list;
    const idx = norm.id ? list.findIndex((i) => i.id === norm.id) : -1;
    if (idx >= 0) list[idx] = { ...list[idx], ...norm };
    else list.push(norm);
    return list;
  }

  function fileToDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
      reader.onerror = () => reject(reader.error || new Error("Failed to read image"));
      reader.readAsDataURL(file);
    });
  }

  function imageFilenameFromFile(file) {
    if (file && file.name && file.name !== "image.png") return file.name;
    const rawExt = file && file.type ? String(file.type).split("/")[1] || "png" : "png";
    const ext = rawExt.replace("jpeg", "jpg").replace(/[^a-z0-9]/gi, "") || "png";
    return `screenshot.${ext}`;
  }

  function imageCardHtml(img, confirmKey = "") {
    const isDraft = Boolean(img.isDraft);
    const tsLabel = isDraft ? "Draft" : fmtTimer(img.start_s);
    const src = img.thumb_url || img.data_url || "";
    const armed = confirmKey ? isArmed(confirmKey) : false;
    return `
      <div class="img-card" data-img-id="${esc(img.id)}">
        <button class="img-thumb-btn" type="button" data-img-zoom="${esc(img.id)}" title="Click to zoom screenshot">
          <img class="img-thumb" src="${esc(src)}" alt="${esc(img.caption || img.filename || "Screenshot")}">
        </button>
        <div class="img-card-meta">
          <span class="img-ts mono${isDraft ? " draft" : ""}">${esc(tsLabel)}</span>
          <button class="img-remove${armed ? " armed" : ""}" type="button" data-img-remove="${esc(img.id)}" title="${armed ? "Click again to delete" : "Remove screenshot"}" aria-label="Remove screenshot">${armed ? "Sure?" : "&times;"}</button>
        </div>
        <input class="img-caption-input" type="text" data-img-caption="${esc(img.id)}" data-saved-caption="${esc(img.caption || "")}" value="${esc(img.caption || "")}" placeholder="Add caption…" aria-label="Screenshot caption">
      </div>
    `;
  }

  function imagesStripHtml(images, opts = {}) {
    const list = Array.isArray(images) ? images : [];
    if (!list.length) {
      if (opts.emptyText) return `<div class="img-empty-tip">${esc(opts.emptyText)}</div>`;
      return "";
    }
    const cls = opts.grid ? "img-strip img-grid" : "img-strip";
    return `<div class="${cls}">${list.map((img) => imageCardHtml(img, opts.confirmPrefix ? `${opts.confirmPrefix}-${img.id}` : "")).join("")}</div>`;
  }

  function bindImageStripEvents(container, images, opts = {}) {
    if (!container) return;
    container.querySelectorAll("[data-img-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const img = images.find((i) => String(i.id) === btn.dataset.imgZoom);
        if (img) openImageLightbox(img);
      });
    });

    container.querySelectorAll("[data-img-caption]").forEach((input) => {
      const imgId = input.dataset.imgCaption;
      const saveCaption = async () => {
        const img = images.find((i) => String(i.id) === imgId);
        if (!img) return;
        const val = input.value.trim();
        const prev = input.dataset.savedCaption ?? "";
        if (val === prev) return;
        if (img.isDraft) {
          img.caption = val;
          input.dataset.savedCaption = val;
          return;
        }
        input.dataset.savedCaption = val;
        const res = await callApi("update_meeting_image_caption", img.id, val);
        if (!res.ok) {
          input.value = prev;
          input.dataset.savedCaption = prev;
          toast(res.error || "Failed to save caption", "err");
          return;
        }
        img.caption = res.image && typeof res.image.caption === "string" ? res.image.caption : val;
        input.dataset.savedCaption = img.caption;
      };
      input.addEventListener("input", () => {
        const img = images.find((i) => String(i.id) === imgId);
        if (img && img.isDraft) {
          img.caption = input.value;
          input.dataset.savedCaption = input.value;
        }
      });
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          input.blur();
        }
      });
      input.addEventListener("blur", saveCaption);
    });

    container.querySelectorAll("[data-img-remove]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const imgId = btn.dataset.imgRemove;
        const idx = images.findIndex((i) => String(i.id) === imgId);
        if (idx < 0) return;
        const img = images[idx];
        if (img.isDraft) {
          images.splice(idx, 1);
          if (opts.onChange) opts.onChange();
          return;
        }
        if (opts.confirmPrefix) {
          const key = `${opts.confirmPrefix}-${img.id}`;
          if (setConfirm(key, () => { if (opts.onChange) opts.onChange(); })) {
            if (opts.onChange) opts.onChange();
            return;
          }
        }
        btn.disabled = true;
        const res = await callApi("delete_meeting_image", img.id);
        if (!res.ok) {
          btn.disabled = false;
          toast(res.error || "Failed to delete screenshot", "err");
          return;
        }
        const liveIdx = images.findIndex((i) => String(i.id) === imgId);
        if (liveIdx >= 0) images.splice(liveIdx, 1);
        if (opts.onChange) opts.onChange();
        toast("Screenshot removed", "ok", 1800);
      });
    });
  }

  async function openImageLightbox(img) {
    if (!img) return;
    const isDraft = Boolean(img.isDraft);
    const tsLabel = isDraft ? "Draft" : fmtTimer(img.start_s);
    const initialSrc = img.data_url || img.thumb_url || "";
    const dims = img.width && img.height ? `<span class="mono dim" style="font-size:11.5px">${Number(img.width)}&times;${Number(img.height)}</span>` : "";
    const captionHtml = img.caption
      ? `<p class="lightbox-caption">${esc(img.caption)}</p>`
      : `<p class="lightbox-caption dim">No caption</p>`;
    openModal(
      `Screenshot · ${tsLabel}`,
      `
        <div class="lightbox-wrap">
          <img class="lightbox-img" id="lightboxImg" data-img-id="${esc(img.id)}" src="${esc(initialSrc)}" alt="${esc(img.caption || img.filename || "Screenshot")}">
        </div>
        <div class="lightbox-meta">
          <span class="badge badge-screenshot">${esc(tsLabel)}</span>
          ${dims}
          ${img.filename ? `<span class="mono dim truncate" style="font-size:11.5px">${esc(img.filename)}</span>` : ""}
        </div>
        ${captionHtml}
      `,
      `<button class="btn btn-secondary" id="lbCloseBtn" type="button">Close</button>`,
      async (bd) => {
        const modalEl = bd.querySelector(".modal");
        if (modalEl) modalEl.classList.add("modal-lightbox");
        bd.querySelector("#lbCloseBtn").addEventListener("click", closeModal);
        if (isDraft || !img.id) return;
        const res = await callApi("get_meeting_image_data", img.id);
        const el = document.getElementById("lightboxImg");
        if (!el || el.dataset.imgId !== String(img.id)) return;
        if (res.ok && res.data_url) {
          el.src = res.data_url;
        } else if (!res.ok) {
          toast(res.error || "Could not load full-size screenshot", "err");
        }
      }
    );
  }

  function currentLiveImages() {
    return state.activeMeeting ? state.liveImages : state.draftImages;
  }

  function updateLiveImagesDom() {
    const wrap = document.getElementById("liveImagesStrip");
    if (!wrap) return;
    const imgs = currentLiveImages();
    const active = document.activeElement;
    const restoreId = active && active.dataset && wrap.contains(active) ? active.dataset.imgCaption : null;
    const selStart = restoreId ? active.selectionStart : null;
    const selEnd = restoreId ? active.selectionEnd : null;
    wrap.innerHTML = imagesStripHtml(imgs, {
      emptyText: "Tip: Paste screenshots (Ctrl+V) here—live summaries & final minutes read them locally.",
    });
    bindImageStripEvents(wrap, imgs, { onChange: updateLiveImagesDom });
    if (restoreId) {
      const next = wrap.querySelector(`[data-img-caption="${CSS.escape(String(restoreId))}"]`);
      if (next) {
        next.focus();
        if (selStart !== null && selEnd !== null) next.setSelectionRange(selStart, selEnd);
      }
    }
  }

  async function addLiveImageFromDataUrl(dataUrl, filename = "screenshot.png") {
    if (!dataUrl) return;
    if (state.activeMeeting && state.activeMeeting.id) {
      const meetingId = state.activeMeeting.id;
      const res = await callApi("add_meeting_image", meetingId, dataUrl, "", filename);
      if (!res.ok) {
        toast(res.error || "Failed to add screenshot", "err");
        return;
      }
      if (state.activeMeeting && state.activeMeeting.id === meetingId) {
        upsertMeetingImage(state.liveImages, { ...(res.image || {}), thumb_url: res.thumb_url || dataUrl });
        if (res.segment) upsertSegment(res.segment);
        if (state.view === "live") updateLiveImagesDom();
      }
      toast("Screenshot added", "ok", 1800);
      return;
    }
    state.draftImages.push({
      id: `draft-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      isDraft: true,
      data_url: dataUrl,
      thumb_url: dataUrl,
      filename,
      caption: "",
      start_s: 0,
    });
    if (state.view === "live") updateLiveImagesDom();
    toast("Draft screenshot attached", "ok", 1800);
  }

  function pickDraftImagesViaFileInput() {
    const picker = document.createElement("input");
    picker.type = "file";
    picker.accept = "image/*";
    picker.multiple = true;
    picker.style.display = "none";
    document.body.appendChild(picker);
    picker.addEventListener("change", async () => {
      const files = Array.from(picker.files || []);
      picker.remove();
      for (const file of files) {
        try {
          const dataUrl = await fileToDataUrl(file);
          await addLiveImageFromDataUrl(dataUrl, imageFilenameFromFile(file));
        } catch (err) {
          toast(err && err.message ? err.message : "Could not read image", "err");
        }
      }
    });
    picker.click();
  }

  async function handleLiveImagePaste(e) {
    if (state.view !== "live") return;
    const modal = document.getElementById("modalBackdrop");
    if (modal && !modal.classList.contains("hidden")) return;
    const items = e.clipboardData && e.clipboardData.items ? Array.from(e.clipboardData.items) : [];
    const imageItems = items.filter((it) => it.kind === "file" && /^image\//i.test(it.type || ""));
    if (!imageItems.length) return;
    e.preventDefault();
    for (const item of imageItems) {
      const file = item.getAsFile();
      if (!file) continue;
      try {
        const dataUrl = await fileToDataUrl(file);
        await addLiveImageFromDataUrl(dataUrl, imageFilenameFromFile(file));
      } catch (err) {
        toast(err && err.message ? err.message : "Could not read pasted image", "err");
      }
    }
  }

  function fmtTimer(sec) {
    const total = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const mm = String(m).padStart(2, "0");
    const ss = String(s).padStart(2, "0");
    return h > 0 ? `${String(h).padStart(2, "0")}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  function fmtTokens(n) {
    const num = Math.max(0, Math.round(Number(n) || 0));
    if (num >= 1000) return `${(num / 1000).toFixed(num >= 10000 ? 0 : 1)}k`;
    return String(num);
  }

  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function fmtSource(src) {
    if (typeof src === "string") return src;
    if (!src || typeof src !== "object") return "";
    return src.label || src.title || src.name || src.filename || src.type || "";
  }

  function fmtListItem(item) {
    if (typeof item === "string") return item;
    if (!item || typeof item !== "object") return "";
    if (item.text) {
      const parts = [item.text];
      if (item.owner) parts.push(`(${item.owner})`);
      if (item.due) parts.push(`— due ${item.due}`);
      return parts.join(" ");
    }
    return item.title || item.description || JSON.stringify(item);
  }

  // Escape HTML first so markdown formatting regexes can never emit unescaped user/LLM markup.
  function renderMarkdown(raw) {
    const text = String(raw || "").replace(/\r\n/g, "\n");
    if (!text.trim()) return `<p class="dim">No content yet.</p>`;

    const blocks = [];
    const fenced = text.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
      const idx = blocks.length;
      blocks.push(`<pre><code>${esc(code.replace(/\n$/, ""))}</code></pre>`);
      return `\u0000BLOCK_${idx}\u0000`;
    });

    const lines = fenced.split("\n");
    const out = [];
    let listType = null;

    const closeList = () => {
      if (listType) {
        out.push(`</${listType}>`);
        listType = null;
      }
    };

    const inline = (s) => {
      let html = esc(s);
      html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
      html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      html = html.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
      return html;
    };

    for (const rawLine of lines) {
      const line = rawLine.trimEnd();
      const blockMatch = line.match(/^\u0000BLOCK_(\d+)\u0000$/);
      if (blockMatch) {
        closeList();
        out.push(blocks[Number(blockMatch[1])]);
        continue;
      }
      if (!line.trim()) {
        closeList();
        continue;
      }
      const h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) {
        closeList();
        const lvl = h[1].length;
        out.push(`<h${lvl}>${inline(h[2])}</h${lvl}>`);
        continue;
      }
      if (/^---+$/.test(line.trim())) {
        closeList();
        out.push("<hr>");
        continue;
      }
      const bq = line.match(/^>\s?(.*)$/);
      if (bq) {
        closeList();
        out.push(`<blockquote>${inline(bq[1])}</blockquote>`);
        continue;
      }
      const chk = line.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)$/);
      if (chk) {
        if (listType !== "ul") {
          closeList();
          out.push("<ul>");
          listType = "ul";
        }
        const checked = chk[1].toLowerCase() === "x";
        out.push(`<li class="md-check"><span class="md-check-box${checked ? " checked" : ""}">${checked ? "&#10003;" : ""}</span><span>${inline(chk[2])}</span></li>`);
        continue;
      }
      const ul = line.match(/^\s*[-*]\s+(.*)$/);
      if (ul) {
        if (listType !== "ul") {
          closeList();
          out.push("<ul>");
          listType = "ul";
        }
        out.push(`<li>${inline(ul[1])}</li>`);
        continue;
      }
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (ol) {
        if (listType !== "ol") {
          closeList();
          out.push("<ol>");
          listType = "ol";
        }
        out.push(`<li>${inline(ol[1])}</li>`);
        continue;
      }
      closeList();
      out.push(`<p>${inline(line)}</p>`);
    }
    closeList();
    return out.join("\n");
  }

  function toast(msg, kind = "info", durationMs = 3200) {
    const stack = document.getElementById("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = String(msg || "");
    stack.appendChild(el);
    window.setTimeout(() => el.remove(), durationMs);
  }

  function getApi() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function callApi(method, ...args) {
    const api = getApi();
    if (!api || typeof api[method] !== "function") {
      return { ok: false, error: `Bridge method unavailable: ${method}` };
    }
    try {
      const res = await api[method](...args);
      if (res && typeof res === "object") return res;
      return { ok: true, value: res };
    } catch (err) {
      return { ok: false, error: err && err.message ? err.message : String(err) };
    }
  }

  function setConfirm(key, onTimeout) {
    if (state.confirmState[key]) {
      window.clearTimeout(state.confirmState[key]);
      delete state.confirmState[key];
      return false;
    }
    state.confirmState[key] = window.setTimeout(() => {
      delete state.confirmState[key];
      if (onTimeout) onTimeout();
    }, 5000);
    return true;
  }

  function clearConfirm(key) {
    if (state.confirmState[key]) {
      window.clearTimeout(state.confirmState[key]);
      delete state.confirmState[key];
    }
  }

  function isArmed(key) {
    return Boolean(state.confirmState[key]);
  }

  function syncSidebarStatus() {
    const dot = document.getElementById("sidebarOllamaDot");
    const modelLbl = document.getElementById("sidebarModelLabel");
    const whisperLbl = document.getElementById("sidebarWhisperLabel");
    const liveDot = document.getElementById("navLiveDot");
    const ovBtn = document.getElementById("sidebarOverlayBtn");

    if (dot) {
      dot.className = `dot ${state.ollamaStatus.running ? "ok" : "err"}`;
    }
    if (modelLbl) {
      modelLbl.textContent = state.settings.ollama_model || (state.ollamaStatus.running ? "no model" : "Ollama offline");
    }
    if (whisperLbl) {
      const dev = state.whisperStatus.device || state.settings.whisper_device || "auto";
      const wm = state.whisperStatus.loaded_model || state.settings.whisper_model || "—";
      whisperLbl.textContent = `Whisper: ${wm} · ${dev}`;
    }
    if (liveDot) {
      liveDot.classList.toggle("hidden", state.sessionState === "IDLE");
    }
    if (ovBtn) {
      ovBtn.classList.toggle("btn-primary", state.overlayVisible);
      ovBtn.classList.toggle("btn-secondary", !state.overlayVisible);
    }
  }

  function startElapsedLoop() {
    if (state.elapsedTimer) window.clearInterval(state.elapsedTimer);
    state.lastElapsedTick = Date.now();
    state.elapsedTimer = window.setInterval(() => {
      if (state.sessionState === "RECORDING") {
        const now = Date.now();
        const dt = (now - state.lastElapsedTick) / 1000;
        state.lastElapsedTick = now;
        state.elapsedS += dt;
        const el = document.getElementById("liveTimerText");
        if (el) el.textContent = fmtTimer(state.elapsedS);
      } else {
        state.lastElapsedTick = Date.now();
      }
    }, 500);
  }

  function switchView(viewName) {
    if (viewName !== "live" && state.audioMonitorActive) {
      state.audioMonitorActive = false;
      callApi("toggle_audio_monitor", false);
    }
    state.view = viewName;
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewName}`);
    });
    closePopover();
    renderCurrentView();
    if (viewName === "folders") {
      refreshFolders(state.selectedFolderId).then(() => {
        if (state.view === "folders") renderFoldersView();
      });
    } else if (viewName === "history") {
      refreshMeetings().then(async () => {
        if (state.selectedMeetingId && !state.meetings.some((m) => m.id === state.selectedMeetingId)) {
          state.selectedMeetingId = null;
          state.selectedMeetingDetail = null;
        }
        if (state.selectedMeetingId) await loadMeetingDetail(state.selectedMeetingId);
        if (state.view === "history") renderHistoryView();
      });
    }
  }

  function renderCurrentView() {
    if (state.view === "live") renderLiveView();
    else if (state.view === "folders") renderFoldersView();
    else if (state.view === "history") renderHistoryView();
    else if (state.view === "models") renderModelsView();
    else if (state.view === "settings") renderSettingsView();
    syncSidebarStatus();
  }

  function closePopover() {
    const pop = document.getElementById("contextPopover");
    if (pop) pop.classList.add("hidden");
  }

  function closeModal() {
    const bd = document.getElementById("modalBackdrop");
    if (bd) {
      bd.classList.add("hidden");
      bd.innerHTML = "";
    }
  }

  function openModal(title, bodyHtml, footerHtml, onMount) {
    const bd = document.getElementById("modalBackdrop");
    if (!bd) return;
    bd.innerHTML = `
      <div class="modal" role="document">
        <div class="modal-header">
          <h3 class="modal-title">${esc(title)}</h3>
          <button class="btn btn-ghost btn-sm" id="modalCloseX" type="button" aria-label="Close">&times;</button>
        </div>
        <div class="modal-body">${bodyHtml}</div>
        <div class="modal-footer">${footerHtml}</div>
      </div>
    `;
    bd.classList.remove("hidden");
    bd.querySelector("#modalCloseX").addEventListener("click", closeModal);
    bd.onclick = (e) => {
      if (e.target === bd) closeModal();
    };
    if (onMount) onMount(bd);
  }

  function folderOptionsHtml(selectedId, includeUnfiledLabel = "Unfiled") {
    const cur = selectedId || "";
    const opts = [`<option value=""${cur === "" ? " selected" : ""}>${esc(includeUnfiledLabel)}</option>`];
    for (const f of state.folders) {
      opts.push(`<option value="${esc(f.id)}"${f.id === cur ? " selected" : ""}>${esc(f.name)}</option>`);
    }
    return opts.join("");
  }

  function templateOptionsHtml(selectedId) {
    const list = state.templates.length
      ? state.templates
      : [
          { id: "general", name: "General" },
          { id: "one_on_one", name: "1-on-1" },
          { id: "standup", name: "Standup" },
          { id: "client_call", name: "Client Call" },
        ];
    return list
      .map((t) => `<option value="${esc(t.id)}"${t.id === selectedId ? " selected" : ""}>${esc(t.name)}</option>`)
      .join("");
  }

  function getContextInfo() {
    const budget = Number(state.settings.num_ctx) || 16384;
    if (state.liveSummary && Array.isArray(state.liveSummary.context_sources) && state.liveSummary.context_sources.length) {
      const sources = state.liveSummary.context_sources;
      const docs = sources.filter((s) => {
        const str = fmtSource(s).toLowerCase();
        return (typeof s === "object" && (s.type === "doc" || s.kind === "doc")) || str.includes(".md");
      }).length;
      const prior = sources.filter((s) => {
        const str = fmtSource(s).toLowerCase();
        return (typeof s === "object" && (s.type === "meeting" || s.kind === "meeting")) || str.includes("meeting") || str.includes("prior");
      }).length;
      const est = Number(state.liveSummary.estimated_tokens) || 0;
      return { docs, prior, est, budget, sources, truncated: false };
    }
    const preview = state.folderPreview;
    if (preview && (state.activeMeeting ? state.activeMeeting.folder_id : state.draftFolderId)) {
      const sources = Array.isArray(preview.sources) ? preview.sources : [];
      const docs = sources.filter((s) => {
        const str = fmtSource(s).toLowerCase();
        return (typeof s === "object" && (s.type === "doc" || s.kind === "doc")) || str.includes(".md") || str.includes("doc:");
      }).length;
      const prior = sources.filter((s) => {
        const str = fmtSource(s).toLowerCase();
        return (typeof s === "object" && (s.type === "meeting" || s.kind === "meeting")) || str.includes("meeting") || str.includes("prior");
      }).length;
      return {
        docs,
        prior,
        est: Number(preview.estimated_tokens) || 0,
        budget: Number(preview.budget_tokens) || budget,
        sources,
        truncated: Boolean(preview.truncated),
      };
    }
    return { docs: 0, prior: 0, est: 0, budget, sources: [], truncated: false };
  }

  function contextBadgeLabel() {
    const info = getContextInfo();
    return `Docs: ${info.docs} · Prior: ${info.prior} · ~${fmtTokens(info.est)} / ${fmtTokens(info.budget)} ctx`;
  }

  async function refreshLiveFolderPreview(folderId) {
    if (!folderId) {
      state.folderPreview = null;
      const btn = document.getElementById("contextBudgetBtn");
      if (btn) btn.textContent = contextBadgeLabel();
      return;
    }
    const res = await callApi("get_folder_detail", folderId);
    if (res.ok) {
      state.folderPreview = res.context_preview || null;
      const btn = document.getElementById("contextBudgetBtn");
      if (btn) btn.textContent = contextBadgeLabel();
    }
  }

  function showContextPopover(anchorEl) {
    const pop = document.getElementById("contextPopover");
    if (!pop) return;
    if (!pop.classList.contains("hidden")) {
      closePopover();
      return;
    }
    const info = getContextInfo();
    const sourcesHtml = info.sources.length
      ? info.sources.map((s) => `<span class="chip">${esc(fmtSource(s))}</span>`).join("")
      : `<span class="dim">No folder context attached. Select a folder with pinned docs or prior meetings.</span>`;
    pop.innerHTML = `
      <div class="row">
        <strong style="font-size:12.5px">Context sources</strong>
        <span class="spacer"></span>
        <span class="mono muted" style="font-size:11.5px">~${fmtTokens(info.est)} / ${fmtTokens(info.budget)}</span>
      </div>
      ${info.truncated ? `<div class="badge badge-bookmark">Truncated to fit num_ctx budget</div>` : ""}
      <div class="chip-list">${sourcesHtml}</div>
    `;
    const rect = anchorEl.getBoundingClientRect();
    pop.style.top = `${Math.min(window.innerHeight - 160, rect.bottom + 6)}px`;
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - 352, rect.right - 340))}px`;
    pop.classList.remove("hidden");
  }

  // ==================== LIVE VIEW ====================

  function segmentHtml(seg) {
    const kind = normKind(seg.kind);
    const ts = fmtTimer(seg.start_s);
    const spkLow = String(seg.speaker || "").toLowerCase();
    const isScreenshot = spkLow === "screenshot";
    const isNote = spkLow === "note";
    if (kind === "BOOKMARK") {
      if (isNote) {
        return `
          <div class="segment-card note" data-seg-id="${esc(seg.id)}">
            <div class="segment-meta">
              <span class="badge badge-note">Note</span>
              <span class="mono dim">${ts}</span>
            </div>
            <p class="segment-text">${esc(seg.text || "")}</p>
          </div>
        `;
      }
      if (isScreenshot) {
        return `
          <div class="segment-card screenshot" data-seg-id="${esc(seg.id)}">
            <div class="segment-meta">
              <span class="badge badge-screenshot">Screenshot</span>
              <span class="mono dim">${ts}</span>
            </div>
            <p class="segment-text">${esc(seg.text || "Captured screenshot")}</p>
          </div>
        `;
      }
      return `
        <div class="segment-card bookmark" data-seg-id="${esc(seg.id)}">
          <div class="segment-meta">
            <span class="badge badge-bookmark">Bookmark</span>
            <span class="mono dim">${ts}</span>
          </div>
          <p class="segment-text">${esc(seg.text || "Bookmarked moment")}</p>
        </div>
      `;
    }
    const isYou = String(seg.speaker || "").toLowerCase() === "you";
    const cls = isYou ? "you" : "others";
    return `
      <div class="segment-card ${cls}${seg.is_provisional ? " provisional" : ""}" data-seg-id="${esc(seg.id)}">
        <div class="segment-meta">
          <span class="badge badge-${cls}">${esc(seg.speaker || "Others")}</span>
          <span class="mono dim">${ts}</span>
          ${seg.is_provisional ? `<span class="dim">live</span>` : ""}
        </div>
        <p class="segment-text">${esc(seg.text || "")}</p>
      </div>
    `;
  }

  function renderLiveSummaryBody(summary) {
    if (!summary) {
      return `<p class="dim" style="margin:0;font-size:12.5px">Live rolling notes appear here during recording.</p>`;
    }
    const bullets = Array.isArray(summary.bullets) ? summary.bullets : [];
    const actions = Array.isArray(summary.action_items) ? summary.action_items : [];
    const questions = Array.isArray(summary.open_questions) ? summary.open_questions : [];
    const sources = Array.isArray(summary.context_sources) ? summary.context_sources : [];
    if (!bullets.length && !actions.length && !questions.length) {
      return `<p class="dim" style="margin:0;font-size:12.5px">Waiting for more transcript context…</p>`;
    }
    return `
      ${bullets.length ? `
        <div class="summary-section-label">Key Points</div>
        <ul class="bullet-list">${bullets.map((b) => `<li>${esc(fmtListItem(b))}</li>`).join("")}</ul>
      ` : ""}
      ${actions.length ? `
        <div class="summary-section-label">Action Items</div>
        <ul class="bullet-list">${actions.map((a) => `<li>${esc(fmtListItem(a))}</li>`).join("")}</ul>
      ` : ""}
      ${questions.length ? `
        <div class="summary-section-label">Open Questions</div>
        <ul class="bullet-list">${questions.map((q) => `<li>${esc(fmtListItem(q))}</li>`).join("")}</ul>
      ` : ""}
      ${sources.length ? `
        <div class="summary-section-label">Sources</div>
        <div class="chip-list">${sources.map((s) => `<span class="chip">${esc(fmtSource(s))}</span>`).join("")}</div>
      ` : ""}
    `;
  }

  function renderLiveView() {
    const root = document.getElementById("view-live");
    if (!root) return;
    const isIdle = state.sessionState === "IDLE";
    const isRec = state.sessionState === "RECORDING";
    const isPaused = state.sessionState === "PAUSED";
    const isFin = state.sessionState === "FINALIZING";
    const titleVal = state.activeMeeting ? state.activeMeeting.title : state.draftTitle;
    const folderVal = state.activeMeeting ? (state.activeMeeting.folder_id || "") : state.draftFolderId;
    const tplVal = state.activeMeeting ? (state.activeMeeting.template_id || "general") : state.draftTemplateId;
    const hotkey = state.settings.bookmark_hotkey || "Ctrl+Shift+M";
    const mics = state.audioDevices.mics || [];
    const loopbacks = state.audioDevices.loopbacks || [];
    const micIdx = state.settings.mic_device_index;
    const lbIdx = state.settings.loopback_device_index;
    const recDotCls = isRec ? "recording" : isPaused ? "paused" : isFin ? "finalizing" : "";
    const statusLabel = isRec ? "Recording" : isPaused ? "Paused" : isFin ? "Finalizing…" : "Ready";

    root.innerHTML = `
      <div class="live-topbar">
        <input class="input live-title-input" id="liveTitleInput" type="text" value="${esc(titleVal)}" placeholder="Meeting title">
        <select class="select" id="liveFolderSelect" aria-label="Meeting folder">
          ${folderOptionsHtml(folderVal, "Unfiled")}
        </select>
        <select class="select" id="liveTemplateSelect" aria-label="Meeting template" ${!isIdle ? "disabled" : ""}>
          ${templateOptionsHtml(tplVal)}
        </select>
        <button class="badge badge-btn tnum" id="contextBudgetBtn" type="button" title="Inspect context sources">${esc(contextBadgeLabel())}</button>
      </div>

      <div class="live-controls">
        <div class="audio-device">
          <div class="audio-device-row">
            <span class="badge badge-you">You</span>
            <select class="select" id="liveMicSelect" aria-label="Microphone">
              ${mics.length
                ? mics.map((d) => `<option value="${esc(d.index)}"${String(d.index) === String(micIdx) ? " selected" : ""}>${esc(d.name)}</option>`).join("")
                : `<option value="">Default mic</option>`}
            </select>
          </div>
          <div class="meter-row">
            <div class="meter"><div class="meter-fill you" id="micMeterFill" style="width:${Math.round(state.audioLevels.mic * 100)}%"></div></div>
            <span class="meter-pct" id="micMeterPct">${Math.round(state.audioLevels.mic * 100)}%</span>
            <button class="btn btn-ghost btn-xs mono" id="btnMicGainCycle" type="button" title="Click to boost mic gain (1x → 2x → 3x → 5x → 8x)" style="padding:1px 5px;font-size:10.5px;">${Number(state.settings.mic_gain ?? 1).toFixed(1).replace(/\.0$/, "")}x</button>
          </div>
        </div>

        <div class="audio-device">
          <div class="audio-device-row">
            <span class="badge badge-others">Others</span>
            <select class="select" id="liveLoopbackSelect" aria-label="System audio loopback">
              ${loopbacks.length
                ? loopbacks.map((d) => `<option value="${esc(d.index)}"${String(d.index) === String(lbIdx) ? " selected" : ""}>${esc(d.name)}</option>`).join("")
                : `<option value="">Default loopback</option>`}
            </select>
          </div>
          <div class="meter-row">
            <div class="meter"><div class="meter-fill others" id="loopbackMeterFill" style="width:${Math.round(state.audioLevels.loopback * 100)}%"></div></div>
            <span class="meter-pct" id="loopbackMeterPct">${Math.round(state.audioLevels.loopback * 100)}%</span>
          </div>
        </div>

        <div class="session-cluster">
          ${isIdle ? `
            <button class="btn ${state.audioMonitorActive ? "btn-bookmark" : "btn-secondary"} btn-sm" id="btnTestMic" type="button" title="Preview live mic and speaker levels without recording">${state.audioMonitorActive ? "Stop Test" : "Test Mic"}</button>
          ` : ""}
          <div class="timer-pill" title="${esc(statusLabel)}">
            <span class="rec-dot ${recDotCls}" id="liveRecDot"></span>
            <span id="liveTimerText">${fmtTimer(state.elapsedS)}</span>
          </div>
          ${isIdle ? `
            <button class="btn btn-primary" id="btnStartMeeting" type="button">Start</button>
          ` : ""}
          ${isRec ? `
            <button class="btn btn-secondary" id="btnPauseMeeting" type="button">Pause</button>
          ` : ""}
          ${isPaused ? `
            <button class="btn btn-primary" id="btnResumeMeeting" type="button">Resume</button>
          ` : ""}
          ${isRec || isPaused ? `
            <button class="btn btn-danger" id="btnStopMeeting" type="button">Stop</button>
          ` : ""}
          ${isFin ? `
            <button class="btn btn-secondary" type="button" disabled>Finalizing…</button>
          ` : ""}
          <button class="btn btn-bookmark" id="btnBookmark" type="button" ${!isRec && !isPaused ? "disabled" : ""}>
            <span>Bookmark</span>
            <span class="kbd">${esc(hotkey)}</span>
          </button>
          <button class="btn btn-secondary" id="btnLiveOverlay" type="button">
            ${state.overlayVisible ? "Hide Overlay" : "Overlay"}
          </button>
        </div>
      </div>

      <div class="live-workspace">
        <div class="transcript-pane">
          <div class="pane-header">
            <span class="pane-title">Live Transcript</span>
            <span class="dim tnum" id="segmentCountLabel">${state.segments.length} segments</span>
          </div>
          <div class="transcript-scroll" id="transcriptScroll">
            ${state.segments.length
              ? state.segments.map(segmentHtml).join("")
              : `<div class="empty-state">Start a meeting to see live transcription for <strong>You</strong> and <strong>Others</strong>.</div>`}
          </div>
          <button class="btn btn-secondary btn-sm jump-latest-btn${state.transcriptAutoScroll ? " hidden" : ""}" id="jumpLatestBtn" type="button">Jump to latest</button>
        </div>

        <div class="live-side">
          <div class="card live-top-card">
            <div class="card-header live-side-card-header">
              <div class="tabs live-side-tabs" role="tablist" aria-label="Live assistant panel">
                <button class="tab-btn${state.liveSideTab !== "qa" ? " active" : ""}" type="button" role="tab" aria-selected="${state.liveSideTab !== "qa" ? "true" : "false"}" data-live-side-tab="summary">Live Summary</button>
                <button class="tab-btn${state.liveSideTab === "qa" ? " active" : ""}" type="button" role="tab" aria-selected="${state.liveSideTab === "qa" ? "true" : "false"}" data-live-side-tab="qa">Ask AI</button>
              </div>
              <div class="row${state.liveSideTab === "qa" ? " hidden" : ""}" id="liveSummaryActions">
                <span class="dim tnum" id="liveSummaryMeta" style="font-size:11.5px">${state.liveSummary && state.liveSummary.updated_at ? `Updated ${esc(fmtDate(state.liveSummary.updated_at))}` : ""}</span>
                <button class="btn btn-secondary btn-xs" id="btnRefreshSummary" type="button" ${!isRec && !isPaused ? "disabled" : ""}>Refresh Now</button>
              </div>
              <div class="row${state.liveSideTab === "qa" ? "" : " hidden"}" id="liveQaActions">
                <button class="btn btn-ghost btn-xs" id="btnClearLiveChat" type="button" ${!state.liveChatMessages.length || state.liveChatPending ? "disabled" : ""}>Clear</button>
              </div>
            </div>
            <div id="liveSummaryPane" class="${state.liveSideTab === "qa" ? "hidden" : ""}">
              <div id="liveSummaryBody">${renderLiveSummaryBody(state.liveSummary)}</div>
            </div>
            <div id="liveQaPane" class="live-qa-pane${state.liveSideTab === "qa" ? "" : " hidden"}">
              <div class="chat-messages live-chat-messages" id="liveChatMessages">${renderLiveChatMessagesHtml()}</div>
              <div class="chat-input-row live-chat-input-row">
                <textarea class="textarea" id="liveChatInput" rows="1" placeholder="Ask about this meeting or folder docs… (Enter to ask)"></textarea>
                <button class="btn btn-primary btn-sm" id="btnLiveAsk" type="button" ${state.liveChatPending ? "disabled" : ""}>${state.liveChatPending ? "…" : "Ask"}</button>
              </div>
            </div>
          </div>

          <div class="card" style="flex:1;min-height:240px;">
            <div class="card-header">
              <h3 class="card-title">Scratchpad</h3>
              <div class="row">
                <span class="dim" id="scratchpadStatus" style="font-size:11.5px">${state.activeMeeting ? "Auto-saves" : "Draft"}</span>
                <button class="btn btn-secondary btn-xs" id="btnLivePostNote" type="button" title="Post note to live timeline with timestamp (Ctrl+Enter)" ${!isRec && !isPaused ? "disabled" : ""}>Post Note</button>
                <button class="btn btn-secondary btn-xs" id="btnLiveAddImage" type="button">+ Image</button>
              </div>
            </div>
            <textarea class="textarea scratchpad-box" id="liveScratchpad" placeholder="Jot running notes or live context (Ctrl+Enter posts a timestamped Note into the timeline for summaries &amp; Q&amp;A).">${esc(state.scratchpadDraft)}</textarea>
            <div id="liveImagesStrip" class="img-strip-wrap">${imagesStripHtml(currentLiveImages(), {
              emptyText: "Tip: Paste screenshots (Ctrl+V) here—live summaries & final minutes read them locally.",
            })}</div>
          </div>
        </div>
      </div>
    `;

    const titleEl = root.querySelector("#liveTitleInput");
    titleEl.addEventListener("input", () => {
      state.draftTitle = titleEl.value;
    });
    titleEl.addEventListener("change", async () => {
      const val = titleEl.value.trim() || "Untitled meeting";
      state.draftTitle = val;
      if (state.activeMeeting) {
        const res = await callApi("update_meeting", state.activeMeeting.id, val, null, null, null);
        if (res.ok && res.meeting) state.activeMeeting = res.meeting;
        else if (!res.ok) toast(res.error || "Could not rename meeting", "err");
      }
    });

    root.querySelector("#liveFolderSelect").addEventListener("change", async (e) => {
      const folderId = e.target.value;
      state.draftFolderId = folderId;
      if (state.activeMeeting) {
        const res = await callApi("update_meeting", state.activeMeeting.id, null, folderId, null, null);
        if (res.ok && res.meeting) {
          state.activeMeeting = res.meeting;
          state.liveSummary = null;
          toast(folderId ? "Moved live meeting into folder for context" : "Meeting set to Unfiled", "ok", 1800);
        } else if (!res.ok) {
          toast(res.error || "Could not update meeting folder", "err");
        }
      }
      refreshLiveFolderPreview(folderId);
    });
    root.querySelector("#liveTemplateSelect").addEventListener("change", (e) => {
      state.draftTemplateId = e.target.value;
    });
    root.querySelector("#contextBudgetBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      showContextPopover(e.currentTarget);
    });
    root.querySelector("#liveMicSelect").addEventListener("change", async (e) => {
      const idx = e.target.value === "" ? null : Number(e.target.value);
      const res = await callApi("update_settings", { mic_device_index: idx });
      if (res.ok && res.settings) state.settings = res.settings;
      else toast(res.error || "Failed to update mic", "err");
    });
    root.querySelector("#liveLoopbackSelect").addEventListener("change", async (e) => {
      const idx = e.target.value === "" ? null : Number(e.target.value);
      const res = await callApi("update_settings", { loopback_device_index: idx });
      if (res.ok && res.settings) state.settings = res.settings;
      else toast(res.error || "Failed to update loopback", "err");
    });

    const gainBtn = root.querySelector("#btnMicGainCycle");
    if (gainBtn) {
      gainBtn.addEventListener("click", async () => {
        const steps = [1, 2, 3, 5, 8];
        const cur = Number(state.settings.mic_gain ?? 1);
        const next = steps.find((v) => v > cur + 0.01) ?? steps[0];
        const res = await callApi("update_settings", { mic_gain: next });
        if (res.ok && res.settings) {
          state.settings = res.settings;
          gainBtn.textContent = `${next}x`;
          toast(`Mic gain: ${next}x`, "ok", 1400);
        } else {
          toast(res.error || "Failed to update mic gain", "err");
        }
      });
    }
    const testMicBtn = root.querySelector("#btnTestMic");
    if (testMicBtn) {
      testMicBtn.addEventListener("click", async () => {
        const res = await callApi("toggle_audio_monitor", !state.audioMonitorActive);
        if (!res.ok) {
          toast(res.error || "Could not start mic test", "err");
          return;
        }
        state.audioMonitorActive = Boolean(res.active);
        testMicBtn.textContent = state.audioMonitorActive ? "Stop Test" : "Test Mic";
        testMicBtn.classList.toggle("btn-bookmark", state.audioMonitorActive);
        testMicBtn.classList.toggle("btn-secondary", !state.audioMonitorActive);
        if (!state.audioMonitorActive) {
          state.audioLevels = { mic: 0, loopback: 0 };
          updateMeterDom();
        }
      });
    }
    const startBtn = root.querySelector("#btnStartMeeting");
    if (startBtn) startBtn.addEventListener("click", openStartMeetingModal);
    const pauseBtn = root.querySelector("#btnPauseMeeting");
    if (pauseBtn) pauseBtn.addEventListener("click", handlePauseMeeting);
    const resumeBtn = root.querySelector("#btnResumeMeeting");
    if (resumeBtn) resumeBtn.addEventListener("click", handleResumeMeeting);
    const stopBtn = root.querySelector("#btnStopMeeting");
    if (stopBtn) stopBtn.addEventListener("click", handleStopMeeting);

    root.querySelector("#btnBookmark").addEventListener("click", async () => {
      const res = await callApi("add_bookmark", "");
      if (res.ok && res.segment) {
        upsertSegment(res.segment);
        toast("Bookmark added", "ok", 1800);
      } else {
        toast(res.error || "Failed to add bookmark", "err");
      }
    });
    root.querySelector("#btnLiveOverlay").addEventListener("click", () => toggleOverlay());
    root.querySelectorAll("[data-live-side-tab]").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => setLiveSideTab(btn.dataset.liveSideTab));
    });
    root.querySelector("#btnClearLiveChat").addEventListener("click", () => {
      state.liveChatEpoch += 1;
      state.liveChatMessages = [];
      state.liveChatPending = false;
      state.streamingLiveChatEl = null;
      updateLiveQaDom();
    });
    const liveChatInput = root.querySelector("#liveChatInput");
    root.querySelector("#btnLiveAsk").addEventListener("click", () => {
      sendLiveQuestion(liveChatInput.value);
    });
    liveChatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendLiveQuestion(liveChatInput.value);
      }
    });
    bindLiveQaChips(root.querySelector("#liveChatMessages"));
    const liveChatScroller = root.querySelector("#liveChatMessages");
    if (liveChatScroller && state.liveChatMessages.length) {
      liveChatScroller.scrollTop = liveChatScroller.scrollHeight;
    }

    root.querySelector("#btnRefreshSummary").addEventListener("click", async () => {
      const btn = root.querySelector("#btnRefreshSummary");
      btn.disabled = true;
      btn.textContent = "Refreshing…";
      const res = await callApi("trigger_live_summary");
      if (res.ok && res.live_summary) {
        state.liveSummary = res.live_summary;
        updateLiveSummaryDom();
      } else if (!res.ok) {
        toast(res.error || "Summary refresh failed", "err");
      }
      if (document.getElementById("btnRefreshSummary")) {
        const b = document.getElementById("btnRefreshSummary");
        b.disabled = state.sessionState !== "RECORDING" && state.sessionState !== "PAUSED";
        b.textContent = "Refresh Now";
      }
    });

    const sp = root.querySelector("#liveScratchpad");
    const postScratchpadNote = async () => {
      if (!state.activeMeeting || (state.sessionState !== "RECORDING" && state.sessionState !== "PAUSED")) {
        toast("Start a meeting to post timestamped notes", "err", 2200);
        return;
      }
      const start = sp.selectionStart ?? 0;
      const end = sp.selectionEnd ?? 0;
      const hasSel = end > start;
      const rawText = hasSel ? sp.value.slice(start, end) : sp.value;
      const noteText = rawText.trim();
      if (!noteText) {
        toast("Type a note first", "err", 1600);
        return;
      }
      const postBtn = document.getElementById("btnLivePostNote");
      if (postBtn) postBtn.disabled = true;
      const res = await callApi("add_note", noteText);
      if (postBtn) postBtn.disabled = state.sessionState !== "RECORDING" && state.sessionState !== "PAUSED";
      if (!res.ok) {
        toast(res.error || "Could not post note", "err");
        return;
      }
      if (res.segment) upsertSegment(res.segment);
      const remaining = hasSel ? (sp.value.slice(0, start) + sp.value.slice(end)).replace(/^\n+/, "") : "";
      sp.value = remaining;
      state.scratchpadDraft = remaining;
      scheduleScratchpadSave();
      const st = document.getElementById("scratchpadStatus");
      if (st) st.textContent = "Posted";
      toast("Note posted to timeline", "ok", 1600);
      sp.focus();
    };
    const postNoteBtn = root.querySelector("#btnLivePostNote");
    if (postNoteBtn) postNoteBtn.addEventListener("click", postScratchpadNote);
    sp.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        postScratchpadNote();
      }
    });
    sp.addEventListener("input", () => {
      state.scratchpadDraft = sp.value;
      scheduleScratchpadSave();
    });

    root.querySelector("#btnLiveAddImage").addEventListener("click", async () => {
      if (!state.activeMeeting || !state.activeMeeting.id) {
        pickDraftImagesViaFileInput();
        return;
      }
      const meetingId = state.activeMeeting.id;
      const res = await callApi("add_meeting_image_dialog", meetingId);
      if (!res.ok) {
        if (res.error && !/cancel/i.test(res.error)) toast(res.error, "err");
        return;
      }
      const added = Array.isArray(res.images) ? res.images : [];
      if (state.activeMeeting && state.activeMeeting.id === meetingId) {
        for (const item of added) {
          upsertMeetingImage(state.liveImages, item);
          if (item && item.segment) upsertSegment(item.segment);
        }
        if (state.view === "live") updateLiveImagesDom();
      }
      if (added.length) toast(`Added ${added.length} screenshot(s)`, "ok", 2000);
    });
    bindImageStripEvents(root.querySelector("#liveImagesStrip"), currentLiveImages(), {
      onChange: updateLiveImagesDom,
    });

    const scroller = root.querySelector("#transcriptScroll");
    scroller.addEventListener("scroll", () => {
      const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      const shouldFollow = dist < 48;
      if (shouldFollow !== state.transcriptAutoScroll) {
        state.transcriptAutoScroll = shouldFollow;
        const jb = document.getElementById("jumpLatestBtn");
        if (jb) jb.classList.toggle("hidden", shouldFollow);
      }
    });
    root.querySelector("#jumpLatestBtn").addEventListener("click", () => {
      state.transcriptAutoScroll = true;
      scroller.scrollTop = scroller.scrollHeight;
      const jb = document.getElementById("jumpLatestBtn");
      if (jb) jb.classList.add("hidden");
    });
    if (state.transcriptAutoScroll) scroller.scrollTop = scroller.scrollHeight;
  }

  function scheduleScratchpadSave() {
    if (!state.activeMeeting) return;
    const statusEl = document.getElementById("scratchpadStatus");
    if (statusEl) statusEl.textContent = "Saving…";
    if (state.scratchpadTimer) window.clearTimeout(state.scratchpadTimer);
    const meetingId = state.activeMeeting.id;
    state.scratchpadTimer = window.setTimeout(async () => {
      state.scratchpadTimer = null;
      const res = await callApi("update_scratchpad", meetingId, state.scratchpadDraft);
      const st = document.getElementById("scratchpadStatus");
      if (res.ok) {
        if (state.activeMeeting && state.activeMeeting.id === meetingId) {
          state.activeMeeting.scratchpad_md = state.scratchpadDraft;
        }
        if (st) st.textContent = "Saved";
      } else {
        if (st) st.textContent = "Save failed";
        toast(res.error || "Failed to save scratchpad", "err");
      }
    }, 500);
  }

  async function flushScratchpad() {
    if (state.scratchpadTimer) {
      window.clearTimeout(state.scratchpadTimer);
      state.scratchpadTimer = null;
    }
    if (state.activeMeeting) {
      await callApi("update_scratchpad", state.activeMeeting.id, state.scratchpadDraft);
    }
  }

  function defaultMeetingTitle() {
    const now = new Date();
    const day = now.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const time = now.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
    return `Meeting ${day} ${time}`;
  }

  function openStartMeetingModal() {
    const curTitle = (state.draftTitle || "").trim();
    const initTitle = curTitle || defaultMeetingTitle();
    const initFolder = state.draftFolderId || "";
    const initTpl = state.draftTemplateId || "general";
    const body = `
      <div class="field">
        <label class="field-label" for="smTitleInput">Meeting title</label>
        <input class="input" id="smTitleInput" type="text" value="${esc(initTitle)}" placeholder="e.g. Weekly sync">
      </div>
      <div class="field" style="margin-top:12px;">
        <div class="row" style="justify-content:space-between;align-items:center;">
          <label class="field-label" for="smFolderSelect" style="margin:0;">Add to Meeting Folder (shared context)</label>
          <button class="btn btn-ghost btn-xs" id="smNewFolderToggle" type="button">+ New folder</button>
        </div>
        <select class="select" id="smFolderSelect" style="width:100%;margin-top:6px;">
          ${folderOptionsHtml(initFolder, "Unfiled (no prior context)")}
        </select>
        <div id="smNewFolderRow" class="hidden" style="margin-top:8px;">
          <input class="input" id="smNewFolderInput" type="text" placeholder="New folder name (e.g. Project Alpha)" style="width:100%;">
        </div>
        <div class="dim tnum" id="smContextPreview" style="font-size:12px;margin-top:6px;">No folder context selected.</div>
      </div>
      <div class="field" style="margin-top:12px;">
        <label class="field-label" for="smTemplateSelect">Template</label>
        <select class="select" id="smTemplateSelect" style="width:100%;">
          ${templateOptionsHtml(initTpl)}
        </select>
      </div>
    `;
    const footer = `
      <button class="btn btn-secondary" id="smCancelBtn" type="button">Cancel</button>
      <button class="btn btn-primary" id="smConfirmBtn" type="button">Start Recording</button>
    `;
    openModal("Start Live Meeting", body, footer, (bd) => {
      const titleEl = bd.querySelector("#smTitleInput");
      const folderSel = bd.querySelector("#smFolderSelect");
      const toggleNewBtn = bd.querySelector("#smNewFolderToggle");
      const newRow = bd.querySelector("#smNewFolderRow");
      const newInput = bd.querySelector("#smNewFolderInput");
      const tplSel = bd.querySelector("#smTemplateSelect");
      const previewEl = bd.querySelector("#smContextPreview");
      const confirmBtn = bd.querySelector("#smConfirmBtn");
      let creatingNew = false;

      const updatePreview = async () => {
        if (creatingNew) {
          const n = newInput.value.trim();
          previewEl.textContent = n ? `Creates folder "${n}" and saves this meeting inside it.` : "Enter a name for the new folder.";
          return;
        }
        const fid = folderSel.value;
        if (!fid) {
          previewEl.textContent = "Unfiled — no prior meetings or .md docs attached.";
          return;
        }
        previewEl.textContent = "Loading folder context…";
        const res = await callApi("get_folder_detail", fid);
        if (!res.ok) {
          previewEl.textContent = "Could not load folder preview.";
          return;
        }
        const docCount = Array.isArray(res.docs) ? res.docs.filter((d) => d.pinned).length : 0;
        const priorCount = Array.isArray(res.meetings) ? res.meetings.length : 0;
        const hasGlossary = Boolean(res.folder && (res.folder.glossary_text || "").trim());
        const est = res.context_preview ? Number(res.context_preview.estimated_tokens) || 0 : 0;
        const budget = res.context_preview ? Number(res.context_preview.budget_tokens) || (Number(state.settings.num_ctx) || 16384) : (Number(state.settings.num_ctx) || 16384);
        previewEl.textContent = `Pinned docs: ${docCount} · Prior meetings: ${priorCount} · Glossary: ${hasGlossary ? "Yes" : "No"} · ~${fmtTokens(est)} / ${fmtTokens(budget)} ctx`;
      };

      toggleNewBtn.addEventListener("click", () => {
        creatingNew = !creatingNew;
        newRow.classList.toggle("hidden", !creatingNew);
        folderSel.disabled = creatingNew;
        toggleNewBtn.textContent = creatingNew ? "Use existing" : "+ New folder";
        if (creatingNew) newInput.focus();
        updatePreview();
      });
      folderSel.addEventListener("change", updatePreview);
      newInput.addEventListener("input", updatePreview);

      const submit = async () => {
        confirmBtn.disabled = true;
        confirmBtn.textContent = "Starting…";
        let chosenFolderId = folderSel.value || null;
        if (creatingNew) {
          const fname = newInput.value.trim();
          if (!fname) {
            toast("Enter a folder name or switch back to existing", "err");
            confirmBtn.disabled = false;
            confirmBtn.textContent = "Start Recording";
            newInput.focus();
            return;
          }
          const created = await callApi("create_folder", fname, "");
          if (!created.ok || !created.folder) {
            toast(created.error || "Could not create folder", "err");
            confirmBtn.disabled = false;
            confirmBtn.textContent = "Start Recording";
            return;
          }
          chosenFolderId = created.folder.id;
          const listRes = await callApi("list_folders");
          if (listRes.ok && Array.isArray(listRes.folders)) state.folders = listRes.folders;
        }
        state.draftTitle = titleEl.value.trim() || initTitle;
        state.draftFolderId = chosenFolderId || "";
        state.draftTemplateId = tplSel.value || "general";
        closeModal();
        await handleStartMeeting();
        refreshLiveFolderPreview(state.draftFolderId);
      };

      bd.querySelector("#smCancelBtn").addEventListener("click", closeModal);
      confirmBtn.addEventListener("click", submit);
      const onKey = (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          submit();
        } else if (e.key === "Escape") {
          closeModal();
        }
      };
      titleEl.addEventListener("keydown", onKey);
      newInput.addEventListener("keydown", onKey);
      updatePreview();
      confirmBtn.focus();
    });
  }

  async function handleStartMeeting() {
    const title = (state.draftTitle || "").trim() || "Untitled meeting";
    const folderId = state.draftFolderId || null;
    const templateId = state.draftTemplateId || "general";
    state.segments = [];
    state.liveSummary = null;
    state.liveImages = [];
    state.liveChatMessages = [];
    state.liveChatPending = false;
    state.liveChatEpoch += 1;
    state.streamingLiveChatEl = null;
    state.elapsedS = 0;
    state.audioMonitorActive = false;
    state.transcriptAutoScroll = true;
    const res = await callApi("start_meeting", title, folderId, templateId);
    if (!res.ok) {
      toast(res.error || "Could not start meeting", "err");
      return;
    }
    const drafts = state.draftImages.splice(0);
    state.activeMeeting = res.meeting || null;
    state.sessionState = normState(res.session_state || "RECORDING");
    if (state.activeMeeting && state.scratchpadDraft.trim()) {
      await callApi("update_scratchpad", state.activeMeeting.id, state.scratchpadDraft);
    }
    renderLiveView();
    syncSidebarStatus();
    if (state.activeMeeting && drafts.length) {
      const meetingId = state.activeMeeting.id;
      let uploaded = 0;
      for (const d of drafts) {
        const up = await callApi("add_meeting_image", meetingId, d.data_url, d.caption || "", d.filename || "screenshot.png");
        if (up.ok && up.image) {
          uploaded += 1;
          if (state.activeMeeting && state.activeMeeting.id === meetingId) {
            upsertMeetingImage(state.liveImages, { ...up.image, thumb_url: up.thumb_url || d.data_url });
            if (up.segment) upsertSegment(up.segment);
            if (state.view === "live") updateLiveImagesDom();
          }
        } else {
          toast(up.error || `Failed to upload ${d.filename || "screenshot"}`, "err");
        }
      }
      if (uploaded) toast(`Attached ${uploaded} screenshot(s)`, "ok", 2000);
    }
  }

  async function handlePauseMeeting() {
    const res = await callApi("pause_meeting");
    if (!res.ok) return toast(res.error || "Could not pause", "err");
    state.sessionState = normState(res.session_state || "PAUSED");
    renderLiveView();
    syncSidebarStatus();
  }

  async function handleResumeMeeting() {
    const res = await callApi("resume_meeting");
    if (!res.ok) return toast(res.error || "Could not resume", "err");
    state.sessionState = normState(res.session_state || "RECORDING");
    renderLiveView();
    syncSidebarStatus();
  }

  async function handleStopMeeting() {
    await flushScratchpad();
    const res = await callApi("stop_meeting");
    if (!res.ok) return toast(res.error || "Could not stop meeting", "err");
    state.sessionState = normState(res.session_state || "FINALIZING");
    if (res.meeting) state.activeMeeting = res.meeting;
    renderLiveView();
    syncSidebarStatus();
    toast("Finalizing minutes…", "info", 2800);
  }

  function upsertSegment(seg) {
    if (!seg) return;
    const idx = seg.id ? state.segments.findIndex((s) => s.id === seg.id) : -1;
    if (idx >= 0) state.segments[idx] = seg;
    else state.segments.push(seg);
    if (state.view !== "live") return;
    const scroller = document.getElementById("transcriptScroll");
    const countEl = document.getElementById("segmentCountLabel");
    if (countEl) countEl.textContent = `${state.segments.length} segments`;
    if (!scroller) return;
    const empty = scroller.querySelector(".empty-state");
    if (empty) empty.remove();
    const existing = seg.id ? scroller.querySelector(`[data-seg-id="${CSS.escape(String(seg.id))}"]`) : null;
    if (existing) {
      existing.outerHTML = segmentHtml(seg);
    } else {
      scroller.insertAdjacentHTML("beforeend", segmentHtml(seg));
    }
    if (state.transcriptAutoScroll) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function updateMeterDom() {
    const micPct = Math.round(Math.max(0, Math.min(1, Number(state.audioLevels.mic) || 0)) * 100);
    const lbPct = Math.round(Math.max(0, Math.min(1, Number(state.audioLevels.loopback) || 0)) * 100);
    const micEl = document.getElementById("micMeterFill");
    const lbEl = document.getElementById("loopbackMeterFill");
    const micLabel = document.getElementById("micMeterPct");
    const lbLabel = document.getElementById("loopbackMeterPct");
    if (micEl) {
      micEl.style.width = `${micPct}%`;
      micEl.classList.toggle("warn", micPct >= 80 && micPct < 92);
      micEl.classList.toggle("clip", micPct >= 92);
    }
    if (lbEl) {
      lbEl.style.width = `${lbPct}%`;
      lbEl.classList.toggle("warn", lbPct >= 80 && lbPct < 92);
      lbEl.classList.toggle("clip", lbPct >= 92);
    }
    if (micLabel) micLabel.textContent = `${micPct}%`;
    if (lbLabel) lbLabel.textContent = `${lbPct}%`;
  }

  function updateLiveSummaryDom() {
    const body = document.getElementById("liveSummaryBody");
    const meta = document.getElementById("liveSummaryMeta");
    const badge = document.getElementById("contextBudgetBtn");
    if (body) body.innerHTML = renderLiveSummaryBody(state.liveSummary);
    if (meta) {
      meta.textContent = state.liveSummary && state.liveSummary.updated_at
        ? `Updated ${fmtDate(state.liveSummary.updated_at)}`
        : "";
    }
    if (badge) badge.textContent = contextBadgeLabel();
  }

  const LIVE_QA_PROMPTS = ["Catch me up", "Decisions so far?", "Action items so far?"];

  function renderLiveChatMessagesHtml() {
    if (!state.liveChatMessages.length) {
      return `
        <div class="live-qa-empty">
          <div class="dim" style="font-size:12px;">Ask about the live transcript, scratchpad, screenshots, or folder docs.</div>
          <div class="live-qa-chips">
            ${LIVE_QA_PROMPTS.map((p) => `<button class="qa-chip" type="button" data-live-prompt="${esc(p)}">${esc(p)}</button>`).join("")}
          </div>
        </div>
      `;
    }
    return state.liveChatMessages.map(renderChatMessageHtml).join("");
  }

  function bindLiveQaChips(container) {
    if (!container) return;
    container.querySelectorAll("[data-live-prompt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sendLiveQuestion(btn.dataset.livePrompt || "");
      });
    });
  }

  function setLiveSideTab(tab) {
    const next = tab === "qa" ? "qa" : "summary";
    state.liveSideTab = next;
    const isQa = next === "qa";
    document.querySelectorAll("[data-live-side-tab]").forEach((btn) => {
      const active = btn.dataset.liveSideTab === next;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    const sumPane = document.getElementById("liveSummaryPane");
    const qaPane = document.getElementById("liveQaPane");
    const sumAct = document.getElementById("liveSummaryActions");
    const qaAct = document.getElementById("liveQaActions");
    if (sumPane) sumPane.classList.toggle("hidden", isQa);
    if (qaPane) qaPane.classList.toggle("hidden", !isQa);
    if (sumAct) sumAct.classList.toggle("hidden", isQa);
    if (qaAct) qaAct.classList.toggle("hidden", !isQa);
    if (isQa) {
      const scroller = document.getElementById("liveChatMessages");
      if (scroller && state.liveChatMessages.length) scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function updateLiveQaDom() {
    const scroller = document.getElementById("liveChatMessages");
    const clearBtn = document.getElementById("btnClearLiveChat");
    const askBtn = document.getElementById("btnLiveAsk");
    if (scroller) {
      scroller.innerHTML = renderLiveChatMessagesHtml();
      bindLiveQaChips(scroller);
      if (state.liveChatMessages.length) scroller.scrollTop = scroller.scrollHeight;
    }
    if (clearBtn) clearBtn.disabled = !state.liveChatMessages.length || state.liveChatPending;
    if (askBtn) {
      askBtn.disabled = state.liveChatPending;
      askBtn.textContent = state.liveChatPending ? "…" : "Ask";
    }
  }

  async function sendLiveQuestion(rawQuestion) {
    const q = String(rawQuestion || "").trim();
    if (!q || state.liveChatPending) return;
    const history = state.liveChatMessages
      .filter((m) => (m.role === "user" || m.role === "assistant") && String(m.content || "").trim())
      .slice(-8)
      .map((m) => ({ role: m.role, content: String(m.content || "") }));
    const input = document.getElementById("liveChatInput");
    if (input) input.value = "";
    const epoch = state.liveChatEpoch;
    state.liveChatMessages.push({
      id: `live-user-${Date.now()}`,
      role: "user",
      content: q,
      sources: [],
    });
    state.liveChatPending = true;
    state.streamingLiveChatEl = null;
    updateLiveQaDom();

    const folderId = state.activeMeeting ? (state.activeMeeting.folder_id || null) : (state.draftFolderId || null);
    const res = await callApi("ask_live", q, history, folderId);
    if (epoch !== state.liveChatEpoch) return;

    const streamedText = state.streamingLiveChatEl ? state.streamingLiveChatEl.text : "";
    state.liveChatPending = false;
    state.streamingLiveChatEl = null;
    if (!res.ok) {
      toast(res.error || "Ask AI failed", "err");
    } else {
      state.liveChatMessages.push({
        id: res.message_id || `live-asst-${Date.now()}`,
        role: "assistant",
        content: typeof res.answer === "string" ? res.answer : streamedText,
        sources: Array.isArray(res.sources) ? res.sources : [],
      });
    }
    updateLiveQaDom();
  }

  // ==================== FOLDERS VIEW ====================

  async function refreshFolders(selectId) {
    const res = await callApi("list_folders");
    if (res.ok && Array.isArray(res.folders)) {
      state.folders = res.folders;
    }
    if (selectId !== undefined) state.selectedFolderId = selectId;
    if (!state.selectedFolderId && state.folders.length) {
      state.selectedFolderId = state.folders[0].id;
    }
    if (state.selectedFolderId && !state.folders.some((f) => f.id === state.selectedFolderId)) {
      state.selectedFolderId = state.folders.length ? state.folders[0].id : null;
    }
    if (state.selectedFolderId) {
      await loadFolderDetail(state.selectedFolderId);
    } else {
      state.folderDetail = null;
    }
  }

  async function loadFolderDetail(folderId) {
    const res = await callApi("get_folder_detail", folderId);
    if (res.ok) {
      state.folderDetail = res;
      if (state.draftFolderId === folderId) state.folderPreview = res.context_preview || null;
    } else {
      toast(res.error || "Failed to load folder", "err");
    }
  }

  function renderChatMessageHtml(msg) {
    const isUser = msg.role === "user";
    const sources = Array.isArray(msg.sources) ? msg.sources : [];
    return `
      <div class="chat-msg ${isUser ? "user" : "assistant"}" data-msg-id="${esc(msg.id || "")}">
        <div class="${isUser ? "" : "md-body"}">${isUser ? esc(msg.content || "") : renderMarkdown(msg.content || "")}</div>
        ${sources.length ? `<div class="chip-list">${sources.map((s) => `<span class="chip">${esc(fmtSource(s))}</span>`).join("")}</div>` : ""}
      </div>
    `;
  }

  function renderFoldersView() {
    const root = document.getElementById("view-folders");
    if (!root) return;
    const detail = state.folderDetail;
    const folder = detail && detail.folder ? detail.folder : null;
    const docs = detail && Array.isArray(detail.docs) ? detail.docs : [];
    const meetings = detail && Array.isArray(detail.meetings) ? detail.meetings : [];
    const chat = detail && Array.isArray(detail.chat_messages) ? detail.chat_messages : [];
    const preview = detail && detail.context_preview ? detail.context_preview : null;
    const previewPct = preview && preview.budget_tokens
      ? Math.min(100, Math.round(((preview.estimated_tokens || 0) / preview.budget_tokens) * 100))
      : 0;
    const delKey = folder ? `del-folder-${folder.id}` : "";
    const clearKey = folder ? `clear-chat-${folder.id}` : "";

    root.innerHTML = `
      <div class="split-view">
        <div class="list-col">
          <div class="list-col-header">
            <div class="row">
              <strong style="font-size:13.5px">Folders</strong>
              <span class="spacer"></span>
              <button class="btn btn-secondary btn-sm" id="btnRefreshFolders" type="button" title="Refresh folders, meetings, and disk docs">Refresh</button>
              <button class="btn btn-primary btn-sm" id="btnNewFolder" type="button">+ New</button>
            </div>
          </div>
          <div class="list-scroll">
            ${state.folders.length
              ? state.folders.map((f) => `
                <button class="list-item${f.id === state.selectedFolderId ? " active" : ""}" data-folder-id="${esc(f.id)}" type="button">
                  <div class="list-item-title truncate">${esc(f.name)}</div>
                  <div class="list-item-meta tnum">
                    <span>${Number(f.meeting_count || 0)} meetings</span>
                    <span>${Number(f.doc_count || 0)} docs</span>
                  </div>
                </button>
              `).join("")
              : `<div class="empty-state">No folders yet.<br>Create a folder to share context docs, glossary terms, and Q&amp;A across meetings.</div>`}
          </div>
        </div>

        <div class="detail-col">
          ${!folder ? `
            <div class="empty-state" style="margin-top:60px">Select or create a Meeting Folder to manage glossary, .md context docs, and folder Q&amp;A.</div>
          ` : `
            <div class="card">
              <div class="row" style="align-items:flex-end;">
                <div class="field" style="flex:1;min-width:180px;">
                  <label class="field-label" for="folderNameInput">Folder Name</label>
                  <input class="input" id="folderNameInput" type="text" value="${esc(folder.name)}">
                </div>
                <button class="btn btn-primary" id="btnSaveFolder" type="button">Save</button>
                <button class="btn btn-danger" id="btnDeleteFolder" type="button">${isArmed(delKey) ? "Confirm Delete" : "Delete"}</button>
                ${isArmed(delKey) ? `<button class="btn btn-ghost btn-sm" id="btnCancelDeleteFolder" type="button">Cancel</button>` : ""}
              </div>
              <div class="field">
                <label class="field-label" for="folderDescInput">Description</label>
                <input class="input" id="folderDescInput" type="text" value="${esc(folder.description || "")}" placeholder="Short summary of this client, project, or recurring series">
              </div>
            </div>

            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Custom Glossary <span class="dim mono" style="font-size:11px;font-weight:400">glossary.txt</span></h3>
                <button class="btn btn-secondary btn-sm" id="btnSaveGlossary" type="button">Save Glossary</button>
              </div>
              <p class="card-note">One term or short note per line (names, acronyms, jargon). Feeds both Whisper initial_prompt and the LLM system prompt.</p>
              <textarea class="textarea mono" id="folderGlossaryInput" style="font-size:12.5px;min-height:92px;" placeholder="Acme Corp&#10;Q3 ARR&#10;K8s">${esc(folder.glossary_text || "")}</textarea>
            </div>

            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Context Docs (.md)</h3>
                <div class="row">
                  <button class="btn btn-secondary btn-sm" id="btnNewDoc" type="button">New .md Doc</button>
                  <button class="btn btn-primary btn-sm" id="btnImportDoc" type="button">Import .md</button>
                </div>
              </div>
              <div class="dropzone" id="docDropzone">Drop <strong>.md</strong> or <strong>.txt</strong> files here (use <strong>Import</strong> for Word <strong>.docx</strong> files)</div>
              <div id="folderDocsList" style="display:flex;flex-direction:column;gap:6px;">
                ${docs.length
                  ? docs.map((d) => {
                      const dKey = `del-doc-${d.id}`;
                      return `
                        <div class="doc-row" data-doc-id="${esc(d.id)}">
                          <label class="switch" title="Pin to meeting context">
                            <input type="checkbox" class="doc-pin-toggle" data-doc-id="${esc(d.id)}"${d.pinned ? " checked" : ""}>
                            <span class="switch-track"></span>
                          </label>
                          <div class="doc-info">
                            <div class="doc-title truncate">${esc(d.title || d.filename)}</div>
                            <div class="doc-meta mono">${esc(d.filename)} · ~${fmtTokens(d.token_estimate)} tok</div>
                          </div>
                          <button class="btn btn-secondary btn-xs doc-edit-btn" data-doc-id="${esc(d.id)}" type="button">Preview / Edit</button>
                          <button class="btn btn-danger btn-xs doc-del-btn" data-doc-id="${esc(d.id)}" type="button">${isArmed(dKey) ? "Confirm" : "Delete"}</button>
                        </div>
                      `;
                    }).join("")
                  : `<div class="dim" style="font-size:12.5px;padding:4px 0;">No context docs yet.</div>`}
              </div>
              ${preview ? `
                <div class="context-bar">
                  <div class="row">
                    <span class="field-label">Context Budget Preview</span>
                    <span class="spacer"></span>
                    <span class="mono tnum" style="font-size:12px">~${fmtTokens(preview.estimated_tokens)} / ${fmtTokens(preview.budget_tokens)} tokens</span>
                  </div>
                  <div class="progress-track"><div class="progress-fill${preview.truncated ? " warn" : ""}" style="width:${previewPct}%"></div></div>
                  <div class="chip-list">
                    ${(preview.sources || []).length
                      ? preview.sources.map((s) => `<span class="chip">${esc(fmtSource(s))}</span>`).join("")
                      : `<span class="dim" style="font-size:11.5px">No pinned docs or prior meetings included yet.</span>`}
                  </div>
                </div>
              ` : ""}
            </div>

            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Meetings in Folder</h3>
                <span class="dim tnum" style="font-size:12px">${meetings.length} total</span>
              </div>
              ${meetings.length
                ? `<div style="display:flex;flex-direction:column;gap:5px;">
                    ${meetings.map((m) => `
                      <button class="list-item" data-open-meeting="${esc(m.id)}" type="button" style="border-color:var(--border);background:var(--bg);">
                        <div class="list-item-title truncate">${esc(m.title || "Untitled meeting")}</div>
                        <div class="list-item-meta tnum">
                          <span>${esc(fmtDate(m.started_at))}</span>
                          <span>${esc(m.status || "")}</span>
                        </div>
                      </button>
                    `).join("")}
                  </div>`
                : `<div class="dim" style="font-size:12.5px;">No meetings filed in this folder yet.</div>`}
            </div>

            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Folder Q&amp;A</h3>
                <button class="btn btn-ghost btn-xs" id="btnClearChat" type="button" ${!chat.length ? "disabled" : ""}>${isArmed(clearKey) ? "Confirm Clear" : "Clear Chat"}</button>
              </div>
              <div class="chat-messages" id="folderChatMessages">
                ${chat.length
                  ? chat.map(renderChatMessageHtml).join("")
                  : `<div class="dim" style="font-size:12.5px;margin:auto;text-align:center;">Ask anything across this folder's pinned docs, glossary, and past meetings.</div>`}
              </div>
              <div class="chat-input-row">
                <textarea class="textarea" id="folderChatInput" rows="1" placeholder="Ask a question about this folder… (Enter to send, Shift+Enter for newline)"></textarea>
                <button class="btn btn-primary" id="btnSendChat" type="button" ${state.folderChatPending ? "disabled" : ""}>${state.folderChatPending ? "Thinking…" : "Send"}</button>
              </div>
            </div>
          `}
        </div>
      </div>
    `;

    root.querySelector("#btnNewFolder").addEventListener("click", openNewFolderModal);
    root.querySelector("#btnRefreshFolders").addEventListener("click", async () => {
      const btn = root.querySelector("#btnRefreshFolders");
      btn.disabled = true;
      btn.textContent = "…";
      await refreshFolders(state.selectedFolderId);
      renderFoldersView();
      toast("Folders refreshed", "ok", 1400);
    });
    root.querySelectorAll("[data-folder-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedFolderId = btn.dataset.folderId;
        await loadFolderDetail(state.selectedFolderId);
        renderFoldersView();
      });
    });

    if (!folder) return;

    const saveFolderAll = async (successMsg) => {
      const name = root.querySelector("#folderNameInput").value.trim() || folder.name;
      const desc = root.querySelector("#folderDescInput").value.trim();
      const glossary = root.querySelector("#folderGlossaryInput").value;
      const res = await callApi("update_folder", folder.id, name, desc, glossary);
      if (!res.ok) return toast(res.error || "Failed to save folder", "err");
      await refreshFolders(folder.id);
      renderFoldersView();
      toast(successMsg, "ok", 2000);
    };
    root.querySelector("#btnSaveFolder").addEventListener("click", () => saveFolderAll("Folder saved"));
    root.querySelector("#btnSaveGlossary").addEventListener("click", () => saveFolderAll("Glossary saved"));

    root.querySelector("#btnDeleteFolder").addEventListener("click", async () => {
      if (setConfirm(delKey, renderFoldersView)) {
        renderFoldersView();
        return;
      }
      const res = await callApi("delete_folder", folder.id);
      if (!res.ok) return toast(res.error || "Delete failed", "err");
      if (state.draftFolderId === folder.id) state.draftFolderId = "";
      state.selectedFolderId = null;
      await refreshFolders();
      renderFoldersView();
      toast("Folder deleted", "ok", 2000);
    });
    const cancelDel = root.querySelector("#btnCancelDeleteFolder");
    if (cancelDel) {
      cancelDel.addEventListener("click", () => {
        clearConfirm(delKey);
        renderFoldersView();
      });
    }

    root.querySelector("#btnImportDoc").addEventListener("click", async () => {
      const res = await callApi("import_context_doc_dialog", folder.id);
      if (!res.ok) {
        if (res.error && !/cancel/i.test(res.error)) toast(res.error, "err");
        return;
      }
      await loadFolderDetail(folder.id);
      renderFoldersView();
      toast(`Imported ${(res.docs || []).length || 1} doc(s)`, "ok", 2200);
    });

    root.querySelector("#btnNewDoc").addEventListener("click", () => openNewDocModal(folder.id));

    const dropzone = root.querySelector("#docDropzone");
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
    dropzone.addEventListener("drop", async (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      const files = Array.from(e.dataTransfer ? e.dataTransfer.files : []);
      if (!files.length) return;
      let added = 0;
      for (const file of files) {
        try {
          if (/\.docx?$/i.test(file.name)) {
            toast(`${file.name} is a Word file. Click Import to extract clean text.`, "err", 4200);
            continue;
          }
          const text = await file.text();
          if (text.startsWith("PK\u0003\u0004") || text.slice(0, 4096).includes("\u0000")) {
            toast(`${file.name} looks like binary data. Click Import for .docx files.`, "err", 4200);
            continue;
          }
          const name = /\.(md|txt)$/i.test(file.name) ? file.name : `${file.name}.md`;
          const res = await callApi("import_context_doc_content", folder.id, name, text);
          if (res.ok) added += 1;
          else toast(res.error || `Failed to import ${file.name}`, "err");
        } catch (err) {
          toast(`Could not read ${file.name}`, "err");
        }
      }
      if (added) {
        await refreshFolders(folder.id);
        renderFoldersView();
        toast(`Imported ${added} doc(s)`, "ok", 2200);
      }
    });

    root.querySelectorAll(".doc-pin-toggle").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const res = await callApi("update_context_doc", chk.dataset.docId, chk.checked, null, null);
        if (!res.ok) {
          chk.checked = !chk.checked;
          return toast(res.error || "Failed to update pin", "err");
        }
        await loadFolderDetail(folder.id);
        renderFoldersView();
      });
    });

    root.querySelectorAll(".doc-edit-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const doc = docs.find((d) => d.id === btn.dataset.docId);
        if (doc) openDocEditorModal(folder.id, doc);
      });
    });

    root.querySelectorAll(".doc-del-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const docId = btn.dataset.docId;
        const dKey = `del-doc-${docId}`;
        if (setConfirm(dKey, renderFoldersView)) {
          renderFoldersView();
          return;
        }
        const res = await callApi("delete_context_doc", docId);
        if (!res.ok) return toast(res.error || "Delete failed", "err");
        await refreshFolders(folder.id);
        renderFoldersView();
        toast("Doc deleted", "ok", 1800);
      });
    });

    root.querySelectorAll("[data-open-meeting]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedMeetingId = btn.dataset.openMeeting;
        state.historyTab = "minutes";
        switchView("history");
        await loadMeetingDetail(state.selectedMeetingId);
        renderHistoryView();
      });
    });

    const chatScroller = root.querySelector("#folderChatMessages");
    if (chatScroller) chatScroller.scrollTop = chatScroller.scrollHeight;

    const chatInput = root.querySelector("#folderChatInput");
    const sendChat = async () => {
      const q = chatInput.value.trim();
      if (!q || state.folderChatPending) return;
      chatInput.value = "";
      state.folderChatPending = true;
      state.streamingChatEl = null;
      if (!state.folderDetail.chat_messages) state.folderDetail.chat_messages = [];
      state.folderDetail.chat_messages.push({
        id: `local-user-${Date.now()}`,
        role: "user",
        content: q,
        sources: [],
      });
      renderFoldersView();
      const res = await callApi("ask_folder", folder.id, q);
      state.folderChatPending = false;
      state.streamingChatEl = null;
      if (!res.ok) {
        toast(res.error || "Q&A failed", "err");
      } else {
        await loadFolderDetail(folder.id);
      }
      if (state.view === "folders" && state.selectedFolderId === folder.id) {
        renderFoldersView();
      }
    };
    root.querySelector("#btnSendChat").addEventListener("click", sendChat);
    chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendChat();
      }
    });

    root.querySelector("#btnClearChat").addEventListener("click", async () => {
      if (setConfirm(clearKey, renderFoldersView)) {
        renderFoldersView();
        return;
      }
      const res = await callApi("clear_folder_chat", folder.id);
      if (!res.ok) return toast(res.error || "Failed to clear chat", "err");
      await loadFolderDetail(folder.id);
      renderFoldersView();
      toast("Chat cleared", "ok", 1800);
    });
  }

  function openNewFolderModal() {
    openModal(
      "New Meeting Folder",
      `
        <div class="field">
          <label class="field-label" for="newFolderName">Name</label>
          <input class="input" id="newFolderName" type="text" placeholder="e.g. Acme Corp Weekly">
        </div>
        <div class="field">
          <label class="field-label" for="newFolderDesc">Description</label>
          <input class="input" id="newFolderDesc" type="text" placeholder="Optional description">
        </div>
      `,
      `
        <button class="btn btn-ghost" id="nfCancel" type="button">Cancel</button>
        <button class="btn btn-primary" id="nfCreate" type="button">Create Folder</button>
      `,
      (bd) => {
        const nameEl = bd.querySelector("#newFolderName");
        nameEl.focus();
        bd.querySelector("#nfCancel").addEventListener("click", closeModal);
        const submit = async () => {
          const name = nameEl.value.trim();
          if (!name) return nameEl.focus();
          const desc = bd.querySelector("#newFolderDesc").value.trim();
          const res = await callApi("create_folder", name, desc);
          if (!res.ok) return toast(res.error || "Failed to create folder", "err");
          closeModal();
          await refreshFolders(res.folder ? res.folder.id : undefined);
          renderFoldersView();
          toast("Folder created", "ok", 2000);
        };
        bd.querySelector("#nfCreate").addEventListener("click", submit);
        nameEl.addEventListener("keydown", (e) => {
          if (e.key === "Enter") submit();
        });
      }
    );
  }

  function openNewDocModal(folderId) {
    openModal(
      "New Context Doc (.md)",
      `
        <div class="field">
          <label class="field-label" for="newDocFilename">Filename</label>
          <input class="input mono" id="newDocFilename" type="text" placeholder="project-brief.md">
        </div>
        <div class="field">
          <label class="field-label" for="newDocContent">Markdown Content</label>
          <textarea class="textarea mono" id="newDocContent" style="min-height:220px;font-size:12.5px;" placeholder="# Brief&#10;- Key goal..."></textarea>
        </div>
      `,
      `
        <button class="btn btn-ghost" id="ndCancel" type="button">Cancel</button>
        <button class="btn btn-primary" id="ndSave" type="button">Create Doc</button>
      `,
      (bd) => {
        const fnEl = bd.querySelector("#newDocFilename");
        fnEl.focus();
        bd.querySelector("#ndCancel").addEventListener("click", closeModal);
        bd.querySelector("#ndSave").addEventListener("click", async () => {
          let filename = fnEl.value.trim();
          if (!filename) return fnEl.focus();
          if (!filename.toLowerCase().endsWith(".md")) filename += ".md";
          const content = bd.querySelector("#newDocContent").value;
          const res = await callApi("import_context_doc_content", folderId, filename, content);
          if (!res.ok) return toast(res.error || "Failed to create doc", "err");
          closeModal();
          await refreshFolders(folderId);
          renderFoldersView();
          toast("Doc added", "ok", 1800);
        });
      }
    );
  }

  function openDocEditorModal(folderId, doc) {
    let mode = "preview";
    let draftTitle = doc.title || doc.filename;
    let draftContent = doc.content ?? null;
    let draftPinned = Boolean(doc.pinned);
    const hasContent = draftContent !== null;

    const renderBody = (bd) => {
      const body = bd.querySelector(".modal-body");
      body.innerHTML = `
        <div class="row">
          <input class="input" id="docEditTitle" type="text" value="${esc(draftTitle)}" style="flex:1;">
          <label class="switch">
            <input type="checkbox" id="docEditPinned"${draftPinned ? " checked" : ""}>
            <span class="switch-track"></span>
            <span style="font-size:12px">Pinned</span>
          </label>
        </div>
        <div class="row">
          <span class="mono dim" style="font-size:11.5px">${esc(doc.filename)} · ~${fmtTokens(doc.token_estimate)} tok</span>
          <span class="spacer"></span>
          <button class="btn btn-xs ${mode === "preview" ? "btn-primary" : "btn-secondary"}" id="docModePreview" type="button">Preview</button>
          <button class="btn btn-xs ${mode === "edit" ? "btn-primary" : "btn-secondary"}" id="docModeEdit" type="button">Edit</button>
        </div>
        ${!hasContent && mode === "preview"
          ? `<div class="dim" style="font-size:12.5px">Content not loaded from backend response. Switch to Edit to replace content or open the folder on disk.</div>`
          : mode === "preview"
            ? `<div class="card md-body" style="background:var(--bg);max-height:360px;overflow-y:auto;">${renderMarkdown(draftContent || "")}</div>`
            : `<textarea class="textarea mono" id="docEditContent" style="min-height:300px;font-size:12.5px;">${esc(draftContent || "")}</textarea>`}
      `;
      body.querySelector("#docEditTitle").addEventListener("input", (e) => { draftTitle = e.target.value; });
      body.querySelector("#docEditPinned").addEventListener("change", (e) => { draftPinned = e.target.checked; });
      body.querySelector("#docModePreview").addEventListener("click", () => { mode = "preview"; renderBody(bd); });
      body.querySelector("#docModeEdit").addEventListener("click", () => {
        if (draftContent === null) draftContent = "";
        mode = "edit";
        renderBody(bd);
      });
      const ta = body.querySelector("#docEditContent");
      if (ta) ta.addEventListener("input", (e) => { draftContent = e.target.value; });
    };

    openModal(
      doc.title || doc.filename,
      "",
      `
        <button class="btn btn-ghost" id="deCancel" type="button">Close</button>
        <button class="btn btn-primary" id="deSave" type="button">Save Changes</button>
      `,
      (bd) => {
        renderBody(bd);
        bd.querySelector("#deCancel").addEventListener("click", closeModal);
        bd.querySelector("#deSave").addEventListener("click", async () => {
          const res = await callApi("update_context_doc", doc.id, draftPinned, draftContent, draftTitle.trim() || doc.filename);
          if (!res.ok) return toast(res.error || "Failed to save doc", "err");
          closeModal();
          await loadFolderDetail(folderId);
          renderFoldersView();
          toast("Doc updated", "ok", 1800);
        });
      }
    );
  }

  // ==================== HISTORY VIEW ====================

  async function refreshMeetings() {
    const res = await callApi("list_meetings", state.historyFolderFilter || null, state.historyQuery || "");
    if (res.ok && Array.isArray(res.meetings)) {
      state.meetings = res.meetings;
    }
    if (state.selectedMeetingId && !state.meetings.some((m) => m.id === state.selectedMeetingId)) {
      if (!state.historyQuery && !state.historyFolderFilter) {
        state.selectedMeetingId = state.meetings.length ? state.meetings[0].id : null;
      }
    } else if (!state.selectedMeetingId && state.meetings.length) {
      state.selectedMeetingId = state.meetings[0].id;
    }
  }

  async function loadMeetingDetail(meetingId) {
    if (!meetingId) {
      state.selectedMeetingDetail = null;
      return;
    }
    const res = await callApi("get_meeting", meetingId);
    if (res.ok) {
      res.images = Array.isArray(res.images) ? res.images.map(normalizeMeetingImage).filter(Boolean) : [];
      state.selectedMeetingDetail = res;
      state.historyTemplateId = res.meeting && res.meeting.template_id ? res.meeting.template_id : "general";
      state.historyMinutesEditing = false;
      state.editingSegmentId = null;
    } else {
      toast(res.error || "Failed to load meeting", "err");
    }
  }

  function renderStructuredList(title, items) {
    const list = Array.isArray(items) ? items : [];
    if (!list.length) return "";
    return `
      <div class="card" style="background:var(--bg);">
        <h4 class="card-title" style="font-size:12.5px">${esc(title)}</h4>
        <ul class="bullet-list">${list.map((i) => `<li>${esc(fmtListItem(i))}</li>`).join("")}</ul>
      </div>
    `;
  }

  function updateHistoryImagesDom() {
    const det = state.selectedMeetingDetail;
    const m = det && det.meeting ? det.meeting : null;
    if (!det || !m) return;
    if (!Array.isArray(det.images)) det.images = [];
    const imgs = det.images;
    const segs = Array.isArray(det.segments) ? det.segments : [];
    const spTab = document.querySelector('#view-history [data-htab="scratchpad"]');
    if (spTab) spTab.textContent = imgs.length ? `Scratchpad · ${imgs.length}` : "Scratchpad";
    const trTab = document.querySelector('#view-history [data-htab="transcript"]');
    if (trTab) trTab.textContent = `Transcript (${segs.length})`;
    const countEl = document.getElementById("histImagesCount");
    if (countEl) countEl.textContent = `${imgs.length} saved`;
    const wrap = document.getElementById("histImagesWrap");
    if (!wrap) return;
    wrap.innerHTML = imagesStripHtml(imgs, {
      grid: true,
      emptyText: "No screenshots attached to this meeting yet.",
      confirmPrefix: "del-hist-img",
    });
    bindImageStripEvents(wrap, imgs, {
      confirmPrefix: "del-hist-img",
      onChange: updateHistoryImagesDom,
    });
  }

  function renderHistoryView() {
    const root = document.getElementById("view-history");
    if (!root) return;
    const det = state.selectedMeetingDetail;
    const m = det && det.meeting ? det.meeting : null;
    const segs = det && Array.isArray(det.segments) ? det.segments : [];
    const imgs = det && Array.isArray(det.images) ? det.images : [];
    const ctx = det && det.context_bundle ? det.context_bundle : null;
    const delKey = m ? `del-meeting-${m.id}` : "";

    root.innerHTML = `
      <div class="split-view">
        <div class="list-col">
          <div class="list-col-header">
            <input class="input" id="historySearchInput" type="search" placeholder="Search meetings…" value="${esc(state.historyQuery)}">
            <select class="select" id="historyFolderFilter" aria-label="Filter by folder">
              ${folderOptionsHtml(state.historyFolderFilter, "All folders")}
            </select>
          </div>
          <div class="list-scroll">
            ${state.meetings.length
              ? state.meetings.map((item) => `
                <button class="list-item${item.id === state.selectedMeetingId ? " active" : ""}" data-meeting-id="${esc(item.id)}" type="button">
                  <div class="list-item-title truncate">${esc(item.title || "Untitled meeting")}</div>
                  <div class="list-item-meta tnum">
                    <span>${esc(fmtDate(item.started_at))}</span>
                    ${item.status ? `<span class="badge" style="font-size:10px;padding:0 5px;">${esc(item.status)}</span>` : ""}
                  </div>
                </button>
              `).join("")
              : `<div class="empty-state">No meetings found.</div>`}
          </div>
        </div>

        <div class="detail-col">
          ${!m ? `
            <div class="empty-state" style="margin-top:60px">Select a meeting from the list to view minutes, scratchpad, transcript, and exports.</div>
          ` : `
            <div class="card">
              <div class="row-wrap">
                <input class="input" id="histTitleInput" type="text" value="${esc(m.title || "")}" style="flex:1;min-width:200px;font-size:15px;font-weight:600;">
                <button class="btn btn-secondary btn-sm" id="btnHistSaveTitle" type="button">Save Title</button>
                <button class="btn btn-danger btn-sm" id="btnHistDelete" type="button">${isArmed(delKey) ? "Confirm Delete" : "Delete"}</button>
                ${isArmed(delKey) ? `<button class="btn btn-ghost btn-xs" id="btnHistCancelDelete" type="button">Cancel</button>` : ""}
              </div>
              <div class="row-wrap">
                <select class="select" id="histFolderMove" aria-label="Move to folder">
                  ${folderOptionsHtml(m.folder_id || "", "Unfiled")}
                </select>
                <select class="select" id="histTemplateSelect" aria-label="Meeting template">
                  ${templateOptionsHtml(state.historyTemplateId)}
                </select>
                <button class="btn btn-secondary btn-sm" id="btnRegenerate" type="button">Regenerate Minutes</button>
                <span class="spacer"></span>
                <span class="dim tnum" style="font-size:12px">${esc(fmtDate(m.started_at))}</span>
              </div>
              <div class="row-wrap" style="padding-top:6px;border-top:1px solid var(--border);">
                <button class="btn btn-secondary btn-sm" id="btnCopyMd" type="button">Copy Markdown</button>
                <button class="btn btn-secondary btn-sm" id="btnExportFolder" type="button">Export .md to Folder</button>
                <button class="btn btn-secondary btn-sm" id="btnExportDialog" type="button">Save .md As…</button>
                <button class="btn btn-primary btn-sm" id="btnFollowUpEmail" type="button">Draft Follow-Up Email</button>
                ${ctx && ctx.sources && ctx.sources.length ? `<span class="badge tnum" style="margin-left:auto">~${fmtTokens(ctx.estimated_tokens)} tok · ${ctx.sources.length} sources</span>` : ""}
              </div>
            </div>

            <div class="tabs">
              <button class="tab-btn${state.historyTab === "minutes" ? " active" : ""}" data-htab="minutes" type="button">Final Minutes</button>
              <button class="tab-btn${state.historyTab === "scratchpad" ? " active" : ""}" data-htab="scratchpad" type="button">${imgs.length ? `Scratchpad · ${imgs.length}` : "Scratchpad"}</button>
              <button class="tab-btn${state.historyTab === "transcript" ? " active" : ""}" data-htab="transcript" type="button">Transcript (${segs.length})</button>
            </div>

            ${state.historyTab === "minutes" ? `
              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Minutes</h3>
                  <div class="row">
                    <button class="btn btn-secondary btn-xs" id="btnToggleMinEdit" type="button">${state.historyMinutesEditing ? "Preview" : "Edit Markdown"}</button>
                    ${state.historyMinutesEditing ? `<button class="btn btn-primary btn-xs" id="btnSaveMinutes" type="button">Save Minutes</button>` : ""}
                  </div>
                </div>
                ${state.historyMinutesEditing
                  ? `<textarea class="textarea mono" id="histMinutesEditor" style="min-height:280px;font-size:12.5px;">${esc(m.summary_md || "")}</textarea>`
                  : `
                    <div class="grid-3">
                      ${renderStructuredList("Decisions", m.decisions)}
                      ${renderStructuredList("Action Items", m.action_items)}
                      ${renderStructuredList("Open Questions", m.open_questions)}
                    </div>
                    <div class="md-body" style="margin-top:4px;">${renderMarkdown(m.summary_md || "")}</div>
                  `}
              </div>
            ` : ""}

            ${state.historyTab === "scratchpad" ? `
              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Scratchpad</h3>
                  <button class="btn btn-primary btn-sm" id="btnSaveHistScratchpad" type="button">Save Scratchpad</button>
                </div>
                <textarea class="textarea" id="histScratchpadEditor" style="min-height:260px;">${esc(m.scratchpad_md || "")}</textarea>
              </div>
              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Screenshots <span class="dim tnum" id="histImagesCount" style="font-size:11.5px;font-weight:400">${imgs.length} saved</span></h3>
                  <button class="btn btn-secondary btn-sm" id="btnHistAddImage" type="button">+ Image</button>
                </div>
                <div id="histImagesWrap">${imagesStripHtml(imgs, {
                  grid: true,
                  emptyText: "No screenshots attached to this meeting yet.",
                  confirmPrefix: "del-hist-img",
                })}</div>
              </div>
            ` : ""}

            ${state.historyTab === "transcript" ? `
              <div style="display:flex;flex-direction:column;gap:8px;">
                ${segs.length
                  ? segs.map((seg) => {
                      const kind = normKind(seg.kind);
                      const spkLow = String(seg.speaker || "").toLowerCase();
                      const isScreenshot = spkLow === "screenshot";
                      const isNote = spkLow === "note";
                      const isEditing = state.editingSegmentId === seg.id;
                      const isYou = spkLow === "you";
                      const cls = kind === "BOOKMARK" ? (isScreenshot ? "screenshot" : (isNote ? "note" : "bookmark")) : (isYou ? "you" : "others");
                      const badgeText = kind === "BOOKMARK" ? (isScreenshot ? "Screenshot" : (isNote ? "Note" : "Bookmark")) : (seg.speaker || "Others");
                      if (isEditing) {
                        return `
                          <div class="segment-card ${cls}">
                            <div class="row">
                              ${kind === "BOOKMARK"
                                ? `<span class="badge badge-${cls}">${esc(badgeText)}</span>`
                                : `<select class="select" id="editSegSpeaker" style="padding:3px 7px;font-size:12px;">
                                    <option value="You"${isYou ? " selected" : ""}>You</option>
                                    <option value="Others"${!isYou ? " selected" : ""}>Others</option>
                                  </select>`}
                              <span class="mono dim">${fmtTimer(seg.start_s)}</span>
                              <span class="spacer"></span>
                              <button class="btn btn-ghost btn-xs" id="cancelEditSeg" type="button">Cancel</button>
                              <button class="btn btn-primary btn-xs" id="saveEditSeg" data-seg-id="${esc(seg.id)}" type="button">Save</button>
                            </div>
                            <textarea class="textarea" id="editSegText" style="min-height:64px;">${esc(seg.text || "")}</textarea>
                          </div>
                        `;
                      }
                      return `
                        <div class="segment-card ${cls}">
                          <div class="segment-meta">
                            <span class="badge badge-${cls}">${esc(badgeText)}</span>
                            <span class="mono dim">${fmtTimer(seg.start_s)}</span>
                            <span class="spacer"></span>
                            <button class="btn btn-ghost btn-xs hist-edit-seg" data-seg-id="${esc(seg.id)}" type="button">Edit</button>
                          </div>
                          <p class="segment-text">${esc(seg.text || (kind === "BOOKMARK" ? (isScreenshot ? "Captured screenshot" : "Bookmarked moment") : ""))}</p>
                        </div>
                      `;
                    }).join("")
                  : `<div class="empty-state">No transcript segments recorded.</div>`}
              </div>
            ` : ""}
          `}
        </div>
      </div>
    `;

    root.querySelector("#historySearchInput").addEventListener("input", (e) => {
      const val = e.target.value;
      const selStart = e.target.selectionStart;
      state.historyQuery = val;
      if (state.historySearchTimer) window.clearTimeout(state.historySearchTimer);
      state.historySearchTimer = window.setTimeout(async () => {
        state.historySearchTimer = null;
        await refreshMeetings();
        if (state.view !== "history") return;
        renderHistoryView();
        const nextInput = document.getElementById("historySearchInput");
        if (nextInput) {
          nextInput.focus();
          if (typeof selStart === "number") nextInput.setSelectionRange(selStart, selStart);
        }
      }, 220);
    });
    root.querySelector("#historyFolderFilter").addEventListener("change", async (e) => {
      state.historyFolderFilter = e.target.value;
      await refreshMeetings();
      await loadMeetingDetail(state.selectedMeetingId);
      renderHistoryView();
    });
    root.querySelectorAll("[data-meeting-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedMeetingId = btn.dataset.meetingId;
        await loadMeetingDetail(state.selectedMeetingId);
        renderHistoryView();
      });
    });

    if (!m) return;

    const saveTitle = async () => {
      const next = root.querySelector("#histTitleInput").value.trim() || m.title;
      const res = await callApi("update_meeting", m.id, next, null, null, null);
      if (!res.ok) return toast(res.error || "Failed to update title", "err");
      if (res.meeting) state.selectedMeetingDetail.meeting = res.meeting;
      await refreshMeetings();
      await refreshFolders(state.selectedFolderId);
      renderHistoryView();
      toast("Title saved", "ok", 1800);
    };
    root.querySelector("#btnHistSaveTitle").addEventListener("click", saveTitle);
    root.querySelector("#histTitleInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") saveTitle();
    });

    root.querySelector("#histFolderMove").addEventListener("change", async (e) => {
      const nextFolder = e.target.value || "";
      const res = await callApi("update_meeting", m.id, null, nextFolder, null, null);
      if (!res.ok) return toast(res.error || "Failed to move meeting", "err");
      if (res.meeting) state.selectedMeetingDetail.meeting = res.meeting;
      await refreshMeetings();
      await refreshFolders();
      toast("Meeting moved", "ok", 1800);
    });

    root.querySelector("#histTemplateSelect").addEventListener("change", (e) => {
      state.historyTemplateId = e.target.value;
    });

    root.querySelector("#btnRegenerate").addEventListener("click", async () => {
      const btn = root.querySelector("#btnRegenerate");
      btn.disabled = true;
      btn.textContent = "Regenerating…";
      const res = await callApi("regenerate_summary", m.id, state.historyTemplateId);
      if (!res.ok) {
        toast(res.error || "Regeneration failed", "err");
        btn.disabled = false;
        btn.textContent = "Regenerate Minutes";
        return;
      }
      await loadMeetingDetail(m.id);
      await refreshFolders(state.selectedFolderId);
      renderHistoryView();
      toast("Minutes regenerated", "ok", 2200);
    });

    root.querySelector("#btnHistDelete").addEventListener("click", async () => {
      if (setConfirm(delKey, renderHistoryView)) {
        renderHistoryView();
        return;
      }
      const res = await callApi("delete_meeting", m.id);
      if (!res.ok) return toast(res.error || "Delete failed", "err");
      state.selectedMeetingId = null;
      state.selectedMeetingDetail = null;
      await refreshMeetings();
      await refreshFolders(state.selectedFolderId);
      renderHistoryView();
      toast("Meeting deleted", "ok", 1800);
    });
    const cancelDel = root.querySelector("#btnHistCancelDelete");
    if (cancelDel) {
      cancelDel.addEventListener("click", () => {
        clearConfirm(delKey);
        renderHistoryView();
      });
    }

    root.querySelector("#btnCopyMd").addEventListener("click", async () => {
      const exp = await callApi("export_meeting_md", m.id, "string");
      if (!exp.ok) return toast(exp.error || "Export failed", "err");
      const cp = await callApi("copy_to_clipboard", exp.markdown || "");
      if (cp.ok) toast("Markdown copied to clipboard", "ok", 2000);
      else toast(cp.error || "Clipboard copy failed", "err");
    });

    root.querySelector("#btnExportFolder").addEventListener("click", async () => {
      const res = await callApi("export_meeting_md", m.id, "folder");
      if (res.ok) toast(`Exported to ${res.path || "folder"}`, "ok", 3000);
      else toast(res.error || "Export failed", "err");
    });

    root.querySelector("#btnExportDialog").addEventListener("click", async () => {
      const res = await callApi("export_meeting_md", m.id, "dialog");
      if (res.ok) toast(res.path ? `Saved ${res.path}` : "Export saved", "ok", 3000);
      else if (res.error && !/cancel/i.test(res.error)) toast(res.error, "err");
    });

    root.querySelector("#btnFollowUpEmail").addEventListener("click", () => openFollowUpEmailModal(m));

    root.querySelectorAll("[data-htab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.historyTab = btn.dataset.htab;
        renderHistoryView();
      });
    });

    const toggleEdit = root.querySelector("#btnToggleMinEdit");
    if (toggleEdit) {
      toggleEdit.addEventListener("click", () => {
        state.historyMinutesEditing = !state.historyMinutesEditing;
        renderHistoryView();
      });
    }
    const saveMin = root.querySelector("#btnSaveMinutes");
    if (saveMin) {
      saveMin.addEventListener("click", async () => {
        const md = root.querySelector("#histMinutesEditor").value;
        const res = await callApi("update_meeting", m.id, null, null, md, null);
        if (!res.ok) return toast(res.error || "Failed to save minutes", "err");
        if (res.meeting) state.selectedMeetingDetail.meeting = res.meeting;
        state.historyMinutesEditing = false;
        renderHistoryView();
        toast("Minutes saved", "ok", 1800);
      });
    }
    const saveSp = root.querySelector("#btnSaveHistScratchpad");
    if (saveSp) {
      saveSp.addEventListener("click", async () => {
        const text = root.querySelector("#histScratchpadEditor").value;
        const res = await callApi("update_meeting", m.id, null, null, null, text);
        if (!res.ok) return toast(res.error || "Failed to save scratchpad", "err");
        if (res.meeting) state.selectedMeetingDetail.meeting = res.meeting;
        toast("Scratchpad saved", "ok", 1800);
      });
    }
    const histAddImg = root.querySelector("#btnHistAddImage");
    if (histAddImg) {
      histAddImg.addEventListener("click", async () => {
        const res = await callApi("add_meeting_image_dialog", m.id);
        if (!res.ok) {
          if (res.error && !/cancel/i.test(res.error)) toast(res.error, "err");
          return;
        }
        const added = Array.isArray(res.images) ? res.images : [];
        if (state.selectedMeetingDetail && state.selectedMeetingDetail.meeting && state.selectedMeetingDetail.meeting.id === m.id) {
          if (!Array.isArray(state.selectedMeetingDetail.images)) state.selectedMeetingDetail.images = [];
          if (!Array.isArray(state.selectedMeetingDetail.segments)) state.selectedMeetingDetail.segments = [];
          for (const item of added) {
            upsertMeetingImage(state.selectedMeetingDetail.images, item);
            if (item && item.segment) {
              const sIdx = item.segment.id ? state.selectedMeetingDetail.segments.findIndex((s) => s.id === item.segment.id) : -1;
              if (sIdx >= 0) state.selectedMeetingDetail.segments[sIdx] = item.segment;
              else state.selectedMeetingDetail.segments.push(item.segment);
            }
          }
          if (state.view === "history") updateHistoryImagesDom();
        }
        if (added.length) toast(`Added ${added.length} screenshot(s)`, "ok", 2000);
      });
    }
    bindImageStripEvents(root.querySelector("#histImagesWrap"), imgs, {
      confirmPrefix: "del-hist-img",
      onChange: updateHistoryImagesDom,
    });
    root.querySelectorAll(".hist-edit-seg").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.editingSegmentId = btn.dataset.segId;
        renderHistoryView();
      });
    });
    const cancelSeg = root.querySelector("#cancelEditSeg");
    if (cancelSeg) {
      cancelSeg.addEventListener("click", () => {
        state.editingSegmentId = null;
        renderHistoryView();
      });
    }
    const saveSeg = root.querySelector("#saveEditSeg");
    if (saveSeg) {
      saveSeg.addEventListener("click", async () => {
        const segId = saveSeg.dataset.segId;
        const text = root.querySelector("#editSegText").value;
        const spEl = root.querySelector("#editSegSpeaker");
        const speaker = spEl ? spEl.value : null;
        const res = await callApi("update_segment", segId, text, speaker);
        if (!res.ok) return toast(res.error || "Failed to save segment", "err");
        const idx = segs.findIndex((s) => s.id === segId);
        if (idx >= 0 && res.segment) segs[idx] = res.segment;
        state.editingSegmentId = null;
        renderHistoryView();
        toast("Segment updated", "ok", 1800);
      });
    }
  }

  function formatEmailText(email) {
    if (!email) return "";
    if (typeof email === "string") return email;
    if (typeof email === "object") {
      const subj = email.subject ? `Subject: ${email.subject}\n\n` : "";
      return `${subj}${email.body || ""}`;
    }
    return String(email);
  }

  async function openFollowUpEmailModal(meeting) {
    let emailText = formatEmailText(meeting.follow_up_email);
    const render = (bd, loading) => {
      bd.querySelector(".modal-body").innerHTML = loading
        ? `<div class="dim" style="padding:24px 0;text-align:center;">Drafting follow-up email with local LLM…</div>`
        : `<textarea class="textarea" id="emailDraftArea" style="min-height:280px;line-height:1.55;">${esc(emailText)}</textarea>`;
      const copyBtn = bd.querySelector("#emCopy");
      if (copyBtn) copyBtn.disabled = loading || !emailText.trim();
      const regenBtn = bd.querySelector("#emRegen");
      if (regenBtn) regenBtn.disabled = loading;
    };

    openModal(
      "Follow-Up Email",
      "",
      `
        <button class="btn btn-secondary" id="emRegen" type="button">Regenerate</button>
        <span class="spacer"></span>
        <button class="btn btn-ghost" id="emClose" type="button">Close</button>
        <button class="btn btn-primary" id="emCopy" type="button">Copy Email</button>
      `,
      async (bd) => {
        bd.querySelector("#emClose").addEventListener("click", closeModal);
        bd.querySelector("#emCopy").addEventListener("click", async () => {
          const ta = bd.querySelector("#emailDraftArea");
          const txt = ta ? ta.value : emailText;
          const res = await callApi("copy_to_clipboard", txt);
          if (res.ok) toast("Email copied to clipboard", "ok", 2000);
          else toast(res.error || "Copy failed", "err");
        });
        const runDraft = async () => {
          render(bd, true);
          const res = await callApi("draft_follow_up_email", meeting.id);
          if (!res.ok) {
            toast(res.error || "Failed to draft email", "err");
            render(bd, false);
            return;
          }
          emailText = formatEmailText(res.email);
          if (state.selectedMeetingDetail && state.selectedMeetingDetail.meeting && state.selectedMeetingDetail.meeting.id === meeting.id) {
            state.selectedMeetingDetail.meeting.follow_up_email = res.email;
          }
          render(bd, false);
        };
        bd.querySelector("#emRegen").addEventListener("click", runDraft);
        if (!emailText.trim()) await runDraft();
        else render(bd, false);
      }
    );
  }

  // ==================== MODELS VIEW ====================

  async function refreshModelsStatus() {
    const [olRes, whRes] = await Promise.all([
      callApi("list_ollama_models"),
      callApi("check_whisper_status"),
    ]);
    if (olRes.ok) {
      state.ollamaStatus = {
        running: Boolean(olRes.running),
        models: Array.isArray(olRes.models) ? olRes.models : [],
        error: olRes.error || "",
      };
    } else {
      state.ollamaStatus = { running: false, models: [], error: olRes.error || "" };
    }
    if (whRes.ok) {
      state.whisperStatus = {
        device: whRes.device || "",
        compute_type: whRes.compute_type || "",
        loaded_model: whRes.loaded_model || "",
        available_models: Array.isArray(whRes.available_models) && whRes.available_models.length ? whRes.available_models : WHISPER_MODELS,
      };
    }
    syncSidebarStatus();
  }

  function renderModelsView() {
    const root = document.getElementById("view-models");
    if (!root) return;
    const ol = state.ollamaStatus;
    const wh = state.whisperStatus;
    const activeModel = state.settings.ollama_model || "";
    const pullEntries = Object.values(state.modelPulls);
    const vadEnabled = state.settings.vad_enabled !== false;
    const vadThreshold = Number(state.settings.vad_threshold ?? 0.5);

    root.innerHTML = `
      <div class="page-header">
        <div>
          <h2 class="page-title">Models</h2>
          <p class="page-subtitle">Manage local Ollama LLMs and Whisper speech transcription.</p>
        </div>
        <button class="btn btn-secondary btn-sm" id="btnRefreshModels" type="button">Refresh Status</button>
      </div>
      <div class="view-scroll">
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">
              <span>Ollama</span>
              <span class="badge ${ol.running ? "badge-ok" : "badge-danger"}">${ol.running ? "Connected" : "Offline"}</span>
            </h3>
            <button class="btn btn-secondary btn-sm" id="btnUnloadModels" type="button" ${!ol.running ? "disabled" : ""}>Unload Models</button>
          </div>
          ${ol.error ? `<div class="dim" style="color:var(--danger);font-size:12px;">${esc(ol.error)}</div>` : ""}

          <div style="display:flex;flex-direction:column;gap:6px;">
            ${ol.models.length
              ? ol.models.map((m) => {
                  const isActive = m.name === activeModel;
                  const sz = m.size_gb !== undefined ? `${Number(m.size_gb).toFixed(1)} GB` : "";
                  return `
                    <div class="model-row${isActive ? " active-model" : ""}">
                      <span class="mono" style="font-weight:500">${esc(m.name)}</span>
                      <span class="dim tnum mono" style="font-size:11.5px">${esc(sz)}</span>
                      <span class="spacer"></span>
                      ${isActive
                        ? `<span class="badge badge-accent">Active</span>`
                        : `<button class="btn btn-secondary btn-xs set-active-model" data-model="${esc(m.name)}" type="button">Set Active</button>`}
                    </div>
                  `;
                }).join("")
              : `<div class="dim" style="font-size:12.5px;">No installed Ollama models reported.</div>`}
          </div>

          <div class="field" style="margin-top:6px;padding-top:10px;border-top:1px solid var(--border);">
            <label class="field-label" for="pullModelInput">Pull Model</label>
            <div class="row">
              <input class="input mono" id="pullModelInput" type="text" placeholder="gemma4:12b" style="flex:1;">
              <button class="btn btn-primary" id="btnPullModel" type="button">Pull</button>
            </div>
            <div class="row-wrap" style="margin-top:4px;">
              ${PRESET_MODELS.map((p) => `<button class="badge badge-btn mono preset-pull" data-preset="${esc(p)}" type="button">${esc(p)}</button>`).join("")}
            </div>
          </div>

          <div id="modelPullList" style="display:flex;flex-direction:column;gap:8px;">
            ${pullEntries.map((p) => {
              const pct = p.total > 0 ? Math.min(100, Math.round((p.completed / p.total) * 100)) : 0;
              return `
                <div class="context-bar">
                  <div class="row">
                    <span class="mono" style="font-size:12px">${esc(p.name)}</span>
                    <span class="dim" style="font-size:11.5px">${esc(p.status || "")}</span>
                    <span class="spacer"></span>
                    <span class="mono tnum" style="font-size:11.5px">${p.total > 0 ? `${pct}%` : ""}</span>
                  </div>
                  <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
                </div>
              `;
            }).join("")}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h3 class="card-title">Whisper Transcription</h3>
            <span class="badge mono">${esc(wh.device || state.settings.whisper_device || "auto")} · ${esc(wh.compute_type || state.settings.whisper_compute || "default")}</span>
          </div>
          <div class="grid-3">
            <div class="context-bar">
              <span class="field-hint">Device</span>
              <strong class="mono">${esc(wh.device || state.settings.whisper_device || "auto")}</strong>
            </div>
            <div class="context-bar">
              <span class="field-hint">Compute Type</span>
              <strong class="mono">${esc(wh.compute_type || state.settings.whisper_compute || "default")}</strong>
            </div>
            <div class="context-bar">
              <span class="field-hint">Loaded Model</span>
              <strong class="mono">${esc(wh.loaded_model || "idle")}</strong>
            </div>
          </div>
          <div class="grid-2" style="margin-top:4px;">
            <div class="field">
              <label class="field-label" for="whisperModelSelect">Whisper Model</label>
              <select class="select mono" id="whisperModelSelect">
                ${(wh.available_models || WHISPER_MODELS).map((wm) => `<option value="${esc(wm)}"${wm === (state.settings.whisper_model || "turbo") ? " selected" : ""}>${esc(wm)}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label class="field-label">Silero VAD Filter</label>
              <div class="row" style="height:34px;">
                <label class="switch">
                  <input type="checkbox" id="modelsVadToggle"${vadEnabled ? " checked" : ""}>
                  <span class="switch-track"></span>
                  <span>${vadEnabled ? "Enabled" : "Disabled"}</span>
                </label>
                <span class="spacer"></span>
                <span class="mono tnum dim" id="modelsVadVal">${vadThreshold.toFixed(2)}</span>
              </div>
              <input type="range" id="modelsVadSlider" min="0.1" max="0.9" step="0.05" value="${vadThreshold}" ${!vadEnabled ? "disabled" : ""}>
            </div>
          </div>
        </div>
      </div>
    `;

    root.querySelector("#btnRefreshModels").addEventListener("click", async () => {
      await refreshModelsStatus();
      renderModelsView();
    });
    root.querySelector("#btnUnloadModels").addEventListener("click", async () => {
      const res = await callApi("unload_models");
      if (res.ok) toast("Models unloaded from memory", "ok", 2200);
      else toast(res.error || "Unload failed", "err");
    });
    root.querySelectorAll(".set-active-model").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await callApi("update_settings", { ollama_model: btn.dataset.model });
        if (!res.ok) return toast(res.error || "Failed to set active model", "err");
        state.settings = res.settings || { ...state.settings, ollama_model: btn.dataset.model };
        syncSidebarStatus();
        renderModelsView();
        toast(`Active model: ${btn.dataset.model}`, "ok", 2000);
      });
    });
    root.querySelectorAll(".preset-pull").forEach((btn) => {
      btn.addEventListener("click", () => {
        root.querySelector("#pullModelInput").value = btn.dataset.preset;
      });
    });
    root.querySelector("#btnPullModel").addEventListener("click", async () => {
      const name = root.querySelector("#pullModelInput").value.trim();
      if (!name) return;
      state.modelPulls[name] = { name, status: "Starting…", completed: 0, total: 0 };
      renderModelsView();
      const res = await callApi("pull_ollama_model", name);
      if (!res.ok) {
        delete state.modelPulls[name];
        renderModelsView();
        return toast(res.error || "Pull failed", "err");
      }
      toast(`Pulling ${name}`, "info", 2400);
    });
    root.querySelector("#whisperModelSelect").addEventListener("change", async (e) => {
      const res = await callApi("update_settings", { whisper_model: e.target.value });
      if (res.ok && res.settings) state.settings = res.settings;
      else toast(res.error || "Failed to update Whisper model", "err");
      syncSidebarStatus();
    });
    root.querySelector("#modelsVadToggle").addEventListener("change", async (e) => {
      const res = await callApi("update_settings", { vad_enabled: e.target.checked });
      if (res.ok && res.settings) state.settings = res.settings;
      else toast(res.error || "Failed to update VAD", "err");
      renderModelsView();
    });
    const slider = root.querySelector("#modelsVadSlider");
    slider.addEventListener("input", () => {
      root.querySelector("#modelsVadVal").textContent = Number(slider.value).toFixed(2);
    });
    slider.addEventListener("change", async () => {
      const res = await callApi("update_settings", { vad_threshold: Number(slider.value) });
      if (res.ok && res.settings) state.settings = res.settings;
      else toast(res.error || "Failed to update VAD threshold", "err");
    });
  }

  // ==================== SETTINGS VIEW ====================

  async function refreshTemplates() {
    const res = await callApi("list_templates");
    if (res.ok && Array.isArray(res.templates)) {
      state.templates = res.templates;
    }
    if (!state.selectedTemplateId && state.templates.length) {
      state.selectedTemplateId = state.templates[0].id;
    }
  }

  async function patchSetting(patch, successMsg) {
    const res = await callApi("update_settings", patch);
    if (!res.ok) {
      toast(res.error || "Failed to save setting", "err");
      return false;
    }
    if (res.settings) state.settings = res.settings;
    syncSidebarStatus();
    if (successMsg) toast(successMsg, "ok", 1800);
    return true;
  }

  function renderSettingsView() {
    const root = document.getElementById("view-settings");
    if (!root) return;
    const s = state.settings;
    const tpls = state.templates;
    const activeTpl = tpls.find((t) => t.id === state.selectedTemplateId) || tpls[0] || null;
    const vadEnabled = s.vad_enabled !== false;
    const vadThreshold = Number(s.vad_threshold ?? 0.5);

    root.innerHTML = `
      <div class="page-header">
        <div>
          <h2 class="page-title">Settings</h2>
          <p class="page-subtitle">Audio capture, local LLM context, floating overlay, and meeting templates.</p>
        </div>
        <button class="btn btn-secondary btn-sm" id="btnOpenDataFolder" type="button">Open Data Folder</button>
      </div>
      <div class="view-scroll">
        <div class="card">
          <h3 class="card-title">Audio &amp; Transcription</h3>
          <div class="grid-3">
            <div class="field">
              <label class="field-label" for="setChunkSeconds">Chunk Seconds</label>
              <input class="input tnum" id="setChunkSeconds" type="number" min="1" max="30" step="1" value="${esc(s.chunk_seconds ?? 5)}">
            </div>
            <div class="field">
              <label class="field-label" for="setSummaryInterval">Live Summary Interval (s)</label>
              <input class="input tnum" id="setSummaryInterval" type="number" min="10" max="300" step="5" value="${esc(s.summary_interval_s ?? 45)}">
            </div>
            <div class="field">
              <label class="field-label" for="setWhisperDevice">Whisper Device</label>
              <select class="select mono" id="setWhisperDevice">
                ${["auto", "cuda", "cpu"].map((v) => `<option value="${v}"${(s.whisper_device || "auto") === v ? " selected" : ""}>${v}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label class="field-label" for="setWhisperCompute">Whisper Compute Type</label>
              <select class="select mono" id="setWhisperCompute">
                ${["float16", "int8_float16", "int8", "float32"].map((v) => `<option value="${v}"${(s.whisper_compute || "float16") === v ? " selected" : ""}>${v}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label class="field-label">Silero VAD</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setVadEnabled"${vadEnabled ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>${vadEnabled ? "Enabled" : "Disabled"}</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label" for="setVadThreshold">VAD Threshold <span class="mono dim" id="setVadVal">${vadThreshold.toFixed(2)}</span></label>
              <input type="range" id="setVadThreshold" min="0.1" max="0.9" step="0.05" value="${vadThreshold}" style="margin-top:8px;">
            </div>
            <div class="field">
              <label class="field-label" for="setMicGain">Mic Gain Boost <span class="mono dim" id="setMicGainVal">${Number(s.mic_gain ?? 1).toFixed(1)}x</span></label>
              <input type="range" id="setMicGain" min="0.5" max="10" step="0.5" value="${Number(s.mic_gain ?? 1)}" style="margin-top:8px;">
            </div>
            <div class="field">
              <label class="field-label" for="setWhisperLang">Transcription Language</label>
              <select class="select" id="setWhisperLang">
                ${[
                  ["en", "English (en)"],
                  ["auto", "Auto-detect"],
                  ["zh", "Chinese (zh)"],
                  ["ms", "Malay (ms)"],
                  ["ja", "Japanese (ja)"],
                  ["es", "Spanish (es)"],
                  ["fr", "French (fr)"],
                  ["de", "German (de)"],
                ]
                  .map(([val, label]) => `<option value="${esc(val)}"${(s.whisper_language || "en") === val ? " selected" : ""}>${esc(label)}</option>`)
                  .join("")}
              </select>
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">LLM &amp; Context</h3>
          <div class="grid-3">
            <div class="field">
              <label class="field-label" for="setOllamaUrl">Ollama URL</label>
              <input class="input mono" id="setOllamaUrl" type="text" value="${esc(s.ollama_url || "http://127.0.0.1:11434")}">
            </div>
            <div class="field">
              <label class="field-label" for="setOllamaModel">Active Model</label>
              <input class="input mono" id="setOllamaModel" type="text" value="${esc(s.ollama_model || "gemma4:12b")}">
            </div>
            <div class="field">
              <label class="field-label" for="setNumCtx">num_ctx Cap</label>
              <input class="input mono tnum" id="setNumCtx" type="number" min="2048" max="131072" step="1024" value="${esc(s.num_ctx ?? 16384)}">
            </div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">Overlay &amp; App</h3>
          <div class="grid-3">
            <div class="field">
              <label class="field-label">Overlay Enabled</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setOverlayEnabled"${s.overlay_enabled !== false ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>Show floating pill</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label" for="setOverlayPos">Overlay Position</label>
              <select class="select" id="setOverlayPos">
                ${["bottom-center", "bottom-right", "top-center", "top-right"].map((pos) => `<option value="${pos}"${(s.overlay_position || "bottom-center") === pos ? " selected" : ""}>${pos}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label class="field-label">Screen-Share Stealth (WDA_EXCLUDEFROMCAPTURE)</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setOverlayStealth"${state.overlayStealth || s.overlay_stealth ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>${state.overlayStealthSupported ? "Hide from capture" : "Unsupported"}</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label">Close Window to Tray</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setCloseToTray"${s.close_to_tray ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>Keep running in background</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label">Start Hidden</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setStartHidden"${s.start_hidden ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>Start in tray</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label">Launch on Startup</label>
              <label class="switch" style="height:34px;">
                <input type="checkbox" id="setLaunchStartup"${s.launch_on_startup ? " checked" : ""}>
                <span class="switch-track"></span>
                <span>Windows startup</span>
              </label>
            </div>
            <div class="field">
              <label class="field-label" for="setUnloadIdle">Unload Model After Idle (min)</label>
              <input class="input tnum" id="setUnloadIdle" type="number" min="0" max="240" step="1" value="${esc(s.unload_after_minutes ?? 10)}">
            </div>
          </div>
          <div class="row-wrap" style="padding-top:8px;border-top:1px solid var(--border);align-items:flex-end;">
            <div class="field" style="min-width:220px;">
              <label class="field-label" for="setBookmarkHotkey">Bookmark Hotkey</label>
              <input class="input mono" id="setBookmarkHotkey" type="text" value="${esc(s.bookmark_hotkey || "Ctrl+Shift+M")}">
            </div>
            <button class="btn btn-secondary" id="btnSaveHotkey" type="button">Save Hotkey</button>
            ${state.hotkeyStatus ? `<span class="dim" style="font-size:12px;">${esc(state.hotkeyStatus)}</span>` : ""}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h3 class="card-title">Meeting Templates</h3>
            <button class="btn btn-primary btn-sm" id="btnSaveTemplate" type="button" ${!activeTpl ? "disabled" : ""}>Save Template</button>
          </div>
          ${tpls.length ? `
            <div class="grid-2">
              <div class="field">
                <label class="field-label" for="tplPickSelect">Template</label>
                <select class="select" id="tplPickSelect">
                  ${tpls.map((t) => `<option value="${esc(t.id)}"${activeTpl && t.id === activeTpl.id ? " selected" : ""}>${esc(t.name)}</option>`).join("")}
                </select>
              </div>
              <div class="field">
                <label class="field-label" for="tplNameInput">Display Name</label>
                <input class="input" id="tplNameInput" type="text" value="${esc(activeTpl ? activeTpl.name : "")}">
              </div>
            </div>
            <div class="field">
              <label class="field-label" for="tplPromptInput">Prompt Markdown</label>
              <textarea class="textarea mono" id="tplPromptInput" style="min-height:200px;font-size:12.5px;">${esc(activeTpl ? activeTpl.prompt_md : "")}</textarea>
            </div>
          ` : `<div class="dim" style="font-size:12.5px;">No templates loaded.</div>`}
        </div>

        <div class="card" id="aboutCard">
          <div class="card-header">
            <h3 class="card-title">About</h3>
            <span class="dim tnum" style="font-size:12px;">v1.0 · MIT License</span>
          </div>
          <div class="dim" style="font-size:13px;line-height:1.5;">
            Built by <strong style="color:var(--text);">Dave Seah Yong Sheng</strong> (@DSeahYS). 100% local meeting recorder, live transcriber, and notes workspace.
          </div>
          <div class="row-wrap" style="align-items:center;gap:8px;">
            <span class="mono" style="font-size:12px;color:var(--text);user-select:text;">https://github.com/DSeahYS/MeetNotes</span>
            <button class="btn btn-secondary btn-xs" id="btnCopyRepoUrl" type="button">Copy URL</button>
          </div>
        </div>
      </div>
    `;

    root.querySelector("#btnOpenDataFolder").addEventListener("click", async () => {
      const res = await callApi("open_data_folder", "");
      if (!res.ok) toast(res.error || "Could not open folder", "err");
    });
    root.querySelector("#btnCopyRepoUrl").addEventListener("click", async () => {
      const res = await callApi("copy_to_clipboard", "https://github.com/DSeahYS/MeetNotes");
      if (res.ok) toast("Repository URL copied", "ok", 1800);
      else toast(res.error || "Copy failed", "err");
    });

    const bindNum = (id, key) => {
      root.querySelector(id).addEventListener("change", (e) => patchSetting({ [key]: Number(e.target.value) }, "Setting saved"));
    };
    const bindStr = (id, key) => {
      root.querySelector(id).addEventListener("change", (e) => patchSetting({ [key]: e.target.value.trim() }, "Setting saved"));
    };
    const bindBool = (id, key, rerender = false) => {
      root.querySelector(id).addEventListener("change", async (e) => {
        const ok = await patchSetting({ [key]: e.target.checked }, "Setting saved");
        if (!ok) e.target.checked = !e.target.checked;
        else if (rerender) renderSettingsView();
      });
    };

    bindNum("#setChunkSeconds", "chunk_seconds");
    bindNum("#setSummaryInterval", "summary_interval_s");
    bindStr("#setWhisperDevice", "whisper_device");
    bindStr("#setWhisperCompute", "whisper_compute");
    bindStr("#setWhisperLang", "whisper_language");
    bindBool("#setVadEnabled", "vad_enabled", true);

    const vadSlider = root.querySelector("#setVadThreshold");
    vadSlider.addEventListener("input", () => {
      root.querySelector("#setVadVal").textContent = Number(vadSlider.value).toFixed(2);
    });
    vadSlider.addEventListener("change", () => patchSetting({ vad_threshold: Number(vadSlider.value) }, "VAD threshold saved"));

    const gainSlider = root.querySelector("#setMicGain");
    gainSlider.addEventListener("input", () => {
      root.querySelector("#setMicGainVal").textContent = `${Number(gainSlider.value).toFixed(1)}x`;
    });
    gainSlider.addEventListener("change", () => patchSetting({ mic_gain: Number(gainSlider.value) }, "Mic gain saved"));

    bindStr("#setOllamaUrl", "ollama_url");
    bindStr("#setOllamaModel", "ollama_model");
    bindNum("#setNumCtx", "num_ctx");
    bindBool("#setOverlayEnabled", "overlay_enabled");
    bindStr("#setOverlayPos", "overlay_position");
    bindBool("#setStartHidden", "start_hidden");
    bindBool("#setCloseToTray", "close_to_tray");
    bindBool("#setLaunchStartup", "launch_on_startup");
    bindNum("#setUnloadIdle", "unload_after_minutes");

    root.querySelector("#setOverlayStealth").addEventListener("change", async (e) => {
      const target = e.target.checked;
      const res = await callApi("set_overlay_stealth", target);
      if (!res.ok) {
        e.target.checked = state.overlayStealth;
        toast(res.error || "Screen-share stealth unavailable", "err", 3800);
        return;
      }
      state.overlayStealth = Boolean(res.active);
      e.target.checked = state.overlayStealth;
      state.settings.overlay_stealth = state.overlayStealth;
      toast(state.overlayStealth ? "Overlay hidden from screen share" : "Screen-share stealth disabled", "ok", 2200);
    });

    root.querySelector("#btnSaveHotkey").addEventListener("click", () => {
      const hk = root.querySelector("#setBookmarkHotkey").value.trim();
      if (hk) patchSetting({ bookmark_hotkey: hk }, "Hotkey saved");
    });

    const pick = root.querySelector("#tplPickSelect");
    if (pick) {
      pick.addEventListener("change", () => {
        state.selectedTemplateId = pick.value;
        renderSettingsView();
      });
      root.querySelector("#btnSaveTemplate").addEventListener("click", async () => {
        const id = pick.value;
        const name = root.querySelector("#tplNameInput").value.trim() || id;
        const promptMd = root.querySelector("#tplPromptInput").value;
        const res = await callApi("save_template", id, name, promptMd);
        if (!res.ok) return toast(res.error || "Failed to save template", "err");
        await refreshTemplates();
        renderSettingsView();
        toast("Template saved", "ok", 2000);
      });
    }
  }

  // ==================== OVERLAY CONTROL ====================

  async function toggleOverlay() {
    const res = await callApi("toggle_overlay", null);
    if (!res.ok) return toast(res.error || "Overlay toggle failed", "err");
    state.overlayVisible = Boolean(res.visible);
    syncSidebarStatus();
    const btn = document.getElementById("btnLiveOverlay");
    if (btn) btn.textContent = state.overlayVisible ? "Hide Overlay" : "Overlay";
  }

  // ==================== PUSH EVENT HANDLER ====================

  function handleEvent(evt) {
    if (!evt || typeof evt !== "object") return;
    if (!state.booted) {
      state.pendingEvents.push(evt);
      return;
    }

    switch (evt.type) {
      case "session_state": {
        const prev = state.sessionState;
        state.sessionState = normState(evt.state);
        if (typeof evt.elapsed_s === "number") state.elapsedS = evt.elapsed_s;
        if (state.sessionState === "IDLE" && prev !== "IDLE") {
          state.activeMeeting = null;
        }
        syncSidebarStatus();
        if (state.view === "live") {
          if (state.sessionState !== prev) {
            const active = document.activeElement;
            const restoreScratchpad = active && active.id === "liveScratchpad";
            const selStart = restoreScratchpad ? active.selectionStart : null;
            const selEnd = restoreScratchpad ? active.selectionEnd : null;
            renderLiveView();
            if (restoreScratchpad) {
              const sp = document.getElementById("liveScratchpad");
              if (sp) {
                sp.focus();
                if (selStart !== null && selEnd !== null) sp.setSelectionRange(selStart, selEnd);
              }
            }
          } else {
            const timerEl = document.getElementById("liveTimerText");
            if (timerEl) timerEl.textContent = fmtTimer(state.elapsedS);
          }
        }
        break;
      }
      case "audio_levels": {
        state.audioLevels = {
          mic: Math.max(0, Math.min(1, Number(evt.mic) || 0)),
          loopback: Math.max(0, Math.min(1, Number(evt.loopback) || 0)),
        };
        updateMeterDom();
        break;
      }
      case "transcript_segment": {
        upsertSegment(evt.segment);
        break;
      }
      case "meeting_image_added": {
        const imgObj = normalizeMeetingImage({ ...(evt.image || {}), thumb_url: evt.thumb_url || "" });
        if (!imgObj) break;
        if (state.activeMeeting && state.activeMeeting.id === evt.meeting_id) {
          upsertMeetingImage(state.liveImages, imgObj);
          if (evt.segment) upsertSegment(evt.segment);
          if (state.view === "live") updateLiveImagesDom();
        }
        if (state.selectedMeetingDetail && state.selectedMeetingDetail.meeting && state.selectedMeetingDetail.meeting.id === evt.meeting_id) {
          if (!Array.isArray(state.selectedMeetingDetail.images)) state.selectedMeetingDetail.images = [];
          upsertMeetingImage(state.selectedMeetingDetail.images, imgObj);
          if (evt.segment) {
            if (!Array.isArray(state.selectedMeetingDetail.segments)) state.selectedMeetingDetail.segments = [];
            const sIdx = evt.segment.id ? state.selectedMeetingDetail.segments.findIndex((s) => s.id === evt.segment.id) : -1;
            if (sIdx >= 0) state.selectedMeetingDetail.segments[sIdx] = evt.segment;
            else state.selectedMeetingDetail.segments.push(evt.segment);
          }
          if (state.view === "history") updateHistoryImagesDom();
        }
        break;
      }
      case "live_summary": {
        state.liveSummary = evt.summary || null;
        if (state.view === "live") updateLiveSummaryDom();
        break;
      }
      case "meeting_finalized": {
        const m = evt.meeting;
        state.sessionState = "IDLE";
        state.activeMeeting = null;
        state.scratchpadDraft = "";
        state.liveImages = [];
        state.liveChatMessages = [];
        state.liveChatPending = false;
        state.liveChatEpoch += 1;
        state.streamingLiveChatEl = null;
        syncSidebarStatus();
        toast(`Meeting finalized: ${m && m.title ? m.title : "Saved"}`, "ok", 3500);
        refreshMeetings().then(() => {
          if (state.view === "live") renderLiveView();
          else if (state.view === "history") {
            if (m && m.id && !state.selectedMeetingId) state.selectedMeetingId = m.id;
            loadMeetingDetail(state.selectedMeetingId).then(renderHistoryView);
          }
        });
        break;
      }
      case "meeting_error": {
        toast(evt.message || "Meeting error", "err", 4800);
        break;
      }
      case "overlay_state": {
        if (typeof evt.visible === "boolean") state.overlayVisible = evt.visible;
        if (typeof evt.stealth === "boolean") state.overlayStealth = evt.stealth;
        syncSidebarStatus();
        const btn = document.getElementById("btnLiveOverlay");
        if (btn) btn.textContent = state.overlayVisible ? "Hide Overlay" : "Overlay";
        const stToggle = document.getElementById("setOverlayStealth");
        if (stToggle) stToggle.checked = state.overlayStealth;
        break;
      }
      case "model_pull_progress": {
        const name = evt.name || "model";
        const entry = {
          name,
          status: evt.status || "",
          completed: Number(evt.completed) || 0,
          total: Number(evt.total) || 0,
        };
        if (/success|done|complete/i.test(entry.status) && entry.total > 0 && entry.completed >= entry.total) {
          delete state.modelPulls[name];
          toast(`Pulled ${name}`, "ok", 2800);
          refreshModelsStatus().then(() => {
            if (state.view === "models") renderModelsView();
          });
        } else {
          state.modelPulls[name] = entry;
          if (state.view === "models") renderModelsView();
        }
        break;
      }
      case "navigate": {
        const target = evt.view || "live";
        if (target === "history" && evt.meeting_id) {
          state.selectedMeetingId = evt.meeting_id;
          switchView("history");
          loadMeetingDetail(evt.meeting_id).then(renderHistoryView);
        } else if (target === "folders" && evt.folder_id) {
          state.selectedFolderId = evt.folder_id;
          switchView("folders");
          loadFolderDetail(evt.folder_id).then(renderFoldersView);
        } else {
          switchView(target);
        }
        break;
      }
      case "chat_chunk": {
        if (evt.folder_id && evt.folder_id !== state.selectedFolderId) break;
        const scroller = document.getElementById("folderChatMessages");
        if (!scroller) break;
        const delta = evt.chunk ?? evt.delta ?? evt.text ?? "";
        if (!state.streamingChatEl) {
          const el = document.createElement("div");
          el.className = "chat-msg assistant";
          el.innerHTML = `<div class="md-body"></div>`;
          scroller.appendChild(el);
          state.streamingChatEl = { el, text: "" };
        }
        if (typeof evt.content === "string" && !delta) {
          state.streamingChatEl.text = evt.content;
        } else {
          state.streamingChatEl.text += String(delta);
        }
        state.streamingChatEl.el.querySelector(".md-body").innerHTML = renderMarkdown(state.streamingChatEl.text);
        if (Array.isArray(evt.sources) && evt.sources.length) {
          let chips = state.streamingChatEl.el.querySelector(".chip-list");
          if (!chips) {
            chips = document.createElement("div");
            chips.className = "chip-list";
            state.streamingChatEl.el.appendChild(chips);
          }
          chips.innerHTML = evt.sources.map((s) => `<span class="chip">${esc(fmtSource(s))}</span>`).join("");
        }
        scroller.scrollTop = scroller.scrollHeight;
        if (evt.done) state.streamingChatEl = null;
        break;
      }
      case "live_chat_chunk": {
        if (!state.liveChatPending && !state.streamingLiveChatEl) break;
        const scroller = document.getElementById("liveChatMessages");
        if (!scroller) {
          if (evt.done) state.streamingLiveChatEl = null;
          break;
        }
        const delta = evt.delta ?? evt.chunk ?? evt.text ?? "";
        if (!state.streamingLiveChatEl) {
          if (evt.done && !delta) break;
          const empty = scroller.querySelector(".live-qa-empty");
          if (empty) empty.remove();
          const el = document.createElement("div");
          el.className = "chat-msg assistant";
          if (evt.message_id) el.dataset.msgId = String(evt.message_id);
          el.innerHTML = `<div class="md-body"></div>`;
          scroller.appendChild(el);
          state.streamingLiveChatEl = { el, text: "", messageId: evt.message_id || "" };
        } else if (evt.message_id && state.streamingLiveChatEl.messageId && evt.message_id !== state.streamingLiveChatEl.messageId) {
          break;
        }
        if (delta) {
          state.streamingLiveChatEl.text += String(delta);
          state.streamingLiveChatEl.el.querySelector(".md-body").innerHTML = renderMarkdown(state.streamingLiveChatEl.text);
          scroller.scrollTop = scroller.scrollHeight;
        }
        if (evt.done) state.streamingLiveChatEl = null;
        break;
      }
      default:
        break;
    }
  }

  window.meetnotesOnEvent = handleEvent;

  // ==================== BOOTSTRAP ====================

  async function bootstrap() {
    if (state.booted) return;
    const st = await callApi("get_state");
    if (st.ok) {
      state.sessionState = normState(st.session_state);
      state.activeMeeting = st.active_meeting || null;
      state.liveSummary = st.live_summary || null;
      state.settings = st.settings || {};
      state.audioDevices = st.audio_devices || { mics: [], loopbacks: [] };
      state.ollamaStatus = {
        running: Boolean(st.ollama_status && st.ollama_status.running),
        models: Array.isArray(st.models) ? st.models : (st.ollama_status && Array.isArray(st.ollama_status.models) ? st.ollama_status.models : []),
        error: (st.ollama_status && st.ollama_status.error) || "",
      };
      state.overlayStealthSupported = st.overlay_stealth_supported !== false;
      state.overlayStealth = Boolean(state.settings.overlay_stealth);
      state.hotkeyStatus = typeof st.hotkey_status === "string"
        ? st.hotkey_status
        : (st.hotkey_status && st.hotkey_status.error ? st.hotkey_status.error : "");
      if (state.activeMeeting) {
        state.draftTitle = state.activeMeeting.title || "Untitled meeting";
        state.draftFolderId = state.activeMeeting.folder_id || "";
        state.draftTemplateId = state.activeMeeting.template_id || "general";
        state.scratchpadDraft = state.activeMeeting.scratchpad_md || "";
      }
      if (state.draftFolderId) {
        refreshLiveFolderPreview(state.draftFolderId);
      }
    } else {
      toast(st.error || "Failed to initialize MeetNotes", "err", 5000);
    }

    await Promise.allSettled([
      refreshFolders(),
      refreshTemplates(),
      refreshMeetings(),
      refreshModelsStatus(),
    ]);

    if (state.activeMeeting && state.activeMeeting.id) {
      const mRes = await callApi("get_meeting", state.activeMeeting.id);
      if (mRes.ok && Array.isArray(mRes.segments)) state.segments = mRes.segments;
      if (mRes.ok && Array.isArray(mRes.images)) {
        state.liveImages = mRes.images.map(normalizeMeetingImage).filter(Boolean);
      }
    }
    if (state.selectedMeetingId) {
      await loadMeetingDetail(state.selectedMeetingId);
    }

    state.booted = true;
    const queued = state.pendingEvents.splice(0);
    for (const evt of queued) handleEvent(evt);

    startElapsedLoop();
    renderCurrentView();
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    document.getElementById("sidebarOverlayBtn").addEventListener("click", toggleOverlay);
    const creditBtn = document.getElementById("sidebarCreditBtn");
    if (creditBtn) {
      creditBtn.addEventListener("click", () => {
        switchView("settings");
        window.requestAnimationFrame(() => {
          const about = document.getElementById("aboutCard");
          if (about) about.scrollIntoView({ behavior: "smooth", block: "end" });
        });
      });
    }

    document.addEventListener("click", (e) => {
      const pop = document.getElementById("contextPopover");
      if (pop && !pop.classList.contains("hidden") && !pop.contains(e.target) && e.target.id !== "contextBudgetBtn") {
        closePopover();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closePopover();
        closeModal();
      }
    });
    document.addEventListener("paste", handleLiveImagePaste);
    // Prevent WebView2 from navigating away if a file is dropped outside the dropzone.
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => {
      if (!e.target.closest || !e.target.closest("#docDropzone")) e.preventDefault();
    });

    if (getApi()) {
      bootstrap();
    } else {
      window.addEventListener("pywebviewready", bootstrap, { once: true });
    }
  });
})();
