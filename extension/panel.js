// Runs inside chrome-extension:// panel.html using MJPEG stream + WS events + chrome.runtime Port.
// Never accepts untrusted window.parent postMessage events.
(() => {
  const RESULT_TIMEOUT_MS = 60000;
  const params = new URLSearchParams(location.search);
  const ON_SALES_PAGE = params.get("onSales") === "1";

  const state = {
    expanded: false,
    big: false,
    showSnap: false,
    latest: null,
    pendingAutoFill: null,
    fillerReady: false,
    warehouses: [],
    parties: [],
    products: [],
    busy: false,
    statusPollTimer: null,
    statusPollActive: false,
    frameTimer: null,
    frameLoading: false,
    qrDataUrl: "",
    qrLoading: false,
    phoneConnected: false,
    phoneUrl: "",
    port: null,
  };

  const $ = (id) => document.getElementById(id);
  const el = {
    preview: $("preview"), snap: $("snap"), status: $("status"), staleWarn: $("staleWarn"),
    qrBox: $("qrBox"), qr: $("qr"), url: $("url"), capture: $("capture"), appendPage: $("appendPage"),
    fillRow: $("fillRow"), wh: $("wh"), fill: $("fill"), auto: $("auto"),
    result: $("result"), log: $("log"), photoBtn: $("photoBtn"), accurateBtn: $("accurateBtn"),
    bigBtn: $("bigBtn"), closeBtn: $("closeBtn"),
  };
  let apiRequestCounter = 0;
  const pendingApiRequests = new Map();

  const escapeHtml = (s) => String(s ?? "").replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const setStatus = (text, cls = "") => { el.status.textContent = text; el.status.className = `st ${cls}`; };
  const addLog = (text, cls = "") => {
    const div = document.createElement("div");
    div.className = `small ${cls}`.trim();
    div.textContent = text;
    el.log.appendChild(div);
  };

  function postTab(msg) {
    try { state.port?.postMessage(msg); } catch (_) {}
  }

  function requestApi(path, opts = {}, responseType = "text") {
    return new Promise((resolve, reject) => {
      const requestId = String(++apiRequestCounter);
      const timeout = setTimeout(() => {
        pendingApiRequests.delete(requestId);
        reject(new Error("Local scanner request timed out"));
      }, 15000);
      pendingApiRequests.set(requestId, { resolve, reject, timeout });
      postTab({
        type: "axtron-api-request",
        requestId,
        path,
        method: opts.method || "GET",
        headers: opts.headers || {},
        body: opts.body,
        responseType,
      });
    });
  }

  async function apiJson(path, opts = {}) {
    const headers = { "X-Requested-With": "AxtronExtension", ...(opts.headers || {}) };
    const response = await requestApi(path, {
      method: opts.method || "GET",
      headers,
      body: opts.body,
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    try {
      return JSON.parse(response.body);
    } catch (_) {
      throw new Error("Invalid response from local scanner");
    }
  }

  async function apiImage(path) {
    const response = await requestApi(path, {}, "base64");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return `data:${response.contentType};base64,${response.body}`;
  }

  async function refreshFrame() {
    if (!state.expanded || state.frameLoading) return;
    state.frameLoading = true;
    let nextDelay = 180;
    try {
      const src = await apiImage("/api/frame.jpg");
      if (state.expanded) el.preview.src = src;
    } catch (_) {
      nextDelay = 1200;
    } finally {
      state.frameLoading = false;
      if (state.expanded) {
        state.frameTimer = setTimeout(() => {
          state.frameTimer = null;
          refreshFrame();
        }, nextDelay);
      }
    }
  }

  function updateStream(active) {
    if (active) {
      if (!state.frameLoading && !state.frameTimer) refreshFrame();
      return;
    }
    if (state.frameTimer) clearTimeout(state.frameTimer);
    state.frameTimer = null;
    el.preview.removeAttribute("src");
  }

  function renderStatus(phoneConnected, phoneUrl) {
    state.phoneConnected = Boolean(phoneConnected);
    if (phoneUrl) state.phoneUrl = phoneUrl;
    el.fillRow.hidden = !state.fillerReady;
    el.staleWarn.hidden = !ON_SALES_PAGE || state.fillerReady;
    if (state.phoneConnected) {
      if (!state.busy) setStatus("Phone connected. Position bill, press Alt+Enter.", "good");
      el.qrBox.hidden = true;
    } else {
      setStatus("Phone not connected. Scan QR with camera app:", "warn");
      el.qrBox.hidden = false;
      el.url.textContent = state.phoneUrl || "";
      if (state.qrDataUrl) {
        el.qr.src = state.qrDataUrl;
      } else if (!state.qrLoading) {
        state.qrLoading = true;
        apiImage("/api/qr.png").then((src) => {
          state.qrDataUrl = src;
          if (!state.phoneConnected) el.qr.src = src;
        }).catch(() => {}).finally(() => {
          state.qrLoading = false;
        });
      }
    }
  }

  function connectEvents() {
    if (!state.expanded || state.statusPollActive) return;
    if (state.statusPollTimer) clearTimeout(state.statusPollTimer);
    state.statusPollTimer = null;
    refreshStatus();
  }

  async function refreshStatus() {
    if (!state.expanded || state.statusPollActive) return;
    state.statusPollActive = true;
    try {
      const st = await apiJson("/api/status");
      renderStatus(st.phone_connected, st.phone_hint);
      const lt = await apiJson("/api/latest");
      if (!state.busy && lt?.seq && lt.seq !== state.latest?.seq) {
        await showResult(lt, false);
      }
    } catch (_) {
      setStatus("Scanner is not running on this PC. Start start_scanner.bat", "bad");
    } finally {
      state.statusPollActive = false;
      if (state.expanded) {
        state.statusPollTimer = setTimeout(() => {
          state.statusPollTimer = null;
          refreshStatus();
        }, 1000);
      }
    }
  }

  async function capture(append = false) {
    if (state.busy) return;
    state.busy = true;
    el.capture.disabled = true;
    el.appendPage.disabled = true;
    el.log.innerHTML = "";
    const prevSeq = state.latest?.seq || 0;
    try {
      await apiJson(`/api/trigger${append ? "?mode=append" : ""}`, { method: "POST" });
      setStatus("Photo requested — waiting for Gemini...", "warn");
      const deadline = Date.now() + RESULT_TIMEOUT_MS;
      while (state.busy && Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 400));
        if (!state.busy) return;
        const res = await apiJson("/api/latest");
        if (state.busy && (res?.seq || 0) > prevSeq && (res?.seq || 0) > (state.latest?.seq || 0)) {
          state.busy = false;
          await showResult(res, true);
          return;
        }
      }
      if (state.busy) setStatus("Timed out. Keep phone camera page open.", "bad");
    } catch (err) {
      setStatus("Capture failed: " + err.message, "bad");
    } finally {
      state.busy = false;
      el.capture.disabled = false;
      el.appendPage.disabled = false;
    }
  }

  function buildPicker(kind, raw, sizeSpec, match, fullCatalog) {
    const sel = document.createElement("select");
    sel.className = "pick";
    const ph = document.createElement("option");
    ph.value = "";
    ph.textContent = match?.code ? `Matched: ${match.label}` : "-- Pick SKU (saves alias) --";
    sel.appendChild(ph);

    const seen = new Set();
    for (const c of match?.candidates || []) {
      if (!c.code || seen.has(c.code)) continue;
      seen.add(c.code);
      const o = document.createElement("option");
      o.value = c.code;
      o.textContent = `${c.label} (${Math.round((c.score || 0) * 100)}%)`;
      if (match?.code === c.code) o.selected = true;
      sel.appendChild(o);
    }

    let loadedAll = false;
    const loadAll = () => {
      if (loadedAll || !fullCatalog.length) return;
      loadedAll = true;
      const grp = document.createElement("optgroup");
      grp.label = `All (${fullCatalog.length})`;
      for (const entry of fullCatalog) {
        if (seen.has(entry.code)) continue;
        const o = document.createElement("option");
        o.value = entry.code;
        o.textContent = entry.label;
        grp.appendChild(o);
      }
      sel.appendChild(grp);
    };
    if (kind === "party" || !(match?.candidates || []).length) loadAll();
    else sel.addEventListener("focus", loadAll, { once: true });

    sel.addEventListener("change", async () => {
      if (!sel.value || !raw) return;
      try {
        const updated = await apiJson("/api/alias", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind, raw, size_sig: sizeSpec || "", code: sel.value }),
        });
        await showResult(updated, false);
        addLog(
          updated.alias_saved
            ? `Alias saved: ${raw} -> ${sel.value}`
            : `Note: ${updated.alias_reason || "applied for review"}`,
          updated.alias_saved ? "good" : "warn",
        );
      } catch (err) {
        addLog("Alias error: " + err.message, "bad");
      }
    });
    return sel;
  }

  async function showResult(res, allowAutoFill) {
    if (state.pendingAutoFill) {
      state.pendingAutoFill = state.pendingAutoFill.seq === res.seq ? res : null;
    }
    state.latest = res;
    if (res.seq) {
      apiImage(`/api/capture.jpg?s=${Number(res.seq)}`).then((src) => {
        if (state.latest?.seq === res.seq) {
          el.snap.src = src;
          el.snap.style.display = state.showSnap ? "block" : "none";
        }
      }).catch(() => {});
    }
    if (res.error) {
      state.pendingAutoFill = null;
      setStatus(`Gemini error: ${res.error}`, "bad");
      return;
    }
    const bill = res.bill || {};
    const warnings = (res.warnings || []).map((w) => `<li class="warn">${escapeHtml(w)}</li>`).join("");
    const coParts = [bill.contact_name, bill.phone].filter(Boolean).map(escapeHtml).join(" | ");
    el.result.innerHTML =
      `<div class="st"><b>Bill ${escapeHtml(bill.serial_no || "")}</b> | ${escapeHtml(bill.date || "no date")}` +
      ` | ${escapeHtml(bill.party || "no party")} | total ${escapeHtml(bill.total ?? "?")}</div>` +
      (coParts ? `<div class="small">${coParts}</div>` : "") +
      `<div id="partyPickBox"></div>` +
      `<ul>${warnings || '<li class="good">Arithmetic OK</li>'}</ul>` +
      `<table id="itemsTbl"><tr><th>Detail / SKU</th><th>Qty</th><th>Rate</th><th>Amt</th></tr></table>`;

    const partyBox = $("partyPickBox");
    if (bill.party || bill.phone) {
      const pm = bill.party_match || {};
      const badge = document.createElement("span");
      badge.className = pm.code ? "good small" : "warn small";
      badge.textContent = pm.code ? `Party -> ${pm.label} ` : `Unmatched party: "${bill.party || ""}" `;
      partyBox.appendChild(badge);
      partyBox.appendChild(buildPicker("party", bill.party || bill.phone, "", pm, state.parties));
    }

    const tbl = $("itemsTbl");
    for (const item of bill.items || []) {
      const tr = document.createElement("tr");
      const m = item.match || {};
      const tdName = document.createElement("td");
      tdName.innerHTML =
        `<div>${escapeHtml(item.name)}${item.size_spec ? ` <b>[${escapeHtml(item.size_spec)}]</b>` : ""}` +
        `${item.english_name ? ` <span class="small">(${escapeHtml(item.english_name)})</span>` : ""}</div>`;
      tdName.appendChild(buildPicker("product", item.name, item.size_spec || "", m, state.products));
      if (m.ambiguous_size && !m.code) {
        const am = document.createElement("div");
        am.className = "warn small";
        am.textContent = "Size missing — choose SKU";
        tdName.appendChild(am);
      }
      if (m.price_warning) {
        const pw = document.createElement("div");
        pw.className = "bad small";
        pw.textContent = m.price_warning;
        tdName.appendChild(pw);
      }

      const tdQty = document.createElement("td");
      const tdRate = document.createElement("td");
      const rateText = item.rate != null ? item.rate : (item.effective_rate != null ? `~${item.effective_rate}` : "");
      tdRate.textContent = rateText;
      if (item.qty == null) {
        const qIn = document.createElement("input");
        qIn.type = "number";
        qIn.step = "any";
        qIn.style.cssText = "width:50px;font-size:11px;border:1px solid #b26a00;";
        if (item.qty_hint) qIn.value = item.qty_hint.suggested_qty;
        qIn.addEventListener("input", () => {
          const n = parseFloat(qIn.value);
          item.qty = n > 0 ? n : null;
          if (n > 0 && item.amount > 0) {
            item.effective_rate = +(item.amount / n).toFixed(2);
            tdRate.textContent = `~${item.effective_rate}`;
          } else {
            item.effective_rate = item.rate ?? null;
            tdRate.textContent = item.rate != null ? String(item.rate) : "";
          }
        });
        tdQty.appendChild(qIn);
      } else {
        tdQty.textContent = item.qty;
      }
      const tdAmt = document.createElement("td");
      tdAmt.textContent = item.amount ?? "";
      tr.append(tdName, tdQty, tdRate, tdAmt);
      tbl.appendChild(tr);
    }

    for (const f of bill.freight_charges || []) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td colspan="3"><i>Freight: ${escapeHtml(f.label)}</i></td><td><i>${escapeHtml(f.amount ?? "")}</i></td>`;
      tbl.appendChild(tr);
    }
    if (bill.previous_balance != null) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td colspan="3"><i>Previous (${escapeHtml(bill.previous_ref || "")})</i></td><td><i>${escapeHtml(bill.previous_balance)}</i></td>`;
      tbl.appendChild(tr);
    }
    if (bill.cash_received != null) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td colspan="3"><i>Cash Received</i></td><td><i>${escapeHtml(bill.cash_received)}</i></td>`;
      tbl.appendChild(tr);
    }

    setStatus("Bill ready. Review and check form.", "good");
    if (allowAutoFill && el.auto.checked) state.pendingAutoFill = res;
    tryPendingAutoFill();
  }

  function tryPendingAutoFill() {
    if (!state.pendingAutoFill || !state.fillerReady || !el.auto.checked) return;
    if (state.latest !== state.pendingAutoFill) {
      state.pendingAutoFill = null;
      return;
    }
    state.pendingAutoFill = null;
    fillForm();
  }

  function fillForm() {
    if (!state.latest?.bill) return addLog("Scan a bill first.", "warn");
    if (!state.fillerReady) return addLog("Refresh Sales Voucher tab (F5) first.", "warn");
    state.pendingAutoFill = null;
    chrome.storage?.local.set({ axtronWarehouse: el.wh.value });
    el.log.innerHTML = "";
    postTab({ type: "axtron-relay-fill", bill: state.latest.bill, warehouse: el.wh.value });
  }

  el.capture.onclick = () => capture(false);
  el.appendPage.onclick = () => capture(true);
  el.fill.onclick = fillForm;
  el.auto.addEventListener("change", () => {
    if (!el.auto.checked) state.pendingAutoFill = null;
    else tryPendingAutoFill();
  });
  window.addEventListener("keydown", (event) => {
    if (event.altKey && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      capture(false);
    }
  }, true);
  el.closeBtn.onclick = () => postTab({ type: "axtron-panel-toggle", expanded: false });
  el.bigBtn.onclick = () => {
    state.big = !state.big;
    el.bigBtn.textContent = state.big ? "Slim" : "Wide";
    postTab({ type: "axtron-panel-resize", big: state.big });
  };
  el.photoBtn.onclick = () => {
    state.showSnap = !state.showSnap;
    el.snap.style.display = state.showSnap && state.latest?.seq ? "block" : "none";
  };
  el.snap.onclick = () => el.snap.classList.toggle("zoom");
  el.accurateBtn.onclick = async () => {
    if (!state.latest?.seq || state.busy) return addLog(state.busy ? "Busy..." : "Capture a photo first.", "warn");
    state.busy = true;
    el.capture.disabled = true;
    el.appendPage.disabled = true;
    setStatus("Re-reading with clearer model...", "warn");
    try {
      const res = await apiJson("/api/reextract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ accuracy: "accurate" }),
      });
      if ((res?.seq || 0) > (state.latest?.seq || 0)) {
        state.busy = false;
        await showResult(res, el.auto.checked);
      }
    } catch (err) {
      setStatus("Re-read failed: " + err.message, "bad");
    } finally {
      state.busy = false;
      el.capture.disabled = false;
      el.appendPage.disabled = false;
    }
  };

  function connectPort() {
    try {
      const p = chrome.runtime.connect({ name: "panel" });
      state.port = p;
      p.onMessage.addListener(async (data) => {
        if (!data) return;
        if (data.type === "axtron-api-response") {
          const pending = pendingApiRequests.get(data.requestId);
          if (!pending) return;
          clearTimeout(pending.timeout);
          pendingApiRequests.delete(data.requestId);
          if (data.error) pending.reject(new Error(data.error));
          else pending.resolve(data);
        } else if (data.type === "axtron-expanded") {
          state.expanded = Boolean(data.expanded);
          updateStream(state.expanded);
          if (state.expanded) connectEvents();
        } else if (data.type === "axtron-cmd-capture") {
          capture(false);
        } else if (data.type === "axtron-filler-ready") {
          state.fillerReady = true;
          state.warehouses = (data.warehouses || []).filter((w) => w.value);
          if (data.parties?.length) state.parties = data.parties;
          if (data.products?.length) state.products = data.products;
          el.wh.innerHTML = "";
          for (const w of state.warehouses) {
            const opt = document.createElement("option");
            opt.value = w.value;
            opt.textContent = w.label;
            el.wh.appendChild(opt);
          }
          chrome.storage?.local.get("axtronWarehouse", (s) => {
            const valid = state.warehouses.some((w) => w.value === s?.axtronWarehouse);
            if (valid) el.wh.value = s.axtronWarehouse;
            else if (state.warehouses.some((w) => w.value === "4")) el.wh.value = "4";
            else if (state.warehouses.length) el.wh.value = state.warehouses[0].value;
          });
          if (state.products.length) {
            try {
              const st = await apiJson("/api/status");
              if ((st.catalog_counts?.products || 0) === 0) {
                await apiJson("/api/catalog", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ parties: state.parties, products: state.products }),
                });
              }
            } catch (_) {}
          }
          renderStatus(state.phoneConnected, state.phoneUrl);
          tryPendingAutoFill();
        } else if (data.type === "axtron-log") {
          addLog(data.text, data.cls || "");
        } else if (data.type === "axtron-fill-done" && data.summary) {
          const s = data.summary;
          if (s.bill_total > 0 && Math.abs((s.bill_total || 0) - (s.form_total || 0)) > 1) {
            addLog(`Total mismatch: Bill ${s.bill_total} vs Form ${s.form_total}`, "bad");
          } else if (s.bill_total > 0 && s.added > 0) {
            addLog(`Total matched: Rs. ${s.form_total}`, "good");
          }
          apiJson("/api/fill_report", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data.summary),
          }).catch(() => {});
        } else if (data.type === "axtron-inline-alias" && data.raw && data.code) {
          try {
            const res = await apiJson("/api/alias", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                kind: "product",
                raw: data.raw,
                size_sig: data.size_sig || "",
                code: data.code,
              }),
            });
            addLog(
              res.alias_saved ? `Alias saved: ${data.raw} -> ${data.code}` : `Note: ${res.alias_reason || "applied"}`,
              res.alias_saved ? "good" : "warn",
            );
          } catch (_) {}
        }
      });
      p.onDisconnect.addListener(() => {
        if (state.port === p) state.port = null;
        for (const pending of pendingApiRequests.values()) {
          clearTimeout(pending.timeout);
          pending.reject(new Error("Scanner panel connection closed"));
        }
        pendingApiRequests.clear();
      });
    } catch (_) {}
  }
  connectPort();
})();
