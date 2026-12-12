// Background service worker: authenticates & relays per-tab ports between overlay.js and panel.js.
const EXT_ORIGIN = chrome.runtime.getURL("").slice(0, -1);
const LOCAL_API_BASE = "http://127.0.0.1:47616";
const tabChannels = new Map();

function bytesToBase64(bytes) {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}

async function handlePanelApiRequest(port, msg) {
  const path = String(msg.path || "");
  if (!path.startsWith("/api/")) {
    port.postMessage({
      type: "axtron-api-response",
      requestId: msg.requestId,
      error: "Invalid local API path",
    });
    return;
  }

  try {
    const method = String(msg.method || "GET").toUpperCase();
    const init = {
      method,
      headers: msg.headers || {},
      cache: "no-store",
    };
    if (method !== "GET" && method !== "HEAD" && msg.body != null) init.body = msg.body;
    const response = await fetch(`${LOCAL_API_BASE}${path}`, init);
    const contentType = response.headers.get("content-type") || "application/octet-stream";
    const body = msg.responseType === "base64"
      ? bytesToBase64(new Uint8Array(await response.arrayBuffer()))
      : await response.text();
    port.postMessage({
      type: "axtron-api-response",
      requestId: msg.requestId,
      ok: response.ok,
      status: response.status,
      contentType,
      body,
    });
  } catch (error) {
    try {
      port.postMessage({
        type: "axtron-api-response",
        requestId: msg.requestId,
        error: error?.message || "Local scanner request failed",
      });
    } catch (_) {}
  }
}

function getChannel(tabId) {
  let ch = tabChannels.get(tabId);
  if (!ch) {
    ch = { overlay: null, panel: null, queuedForPanel: [] };
    tabChannels.set(tabId, ch);
  }
  return ch;
}

function cleanupTab(tabId, ch) {
  if (!ch.overlay && !ch.panel) tabChannels.delete(tabId);
}

chrome.runtime.onConnect.addListener((port) => {
  const role = port.name;
  const tabId = port.sender?.tab?.id;
  if ((role !== "overlay" && role !== "panel") || tabId == null) {
    port.disconnect();
    return;
  }
  if (role === "panel" && port.sender?.origin !== EXT_ORIGIN) {
    port.disconnect();
    return;
  }

  const ch = getChannel(tabId);
  ch[role] = port;

  if (role === "panel" && ch.queuedForPanel.length > 0) {
    for (const msg of ch.queuedForPanel.splice(0)) {
      try { port.postMessage(msg); } catch (_) {}
    }
  }

  port.onMessage.addListener((msg) => {
    if (role === "panel" && msg?.type === "axtron-api-request") {
      handlePanelApiRequest(port, msg);
      return;
    }
    const targetRole = role === "overlay" ? "panel" : "overlay";
    const target = ch[targetRole];
    if (target) {
      try { target.postMessage(msg); } catch (_) {}
    } else if (role === "overlay") {
      if (ch.queuedForPanel.length >= 24) ch.queuedForPanel.shift();
      ch.queuedForPanel.push(msg);
    }
  });

  port.onDisconnect.addListener(() => {
    if (ch[role] === port) ch[role] = null;
    cleanupTab(tabId, ch);
  });
});
