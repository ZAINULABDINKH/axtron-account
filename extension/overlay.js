// Floating launcher & closed Shadow DOM host communicating strictly over chrome.runtime Port.
(() => {
  if (window.top !== window || document.getElementById("axtron-scanner-host")) return;

  const PORTAL_ORIGIN = "https://awt.solexp4.com";
  const ON_SALES_PAGE =
    window.location.origin === PORTAL_ORIGIN && location.pathname.endsWith("/sales_invoice.php");
  const PANEL_URL = chrome.runtime.getURL(`panel.html?onSales=${ON_SALES_PAGE ? "1" : "0"}`);

  const state = { expanded: false, big: false, pendingFiller: null, port: null };

  const host = document.createElement("div");
  host.id = "axtron-scanner-host";
  host.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:2147483647;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `
    <style>
      *{box-sizing:border-box;font:12px/1.35 Segoe UI,Arial,sans-serif}
      .pill{background:#0a6cbf;color:#fff;border-radius:16px;padding:6px 14px;cursor:pointer;
            box-shadow:0 2px 8px #0004;user-select:none;font-weight:600}
      .wrap{border:2px solid #0a6cbf;border-radius:6px;overflow:hidden;
            box-shadow:0 4px 18px #0005;background:#fff;width:360px;height:78vh}
      .wrap.big{width:680px}
      iframe{width:100%;height:100%;border:0;display:block}
    </style>
    <div class="pill" id="pill">Axtron Scanner</div>
    <div class="wrap" id="wrap" hidden>
      <iframe id="frame" src="${PANEL_URL}"></iframe>
    </div>`;
  document.documentElement.appendChild(host);

  const pill = root.getElementById("pill");
  const wrap = root.getElementById("wrap");

  function connectPort() {
    try {
      const p = chrome.runtime.connect({ name: "overlay" });
      state.port = p;
      p.onMessage.addListener((data) => {
        if (!data) return;
        if (data.type === "axtron-panel-toggle") setExpanded(Boolean(data.expanded));
        else if (data.type === "axtron-panel-resize") {
          state.big = Boolean(data.big);
          render();
        } else if (data.type === "axtron-relay-fill" && ON_SALES_PAGE) {
          window.postMessage(
            { type: "axtron-fill", bill: data.bill, warehouse: data.warehouse },
            PORTAL_ORIGIN,
          );
        }
      });
      p.onDisconnect.addListener(() => {
        if (state.port === p) state.port = null;
      });
    } catch (_) {
      state.port = null;
    }
  }
  connectPort();

  function toPanel(msg) {
    if (!state.port) connectPort();
    try { state.port?.postMessage(msg); } catch (_) {}
  }

  function render() {
    pill.hidden = state.expanded;
    wrap.hidden = !state.expanded;
    wrap.classList.toggle("big", state.big);
  }

  function syncExpanded() {
    toPanel({ type: "axtron-expanded", expanded: state.expanded && document.visibilityState === "visible" });
  }

  function setExpanded(val) {
    state.expanded = Boolean(val);
    chrome.storage?.local.set({ axtronExpanded: state.expanded });
    render();
    syncExpanded();
  }

  document.addEventListener("visibilitychange", syncExpanded);

  pill.onclick = () => setExpanded(true);

  if (ON_SALES_PAGE) {
    window.addEventListener("message", (event) => {
      if (event.source !== window || event.origin !== PORTAL_ORIGIN) return;
      const data = event.data || {};
      if (
        data.type === "axtron-filler-ready" ||
        data.type === "axtron-log" ||
        data.type === "axtron-fill-done" ||
        data.type === "axtron-inline-alias"
      ) {
        if (data.type === "axtron-filler-ready") state.pendingFiller = data;
        toPanel(data);
      }
    });

    let pingCount = 0;
    const pingFiller = () => {
      if (state.pendingFiller || pingCount >= 5) return;
      pingCount += 1;
      window.postMessage({ type: "axtron-ping" }, PORTAL_ORIGIN);
      setTimeout(pingFiller, 450);
    };
    pingFiller();
  }

  window.addEventListener("keydown", (event) => {
    if (event.altKey && event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      if (!state.expanded) setExpanded(true);
      toPanel({ type: "axtron-cmd-capture" });
    }
  }, true);

  chrome.storage?.local.get("axtronExpanded", (s) => setExpanded(Boolean(s?.axtronExpanded)));
  chrome.storage?.onChanged.addListener((changes) => {
    if (changes.axtronExpanded && Boolean(changes.axtronExpanded.newValue) !== state.expanded) {
      state.expanded = Boolean(changes.axtronExpanded.newValue);
      render();
      syncExpanded();
    }
  });
})();
