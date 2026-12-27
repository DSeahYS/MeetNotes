(() => {
  "use strict";

  const state = {
    booted: false,
    sessionState: "IDLE",
    elapsedS: 0,
    lastTick: 0,
    timerId: null,
    stealth: false,
    stealthSupported: true,
    expanded: false,
    userCollapsed: false,
    bullets: [],
    actionItems: [],
    lastSegment: null,
    pendingEvents: [],
    toastTimer: null,
  };

  function normState(s) {
    return String(s || "IDLE").toUpperCase();
  }

  function normKind(k) {
    return String(k || "SPEECH").toUpperCase();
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

  function getApi() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  async function callApi(method, ...args) {
    const api = getApi();
    if (!api || typeof api[method] !== "function") {
      return { ok: false, error: `Unavailable: ${method}` };
    }
    try {
      const res = await api[method](...args);
      return res && typeof res === "object" ? res : { ok: true, value: res };
    } catch (err) {
      return { ok: false, error: err && err.message ? err.message : String(err) };
    }
  }

  function showToast(msg, kind = "", ms = 2200) {
    const el = document.getElementById("ovToast");
    if (!el) return;
    el.textContent = String(msg || "");
    el.className = `ov-toast${kind ? ` ${kind}` : ""}`;
    if (state.toastTimer) window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => {
      el.classList.add("hidden");
    }, ms);
  }

  function renderSession() {
    const dot = document.getElementById("ovRecDot");
    const timer = document.getElementById("ovTimer");
    const pauseBtn = document.getElementById("ovPauseBtn");
    const pauseIcon = document.getElementById("ovPauseIcon");
    const stopBtn = document.getElementById("ovStopBtn");
    const s = state.sessionState;

    if (dot) {
      dot.className = `rec-dot${s === "RECORDING" ? " recording" : s === "PAUSED" ? " paused" : s === "FINALIZING" ? " finalizing" : ""}`;
    }
    if (timer) timer.textContent = fmtTimer(state.elapsedS);

    const active = s === "RECORDING" || s === "PAUSED";
    if (pauseBtn) {
      pauseBtn.disabled = !active;
      pauseBtn.title = s === "PAUSED" ? "Resume meeting" : "Pause meeting";
    }
    if (pauseIcon) {
      pauseIcon.innerHTML = s === "PAUSED"
        ? `<path d="M6 4.5l10 5.5-10 5.5z"/>`
        : `<rect x="5" y="4" width="3.5" height="12" rx="1"/><rect x="11.5" y="4" width="3.5" height="12" rx="1"/>`;
    }
    if (stopBtn) stopBtn.disabled = !active;
  }

  function renderCaption() {
    const wrap = document.getElementById("ovCaption");
    if (!wrap) return;
    wrap.textContent = "";
    const seg = state.lastSegment;
    if (!seg) {
      const span = document.createElement("span");
      span.className = "ov-caption-text";
      span.textContent = state.sessionState === "RECORDING"
        ? "Listening…"
        : state.sessionState === "PAUSED"
          ? "Paused"
          : state.sessionState === "FINALIZING"
            ? "Finalizing minutes…"
            : "Ready to record";
      wrap.appendChild(span);
      return;
    }

    const kind = normKind(seg.kind);
    const badge = document.createElement("span");
    const isYou = String(seg.speaker || "").toLowerCase() === "you";
    badge.className = `ov-speaker ${kind === "BOOKMARK" ? "bookmark" : (isYou ? "you" : "others")}`;
    badge.textContent = kind === "BOOKMARK" ? "Bookmark" : (seg.speaker || "Others");

    const text = document.createElement("span");
    text.className = "ov-caption-text";
    text.textContent = seg.text || (kind === "BOOKMARK" ? "Bookmarked moment" : "");

    wrap.appendChild(badge);
    wrap.appendChild(text);
  }

  function setExpanded(next, isManual = false) {
    state.expanded = Boolean(next);
    if (isManual && !state.expanded) state.userCollapsed = true;
    if (isManual && state.expanded) state.userCollapsed = false;
    const btn = document.getElementById("ovExpandBtn");
    const drawer = document.getElementById("ovDrawer");
    const dot = document.getElementById("ovUpdateDot");
    if (btn) {
      btn.classList.toggle("expanded", state.expanded);
      btn.setAttribute("aria-expanded", state.expanded ? "true" : "false");
    }
    if (drawer) drawer.classList.toggle("hidden", !state.expanded);
    if (state.expanded && dot) dot.classList.add("hidden");
    callApi("set_overlay_expanded", state.expanded);
  }

  function renderBullets() {
    const list = document.getElementById("ovBullets");
    if (!list) return;
    list.textContent = "";
    const top = state.bullets.slice(0, 3);
    const actions = state.actionItems.slice(0, 2);
    if (!top.length && !actions.length) {
      const li = document.createElement("li");
      li.className = "ov-empty";
      li.textContent = "Live summary appears here automatically while recording.";
      list.appendChild(li);
      return;
    }
    for (const item of top) {
      const li = document.createElement("li");
      li.textContent = typeof item === "string" ? item : (item && item.text ? item.text : "");
      list.appendChild(li);
    }
    for (const act of actions) {
      const li = document.createElement("li");
      li.className = "ov-action-item";
      li.textContent = `Action: ${typeof act === "string" ? act : (act && act.text ? act.text : "")}`;
      list.appendChild(li);
    }
  }

  function renderStealth() {
    const btn = document.getElementById("ovStealthBtn");
    if (!btn) return;
    btn.classList.toggle("active", state.stealth);
    btn.setAttribute("aria-pressed", state.stealth ? "true" : "false");
    btn.title = state.stealth
      ? "Hidden from screen share (WDA_EXCLUDEFROMCAPTURE)"
      : (state.stealthSupported ? "Hide overlay from screen share" : "Screen-share stealth unsupported on this system");
  }

  function startTimerLoop() {
    if (state.timerId) window.clearInterval(state.timerId);
    state.lastTick = Date.now();
    state.timerId = window.setInterval(() => {
      if (state.sessionState === "RECORDING") {
        const now = Date.now();
        state.elapsedS += (now - state.lastTick) / 1000;
        state.lastTick = now;
        const el = document.getElementById("ovTimer");
        if (el) el.textContent = fmtTimer(state.elapsedS);
      } else {
        state.lastTick = Date.now();
      }
    }, 500);
  }

  function handleEvent(evt) {
    if (!evt || typeof evt !== "object") return;
    if (!state.booted) {
      state.pendingEvents.push(evt);
      return;
    }
    switch (evt.type) {
      case "session_state":
        state.sessionState = normState(evt.state);
        if (typeof evt.elapsed_s === "number") state.elapsedS = evt.elapsed_s;
        if (state.sessionState === "IDLE") state.lastSegment = null;
        renderSession();
        renderCaption();
        break;
      case "transcript_segment":
        if (evt.segment && normKind(evt.segment.kind) !== "BOOKMARK") {
          state.lastSegment = evt.segment;
          renderCaption();
        } else if (evt.segment) {
          showToast("Bookmarked moment", "ok", 1400);
        }
        break;
      case "live_summary":
        state.bullets = evt.summary && Array.isArray(evt.summary.bullets) ? evt.summary.bullets : [];
        state.actionItems = evt.summary && Array.isArray(evt.summary.action_items) ? evt.summary.action_items : [];
        renderBullets();
        if ((state.bullets.length || state.actionItems.length) && !state.expanded) {
          if (!state.userCollapsed) {
            setExpanded(true, false);
          } else {
            const dot = document.getElementById("ovUpdateDot");
            if (dot) dot.classList.remove("hidden");
          }
        }
        break;
      case "meeting_finalized":
        state.sessionState = "IDLE";
        state.elapsedS = 0;
        state.lastSegment = null;
        state.bullets = [];
        state.actionItems = [];
        state.userCollapsed = false;
        setExpanded(false, false);
        renderSession();
        renderCaption();
        renderBullets();
        showToast("Minutes finalized", "ok", 2200);
        break;
      case "meeting_error":
        showToast(evt.message || "Meeting error", "err", 3200);
        break;
      case "overlay_state":
        if (typeof evt.stealth === "boolean") {
          state.stealth = evt.stealth;
          renderStealth();
        }
        break;
      case "audio_levels":
      case "model_pull_progress":
      case "navigate":
      case "chat_chunk":
        break;
      default:
        break;
    }
  }

  window.meetnotesOnEvent = handleEvent;

  // Coalesce high-frequency pointermove deltas to one move_overlay_by IPC per animation frame.
  function setupDrag() {
    const handle = document.getElementById("overlayDrag");
    if (!handle) return;
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    let accX = 0;
    let accY = 0;
    let rafId = null;

    const flush = () => {
      rafId = null;
      const dx = Math.round(accX);
      const dy = Math.round(accY);
      if (dx === 0 && dy === 0) return;
      accX -= dx;
      accY -= dy;
      callApi("move_overlay_by", dx, dy);
    };

    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      dragging = true;
      lastX = e.screenX;
      lastY = e.screenY;
      accX = 0;
      accY = 0;
      handle.setPointerCapture(e.pointerId);
    });

    handle.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      accX += e.screenX - lastX;
      accY += e.screenY - lastY;
      lastX = e.screenX;
      lastY = e.screenY;
      if (!rafId) rafId = window.requestAnimationFrame(flush);
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      try {
        handle.releasePointerCapture(e.pointerId);
      } catch (_) {}
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
      flush();
    };
    handle.addEventListener("pointerup", endDrag);
    handle.addEventListener("pointercancel", endDrag);
  }

  async function bootstrap() {
    if (state.booted) return;
    const res = await callApi("get_state");
    if (res.ok) {
      state.sessionState = normState(res.session_state);
      state.stealthSupported = res.overlay_stealth_supported !== false;
      state.stealth = Boolean(res.settings && res.settings.overlay_stealth);
      if (res.live_summary && Array.isArray(res.live_summary.bullets)) {
        state.bullets = res.live_summary.bullets;
      }
    } else {
      showToast(res.error || "Overlay init error", "err", 2600);
    }

    state.booted = true;
    const queued = state.pendingEvents.splice(0);
    for (const evt of queued) handleEvent(evt);

    renderSession();
    renderCaption();
    renderBullets();
    renderStealth();
    startTimerLoop();
  }

  document.addEventListener("DOMContentLoaded", () => {
    setupDrag();

    document.getElementById("ovExpandBtn").addEventListener("click", () => {
      setExpanded(!state.expanded, true);
    });

    document.getElementById("ovBookmarkBtn").addEventListener("click", async () => {
      const res = await callApi("add_bookmark", "");
      if (res.ok) {
        showToast("Bookmarked moment", "ok", 1400);
      } else {
        showToast(res.error || "Bookmark failed", "err", 2200);
      }
    });

    document.getElementById("ovStealthBtn").addEventListener("click", async () => {
      const next = !state.stealth;
      const res = await callApi("set_overlay_stealth", next);
      if (!res.ok) {
        showToast(res.error || "Stealth unsupported", "err", 3000);
        return;
      }
      state.stealth = Boolean(res.active);
      renderStealth();
      showToast(state.stealth ? "Hidden from screen share" : "Visible in screen share", "ok", 2000);
    });

    document.getElementById("ovPauseBtn").addEventListener("click", async () => {
      if (state.sessionState === "RECORDING") {
        const res = await callApi("pause_meeting");
        if (!res.ok) return showToast(res.error || "Pause failed", "err");
        state.sessionState = normState(res.session_state || "PAUSED");
      } else if (state.sessionState === "PAUSED") {
        const res = await callApi("resume_meeting");
        if (!res.ok) return showToast(res.error || "Resume failed", "err");
        state.sessionState = normState(res.session_state || "RECORDING");
      }
      renderSession();
      renderCaption();
    });

    document.getElementById("ovStopBtn").addEventListener("click", async () => {
      const res = await callApi("stop_meeting");
      if (!res.ok) return showToast(res.error || "Stop failed", "err");
      state.sessionState = normState(res.session_state || "FINALIZING");
      renderSession();
      renderCaption();
      showToast("Finalizing…", "", 2000);
    });

    document.getElementById("ovOpenBtn").addEventListener("click", () => {
      callApi("show_main_window");
    });

    document.getElementById("ovCloseBtn").addEventListener("click", () => {
      callApi("toggle_overlay", false);
    });

    if (getApi()) {
      bootstrap();
    } else {
      window.addEventListener("pywebviewready", bootstrap, { once: true });
    }
  });
})();
