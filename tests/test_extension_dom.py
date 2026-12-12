"""Headless Chromium tests for extension/filler_logic.js + extension/filler.js DOM integration."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

EXT_DIR = Path(__file__).resolve().parent.parent / "extension"

MOCK_PORTAL_HTML = """<!doctype html>
<html>
<body>
<form id="form1" action="sales_invoice/save_sale.php" method="post">
  <input id="vdate" value="">
  <input id="bnkno" value="">
  <input id="pcode" value="">
  <input id="remarks" value="">
  <textarea id="address"></textarea>
  <textarea id="mobile"></textarea>
  <input id="previousbalance" value="1000">
  <select id="acname">
    <option value="">Select Party Name</option>
    <option value="10451">Heera Bhai - 10451</option>
    <option value="1101">CASH IN HAND - 1101</option>
  </select>
  <select id="warehose_s">
    <option value="">Select WareHouse</option>
    <option value="4">Axtron Multan</option>
    <option value="9">Branch WH</option>
  </select>
  <select id="pname_s">
    <option value="">Select Product Name</option>
    <option value="Ms1c">Male Socket 1 Inch Sch-80 China - Ms1c</option>
    <option value="Ms3/4">Male Socket 3/4 Sch-80 China - Ms3/4</option>
    <option value="U1c">Union 1 Inch Sch-80 China - U1c</option>
    <option value="Houj1t">Housing Jumbo 1 Inch Taiwan - Houj1t</option>
  </select>
  <input id="addto" value="1">
  <div id="rows"></div>
  <input id="tqty" value="0">
  <input id="tamount" value="0">
  <input id="grandtotal" value="0">
  <input id="discount" value="0">
  <input id="freight" value="0">
  <input id="netamount" value="0">
  <input id="cashrec" value="0">
  <input id="balance" value="0">
  <input id="currentinvoice" value="0">
  <input id="closingbalance" value="0">
  <input id="sms" type="checkbox" checked>
  <button id="submit" type="submit">Save Voucher</button>
</form>
<script>
// Minimal jQuery + Select2 shim matching sales_invoice.php
window.submitted = false;
window.jQuery = window.$ = function(sel) {
  let els = [];
  if (typeof sel === "string") els = Array.from(document.querySelectorAll(sel));
  else if (sel === document) els = [document];
  else if (sel && sel.nodeType) els = [sel];
  else if (Array.isArray(sel)) els = sel;
  const api = {
    length: els.length,
    get: (i) => els[i],
    first: () => window.jQuery(els[0]),
    eq: (i) => window.jQuery(els[i]),
    filter: (fn) => window.jQuery(els.filter((el, i) => fn.call(el, i))),
    each: (fn) => { els.forEach((el, i) => fn.call(el, i, el)); return api; },
    find: (sub) => {
      const found = [];
      els.forEach((el) => found.push(...el.querySelectorAll(sub)));
      return window.jQuery(found);
    },
    closest: (sub) => window.jQuery(els[0]?.closest?.(sub)),
    val: (v) => {
      if (v === undefined) return els[0] ? els[0].value : "";
      els.forEach((el) => { el.value = v; });
      return api;
    },
    text: (v) => {
      if (v === undefined) return els[0] ? els[0].textContent : "";
      els.forEach((el) => { el.textContent = v; });
      return api;
    },
    css: () => api,
    attr: (k, v) => {
      if (v === undefined) return els[0]?.getAttribute(k);
      els.forEach((el) => el.setAttribute(k, v));
      return api;
    },
    removeAttr: (k) => { els.forEach((el) => el.removeAttribute(k)); return api; },
    is: (q) => (q === ":checked" ? Boolean(els[0]?.checked) : false),
    append: (node) => { els[0]?.append(node); return api; },
    before: (node) => { els[0]?.before(node); return api; },
    after: (node) => { els[0]?.after(node); return api; },
    remove: () => { els.forEach((el) => el.remove()); return api; },
    on: (ev, subOrFn, maybeFn) => {
      els.forEach((el) => {
        if (typeof subOrFn === "function") el.addEventListener(ev, subOrFn);
        else el.addEventListener(ev, (e) => {
          if (e.target.matches?.(subOrFn)) maybeFn.call(e.target, e);
        });
      });
      return api;
    },
    trigger: (ev) => {
      els.forEach((el) => el.dispatchEvent(new Event(ev, { bubbles: true })));
      return api;
    },
    select2: (cmd, val) => {
      if (cmd === "val" && els[0]) {
        els[0].value = val;
        if (els[0].id === "acname") document.getElementById("pcode").value = val;
        els[0].dispatchEvent(new Event("change", { bubbles: true }));
      }
      return api;
    },
  };
  return api;
};
window.jQuery.active = 0;
window.jQuery.post = async (url, data) => {
  if (url === "sales_invoice/data.php") {
    if (data.pcode === "U1c") return { unit: "Piece", stock: 100, rate: 300 };
    if (data.pcode === "Ms1c") return { unit: "Piece", stock: 50, rate: 98 };
    if (data.pcode === "Ms3/4") return { unit: "Piece", stock: 2, rate: 112 };
    return { unit: "Piece", stock: 20, rate: 1100 };
  }
  return {};
};
window.freightchrg = function() {
  const gt = parseFloat(document.getElementById("grandtotal").value) || 0;
  const fr = parseFloat(document.getElementById("freight").value) || 0;
  const dc = parseFloat(document.getElementById("discount").value) || 0;
  const net = gt + fr - dc;
  document.getElementById("netamount").value = net;
  document.getElementById("balance").value = net;
};
document.getElementById("form1").addEventListener("submit", (e) => {
  e.preventDefault();
  window.submitted = true;
});
</script>
</body>
</html>
"""


def test_extension_filler_dom_end_to_end():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        dialogs: list[tuple[str, str]] = []

        def on_dialog(dialog):
            dialogs.append((dialog.type, dialog.message))
            if dialog.type == "confirm":
                dialog.dismiss()
            else:
                dialog.accept()

        page.on("dialog", on_dialog)
        page.route("https://awt.solexp4.com/sales_invoice.php", lambda r: r.fulfill(
            status=200, content_type="text/html", body=MOCK_PORTAL_HTML
        ))
        page.route("https://awt.solexp4.com/checksession.php", lambda r: r.fulfill(
            status=200, content_type="text/plain", body="true"
        ))

        page.goto("https://awt.solexp4.com/sales_invoice.php")
        page.add_script_tag(path=str(EXT_DIR / "filler_logic.js"))
        page.add_script_tag(path=str(EXT_DIR / "filler.js"))

        # Test fill with freight, lower-rate, below-cost, prev diff, duplicate & ambiguous row
        page.evaluate("""() => {
          window.postMessage({
            type: "axtron-fill",
            warehouse: "4",
            bill: {
              serial_no: "1853",
              date: "",
              party: "Heera",
              contact_name: "C/O Mansoor",
              margin_notes: "#555 67",
              previous_balance: 2500,
              freight_charges: [{ label: "Petrol", amount: 9000 }],
              total: 12000,
              items: [
                {
                  name: '1" U', size_spec: '1"', english_name: 'Union 1"',
                  qty: 10, rate: 250, amount: 2500,
                  match: { code: "U1c", label: "Union 1 Inch Sch-80 China - U1c", prate: 270 }
                },
                {
                  name: "Dup U", size_spec: '1"', english_name: 'Union 1"',
                  qty: 2, rate: 250, amount: 500,
                  match: { code: "U1c", label: "Union 1 Inch Sch-80 China - U1c" }
                }
              ]
            }
          }, "*");
        }""")

        page.wait_for_selector("#row1")
        page.wait_for_selector("#row2")
        page.wait_for_selector("#axtron-low-rate-1")
        page.wait_for_selector("#axtron-cost-warn-1")
        assert "below cost" in page.locator("#axtron-cost-warn-1").text_content()
        assert page.locator("#freight").input_value() == "9000"
        assert "C/O Mansoor" in page.locator("#remarks").input_value()
        assert "paper prev: 2500" in page.locator("#axtron-prev-diff").text_content()

        # Merge duplicate row 2 into row 1 cleanly -> qty becomes 12
        page.locator('#row2 a[data-act="merge"]').click()
        assert page.locator("#qty1").input_value() == "12"
        assert page.locator("#row2 table").count() == 0
        # 12 * 250 + 9000 freight = 12000 -> Total matched!
        assert "Total matched" in page.locator("#axtron-total-banner").text_content()

        # Click "Disc diff" on row 1 -> preserves rate=300 and keeps net=12000!
        page.locator('#axtron-low-rate-1 a[data-act="disc"]').click()
        assert page.locator("#rate1").input_value() == "300"
        assert page.locator("#discountamount1").input_value() == "600"
        assert page.locator("#netamount").input_value() == "12000"
        assert "Total matched" in page.locator("#axtron-total-banner").text_content()
        assert page.locator("#axtron-cost-warn-1").count() == 0

        # Trying to save without party selected triggers hard alert block (patching portal bug)
        page.locator("#submit").click()
        assert dialogs[-1][0] == "alert"
        assert "Select Party Name" in dialogs[-1][1]

        # Select party -> next save block must catch empty vdate
        page.evaluate('$("#acname").select2("val", "10451")')
        page.locator("#submit").click()
        assert dialogs[-1][0] == "alert"
        assert "Vr. Date" in dialogs[-1][1]

        # Click inline "Set Today" -> vdate set, drop rate to 200 (below cost 270) & verify confirm
        page.locator("#axtron-today-link").click()
        assert len(page.locator("#vdate").input_value()) == 10
        page.locator("#rate1").fill("200")
        page.locator("#submit").click()
        assert dialogs[-1][0] == "confirm"
        assert "Below-cost" in dialogs[-1][1]
        assert "SMS checkbox is checked" in dialogs[-1][1]
        browser.close()


def test_panel_shortcut_and_autofill_wait_for_filler_ready():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.add_init_script("""
          window.__panelMessages = [];
          window.__panelListeners = [];
          window.__latest = {
            seq: 1,
            bill: { serial_no: "1854", items: [], total: 0 },
            warnings: [],
          };
          const port = {
            postMessage: (message) => {
              window.__panelMessages.push(message);
              if (message.type !== "axtron-api-request") return;
              let body = "{}";
              if (message.path === "/api/latest") body = JSON.stringify(window.__latest);
              if (message.path === "/api/status") {
                body = JSON.stringify({ phone_connected: true, catalog_counts: { products: 1 } });
              }
              setTimeout(() => window.__panelListeners.forEach((listener) => listener({
                type: "axtron-api-response",
                requestId: message.requestId,
                ok: true,
                status: 200,
                contentType: "application/json",
                body,
              })), 0);
            },
            onMessage: { addListener: (listener) => window.__panelListeners.push(listener) },
            onDisconnect: { addListener: () => {} },
          };
          window.chrome = {
            runtime: { connect: () => port },
            storage: { local: { set: () => {}, get: (_key, callback) => callback({}) } },
          };
        """)

        def route_panel(route):
            path = route.request.url.split("?", 1)[0].rsplit("/", 1)[-1]
            if path == "panel.html":
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=(EXT_DIR / "panel.html").read_text(encoding="utf-8"),
                )
            elif path == "panel.js":
                route.fulfill(
                    status=200,
                    content_type="application/javascript",
                    body=(EXT_DIR / "panel.js").read_text(encoding="utf-8"),
                )
            else:
                route.fulfill(status=200, content_type="application/json", body="{}")

        page.route("http://127.0.0.1:47616/**", route_panel)
        page.goto("http://127.0.0.1:47616/panel.html?onSales=1")
        page.evaluate("""() => window.dispatchEvent(new KeyboardEvent("keydown", {
          key: "Enter", altKey: true, bubbles: true, cancelable: true
        }))""")
        page.wait_for_selector("#itemsTbl")
        assert page.evaluate(
            "window.__panelMessages.some((message) => message.type === 'axtron-relay-fill')"
        ) is False

        page.evaluate("""() => window.__panelListeners.forEach((listener) => listener({
          type: "axtron-filler-ready",
          warehouses: [{ value: "4", label: "Axtron Multan" }],
          parties: [],
          products: [],
        }))""")
        page.wait_for_function(
            "window.__panelMessages.some((message) => message.type === 'axtron-relay-fill')"
        )
        assert page.evaluate(
            "window.__panelMessages.filter((message) => message.type === 'axtron-relay-fill').length"
        ) == 1
        browser.close()


def test_background_local_api_proxy_returns_binary_images():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.add_init_script("""
          window.__fetchCalls = [];
          window.fetch = async (url, options) => {
            window.__fetchCalls.push({ url, options });
            return new Response(new Uint8Array([1, 2, 255]), {
              status: 200,
              headers: { "content-type": "image/jpeg" },
            });
          };
          window.chrome = {
            runtime: {
              getURL: () => "chrome-extension://abcdefghijklmnop/",
              onConnect: { addListener: (listener) => { window.__onConnect = listener; } },
            },
          };
        """)
        page.route("http://axtron-test.local/**", lambda route: route.fulfill(
            status=200, content_type="text/html", body="<html><body></body></html>"
        ))
        page.goto("http://axtron-test.local/")
        page.add_script_tag(path=str(EXT_DIR / "background.js"))

        response = page.evaluate("""async () => {
          const replies = [];
          let receive;
          window.__onConnect({
            name: "panel",
            sender: { tab: { id: 1 }, origin: "chrome-extension://abcdefghijklmnop" },
            onMessage: { addListener: (listener) => { receive = listener; } },
            onDisconnect: { addListener: () => {} },
            postMessage: (message) => replies.push(message),
          });
          receive({
            type: "axtron-api-request",
            requestId: "image-1",
            path: "/api/frame.jpg",
            responseType: "base64",
          });
          for (let i = 0; i < 20 && replies.length === 0; i++) {
            await new Promise((resolve) => setTimeout(resolve, 0));
          }
          return { replies, calls: window.__fetchCalls };
        }""")
        assert response["calls"][0]["url"] == "http://127.0.0.1:47616/api/frame.jpg"
        assert response["replies"] == [{
            "type": "axtron-api-response",
            "requestId": "image-1",
            "ok": True,
            "status": 200,
            "contentType": "image/jpeg",
            "body": "AQL/",
        }]
        browser.close()


def test_unpacked_extension_manifest_and_chromium_load():
    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert isinstance(manifest["version"], str) and manifest["version"]
    assert (EXT_DIR / manifest["background"]["service_worker"]).is_file()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                td,
                channel="chromium",
                args=[
                    f"--disable-extensions-except={EXT_DIR}",
                    f"--load-extension={EXT_DIR}",
                ],
            )
            try:
                sw = (
                    ctx.service_workers[0]
                    if ctx.service_workers
                    else ctx.wait_for_event("serviceworker", timeout=5000)
                )
                assert sw.url.endswith("/background.js")
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(
                    "http://axtron-test.local/*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="<html><body><h1>ok</h1></body></html>",
                    ),
                )
                page.goto("http://axtron-test.local/", wait_until="domcontentloaded")
                page.wait_for_timeout(400)
                assert any("/panel.html" in f.url for f in page.frames)
                assert errors == []
            finally:
                ctx.close()
