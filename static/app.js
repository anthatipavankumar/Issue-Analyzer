"use strict";
/* Issue Analyzer UI. Provider/user text is only ever written with textContent. */
(function () {
  const $ = (id) => document.getElementById(id);
  let maxUploadMiB = null;
  const EXTS = ["txt", "csv", "xlsx", "pdf", "png", "jpg", "jpeg"];
  const SOURCE_LABEL = { text: "Pasted text", txt: "Text file", csv: "CSV", xlsx: "Spreadsheet", pdf: "PDF", image: "Image" };
  const ERROR_TITLES = {
    too_large: "File too large", unsupported_type: "Unsupported file", type_mismatch: "File doesn't match its type",
    encrypted: "Protected PDF", corrupt: "Couldn't open the file", empty: "Nothing to analyze",
    unreadable: "Couldn't read the content", over_budget: "Source too large to process",
    quota_exhausted: "Gemini quota reached", network: "Connection problem", timeout: "Took too long",
    not_configured: "Setup needed", invalid_key: "API key problem", model_unavailable: "Model unavailable",
    bad_model_output: "Result couldn't be verified", incomplete_coverage: "Analysis incomplete",
    busy: "Already analyzing", save_failed: "Couldn't save to history", provider_unavailable: "Gemini is unavailable",
    provider_error: "Gemini couldn't process this", validation: "Check the input", forbidden: "Request blocked",
    rate_limited: "Please slow down", budget_exhausted: "Test budget used up", storage_unavailable: "Temporarily unavailable",
    history_unavailable: "History unavailable",
  };

  const state = { view: "input", mode: "text", file: null, analyzing: false, controller: null,
                  submissionId: null, result: null, configured: false, searchSeq: 0 };

  const els = {
    text: $("source-text"), fileInput: $("file-input"), drop: $("drop"), chip: $("file-chip"),
    analyze: $("analyze-btn"), progress: $("progress"), progressText: $("progress-text"),
    errorBox: $("error-box"), banner: $("setup-banner"),
  };

  /* ---------- helpers ---------- */
  const newId = () => (crypto.randomUUID ? crypto.randomUUID() :
    "id-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12));
  const fmtDate = (iso) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const fmtSize = (n) => n < 1024 * 1024 ? Math.max(1, Math.round(n / 1024)) + " KiB" : (n / 1048576).toFixed(1) + " MiB";
  const extOf = (name) => (name.split(".").pop() || "").toLowerCase();
  const hasDraft = () => (state.mode === "text" ? els.text.value.trim().length > 0 : !!state.file);

  function confirmDialog(title, text, okLabel) {
    const d = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-ok").textContent = okLabel;
    return new Promise((resolve) => {
      d.addEventListener("close", () => resolve(d.returnValue === "ok"), { once: true });
      d.returnValue = "cancel";
      d.showModal();
    });
  }

  /* ---------- views ---------- */
  function show(view, focus) {
    state.view = view;
    $("screen-input").hidden = view !== "input";
    $("screen-summary").hidden = view !== "summary";
    $("screen-history").hidden = view !== "history";
    $("nav-analyze").setAttribute("aria-current", view === "history" ? "false" : "page");
    $("nav-history").setAttribute("aria-current", view === "history" ? "page" : "false");
    if (focus) {
      const h = view === "input" ? $("h-input") : view === "summary" ? $("h-summary") : $("h-history");
      h.tabIndex = -1; h.focus({ preventScroll: false });
    }
  }
  const analyzeHome = () => (state.result ? "summary" : "input");

  function setGlance(id, values) {
    const dd = $(id);
    dd.textContent = "";
    dd.classList.toggle("missing", values.length === 0);
    if (values.length === 0) { dd.textContent = "Not provided"; return; }
    for (const v of values) {
      const s = document.createElement("span");
      s.className = "prod"; s.textContent = v;  // textContent only
      dd.appendChild(s);
    }
  }
  function renderGlance(g) {
    const box = $("glance");
    // Records saved before this feature have no glance data: hide the panel, never invent values.
    if (!g || typeof g !== "object") { box.hidden = true; return; }
    const one = (v) => (typeof v === "string" && v.trim() ? [v.trim()] : []);
    setGlance("g-customer", one(g.customer));
    setGlance("g-product", Array.isArray(g.products) ? g.products.filter((p) => typeof p === "string" && p.trim()) : []);
    setGlance("g-issue", one(g.issue));
    box.hidden = false;
  }

  function renderSummary(a) {
    renderGlance(a.glance);
    $("summary-text").textContent = a.narrative;
    $("summary-meta").textContent = (SOURCE_LABEL[a.source_type] || "Source") + " · " + fmtDate(a.created_at);
  }

  /* ---------- errors & progress ---------- */
  function showError(code, message) {
    $("error-title").textContent = ERROR_TITLES[code] || "Something went wrong";
    $("error-text").textContent = message + " Your input has been kept.";
    els.errorBox.hidden = false;
  }
  const clearError = () => { els.errorBox.hidden = true; };

  function lock(on) {
    state.analyzing = on;
    els.analyze.disabled = on || !state.configured;
    els.text.readOnly = on;
    $("mode-text").disabled = on; $("mode-file").disabled = on;
    $("choose-file").disabled = on; $("remove-file").disabled = on;
    els.progress.hidden = !on;
    els.analyze.textContent = on ? "Analyzing…" : "Analyze";
    if (on) els.progressText.textContent = "Starting.";
  }

  /* ---------- mode & file ---------- */
  function applyMode(m) {
    state.mode = m;
    $("mode-text").setAttribute("aria-checked", String(m === "text"));
    $("mode-file").setAttribute("aria-checked", String(m === "file"));
    $("pane-text").hidden = m !== "text";
    $("pane-file").hidden = m !== "file";
    clearError();
  }
  function setFile(f) {
    state.file = f; state.submissionId = null;
    els.chip.hidden = !f; els.drop.hidden = !!f;
    if (f) { $("file-name").textContent = f.name; $("file-size").textContent = fmtSize(f.size); }
  }
  async function switchMode(m) {
    if (m === state.mode || state.analyzing) return;
    if (hasDraft()) {
      const what = state.mode === "text" ? "the text you typed" : "the file you chose";
      const ok = await confirmDialog("Switch source?", `Switching will discard ${what}. Only one source is analyzed at a time.`, "Discard and switch");
      if (!ok) { $(state.mode === "text" ? "mode-text" : "mode-file").focus(); return; }
    }
    els.text.value = ""; setFile(null); state.submissionId = null;
    applyMode(m);
    (m === "text" ? els.text : $("choose-file")).focus();
  }
  function validateFile(f) {
    const ext = extOf(f.name);
    if (ext === "xls") return ["unsupported_type", "Legacy .xls files are not supported. Save the workbook as .xlsx and try again."];
    if (!EXTS.includes(ext)) return ["unsupported_type", "Use a TXT, PDF, PNG, JPG, CSV or XLSX file."];
    if (f.size === 0) return ["empty", "The file is empty."];
    if (maxUploadMiB === null) return ["validation", "The upload limit is still loading. Please try again shortly."];
    if (f.size > maxUploadMiB * 1048576) return ["too_large", `The file is ${fmtSize(f.size)}; the limit is ${maxUploadMiB} MiB.`];
    return null;
  }
  async function takeFile(f) {
    if (!f || state.analyzing) return;
    clearError();
    const bad = validateFile(f);
    if (bad) { $("error-title").textContent = ERROR_TITLES[bad[0]]; $("error-text").textContent = bad[1]; els.errorBox.hidden = false; return; }
    if (state.file) {
      const ok = await confirmDialog("Replace the file?", "A file is already selected. Replace it with the new one?", "Replace file");
      if (!ok) return;
    }
    setFile(f);
  }

  /* ---------- analyze ---------- */
  async function analyze() {
    if (state.analyzing || !state.configured) return;
    clearError();
    if (!hasDraft()) {
      showError("empty", state.mode === "text" ? "Paste or type a conversation first." : "Choose a file first.");
      $("error-text").textContent = state.mode === "text" ? "Paste or type a conversation first." : "Choose a file first.";
      return;
    }
    if (!state.submissionId) state.submissionId = newId();
    const isFile = state.mode === "file";
    let url = `/api/analyze?submission_id=${encodeURIComponent(state.submissionId)}&kind=${isFile ? "file" : "text"}`;
    let body;
    if (isFile) { url += `&ext=${encodeURIComponent(extOf(state.file.name))}`; body = state.file; }
    else body = new Blob([els.text.value], { type: "text/plain; charset=utf-8" });

    state.controller = new AbortController();
    lock(true);
    try {
      const resp = await fetch(url, { method: "POST", body, signal: state.controller.signal,
        headers: { "Content-Type": isFile ? "application/octet-stream" : "text/plain; charset=utf-8" } });
      if (!resp.ok) {
        const j = await resp.json().catch(() => null);
        const e = (j && j.error) || {};
        throw Object.assign(new Error(e.message || "The request failed."), { code: e.code });
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "", result = null;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
          if (!line) continue;
          const ev = JSON.parse(line);
          if (ev.type === "stage") els.progressText.textContent = ev.text;
          else if (ev.type === "result") result = ev;
          else if (ev.type === "error") throw Object.assign(new Error(ev.error.message), { code: ev.error.code });
        }
      }
      if (!result || !result.saved) throw Object.assign(new Error("The connection ended before the analysis finished."), { code: "network" });
      state.result = result.analysis;
      renderSummary(state.result);
      els.text.value = ""; setFile(null); state.submissionId = null;
      lock(false);
      if (state.view === "input") show("summary", true);
    } catch (e) {
      lock(false);
      if (e.name === "AbortError") {
        $("error-title").textContent = "Analysis cancelled";
        $("error-text").textContent = "Nothing was saved. Your input has been kept.";
        els.errorBox.hidden = false;
      } else if (e instanceof TypeError) {
        showError("network", "Could not reach the app. Make sure it is still running, then try again.");
      } else {
        showError(e.code, e.message);
      }
    } finally {
      state.controller = null;
    }
  }

  /* ---------- history ---------- */
  async function loadHistory() {
    const seq = ++state.searchSeq;
    const q = $("search").value.trim();
    const err = $("history-error");
    try {
      const r = await fetch("/api/history?limit=100&q=" + encodeURIComponent(q));
      if (!r.ok) throw new Error();
      const { items } = await r.json();
      if (seq !== state.searchSeq) return;
      err.hidden = true;
      const ul = $("history-list");
      ul.textContent = "";
      for (const it of items) {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button"; b.className = "item";
        const h = document.createElement("h2"); h.textContent = it.title;
        const m = document.createElement("p"); m.className = "meta";
        m.textContent = fmtDate(it.created_at) + " · " + (SOURCE_LABEL[it.source_type] || "Source");
        const p = document.createElement("p"); p.className = "prev"; p.textContent = it.preview;
        const c = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        c.setAttribute("viewBox", "0 0 24 24"); c.setAttribute("width", "22"); c.setAttribute("height", "22");
        c.setAttribute("class", "chev"); c.setAttribute("aria-hidden", "true");
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", "M9 5l7 7-7 7"); path.setAttribute("fill", "none"); path.setAttribute("stroke", "currentColor");
        path.setAttribute("stroke-width", "2.2"); path.setAttribute("stroke-linecap", "round"); path.setAttribute("stroke-linejoin", "round");
        c.appendChild(path);
        b.append(h, m, p, c);
        b.addEventListener("click", () => openSaved(it.id));
        li.appendChild(b); ul.appendChild(li);
      }
      const empty = $("history-empty");
      empty.hidden = items.length > 0;
      empty.textContent = q ? "No summaries match your search." : "No saved analyses yet. Completed analyses appear here.";
    } catch (e) {
      if (seq !== state.searchSeq) return;
      err.textContent = "History could not be loaded. Make sure the app is running and try again.";
      err.hidden = false;
    }
  }
  async function openSaved(id) {
    try {
      const r = await fetch("/api/history/" + id);
      if (!r.ok) throw new Error();
      state.result = await r.json();
      renderSummary(state.result);
      show("summary", true);
    } catch (e) {
      $("history-error").textContent = "That saved analysis could not be opened.";
      $("history-error").hidden = false;
    }
  }

  /* ---------- wiring ---------- */
  $("nav-analyze").addEventListener("click", () => show(analyzeHome(), true));
  $("nav-history").addEventListener("click", () => { show("history", true); loadHistory(); });
  $("mode-text").addEventListener("click", () => switchMode("text"));
  $("mode-file").addEventListener("click", () => switchMode("file"));
  $("choose-file").addEventListener("click", () => els.fileInput.click());
  els.fileInput.addEventListener("change", () => { takeFile(els.fileInput.files[0]); els.fileInput.value = ""; });
  $("remove-file").addEventListener("click", async () => {
    const ok = await confirmDialog("Remove the file?", "The selected file will be cleared.", "Remove file");
    if (ok) { setFile(null); clearError(); $("choose-file").focus(); }
  });
  ["dragenter", "dragover"].forEach((t) => els.drop.addEventListener(t, (e) => { e.preventDefault(); els.drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => els.drop.addEventListener(t, (e) => { e.preventDefault(); els.drop.classList.remove("over"); }));
  els.drop.addEventListener("drop", (e) => {
    if (e.dataTransfer.files.length > 1) { showError("validation", "Drop one file at a time."); return; }
    takeFile(e.dataTransfer.files[0]);
  });
  els.text.addEventListener("input", () => { state.submissionId = null; if (!els.errorBox.hidden) clearError(); });
  els.analyze.addEventListener("click", analyze);
  $("cancel-btn").addEventListener("click", () => { if (state.controller) state.controller.abort(); });
  $("new-analysis").addEventListener("click", () => {
    state.result = null; els.text.value = ""; setFile(null); state.submissionId = null;
    applyMode("text"); show("input", true); els.text.focus();
  });
  let t;
  $("search").addEventListener("input", () => { clearTimeout(t); t = setTimeout(loadHistory, 250); });
  window.addEventListener("beforeunload", (e) => {
    if (state.analyzing || hasDraft()) { e.preventDefault(); e.returnValue = ""; }
  });

  fetch("/api/health").then((r) => r.json()).then((h) => {
    const limit = h.limits && h.limits.max_upload_mib;
    if (!Number.isFinite(limit) || limit <= 0) throw new Error("Missing upload limit");
    maxUploadMiB = limit;
    $("upload-limit").textContent = `Up to ${maxUploadMiB} MiB per file`;
    state.configured = h.configured;
    els.analyze.disabled = !h.configured;
    if (h.public) {
      const days = h.retention_days || 7;
      $("public-notice").textContent =
        "Public test: please use synthetic (made-up) conversations only and avoid real customer or sensitive data. " +
        "Text you submit is sent to Google's Gemini API on its free tier, where Google may use it to improve its products and reviewers may read it. Saved analyses are private to this browser, " +
        "kept for " + days + " days, and may be lost if you clear your browser data.";
      $("public-notice").hidden = false;
      $("history-lede").textContent = "Your previous analyses from this browser.";
      $("history-foot").textContent = "History is tied to this browser and kept for " + days + " days. Clearing browser data removes access to it.";
    }
    if (!h.configured) {
      els.banner.textContent = h.problem + " History is still available.";
      els.banner.hidden = false;
      els.analyze.disabled = true;
    }
  }).catch(() => {
    els.banner.textContent = "Could not reach the app server.";
    els.banner.hidden = false;
  });
  show("input", false);
})();
