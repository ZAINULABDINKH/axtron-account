// Runs inside the portal page (MAIN world) using the portal's own jQuery/Select2.
// SAFETY: only fills & validates form state. Never clicks Save/Update automatically.
(() => {
  const $ = window.jQuery;
  const L = window.__axtronLogic;
  if (!$ || !L || window.__axtronFillerLoaded) return;
  window.__axtronFillerLoaded = true;

  const MATCH_THRESHOLD = 0.72;
  const MULTAN_WAREHOUSES = ["4", "9", "1", "2", "3"];
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const norm = (s) => (s || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const ORIGIN = window.location.origin;
  const say = (text, cls = "") => window.postMessage({ type: "axtron-log", text, cls }, ORIGIN);

  let lastBillTotal = 0;

  function score(a, b) {
    const x = new Set(norm(a).split(" ").filter(Boolean));
    const y = new Set(norm(b).split(" ").filter(Boolean));
    if (!x.size || !y.size) return 0;
    let hit = 0;
    x.forEach((tok) => y.has(tok) && hit++);
    return hit / Math.max(x.size, y.size);
  }

  function bestOption(selector, text) {
    let best = { score: 0, value: null, label: "" };
    $(`${selector} option`).each(function () {
      const value = $(this).val();
      if (!value) return;
      const s = score(text, $(this).text());
      if (s > best.score) best = { score: s, value, label: $(this).text().trim() };
    });
    return best;
  }

  function resolveOption(match, selector, raw, en) {
    if (match?.code) {
      const opt = $(`${selector} option`).filter(function () {
        return $(this).val() === match.code;
      });
      if (opt.length) {
        return { value: match.code, label: opt.first().text().trim() };
      }
    }
    if (match?.ambiguous_size) return null;
    const candidate = bestOption(selector, en || raw || "");
    if (candidate.score >= MATCH_THRESHOLD && candidate.value) {
      return { value: candidate.value, label: candidate.label };
    }
    return null;
  }

  async function waitAjaxIdle(maxMs = 3000) {
    const start = Date.now();
    await sleep(180);
    while ($.active > 0 && Date.now() - start < maxMs) await sleep(80);
  }

  function setSelect(selector, value) {
    const node = $(selector);
    if (typeof node.select2 === "function") node.select2("val", value, true);
    else node.val(value).trigger("change");
    if (typeof node.select2 === "function") {
      try { node.select2("close"); } catch (_) {}
    }
  }

  function flashField(selector) {
    const el = $(selector);
    if (!el.length) return;
    el.css({ border: "1.5px solid #2e7d32", background: "#f1f8e9" });
    setTimeout(() => el.css({ border: "", background: "" }), 2200);
  }

  async function sessionOk() {
    const body = await (await fetch("/checksession.php", { credentials: "include" })).text();
    return body.trim().toLowerCase().includes("true");
  }

  async function fetchItemData(pcode, warehouse) {
    try {
      const resp = await $.post("sales_invoice/data.php", {
        pcode,
        warehousecode: warehouse,
        pcode1: $("#pcode").val() || "",
      });
      return typeof resp === "string" ? JSON.parse(resp) : resp;
    } catch (_) {
      return null;
    }
  }

  function warehouseLabel(code) {
    const opt = $("#warehose_s option").filter(function () {
      return $(this).val() === String(code);
    });
    return opt.length ? opt.first().text().trim() : String(code);
  }

  function pickDefaultWarehouse(requested) {
    const options = [];
    $("#warehose_s option").each(function () {
      const v = $(this).val();
      if (v) options.push(v);
    });
    if (requested && options.includes(requested)) return requested;
    if (options.includes("4")) return "4";
    return options[0] || "";
  }

  function findExistingRowsByCode() {
    const map = new Map();
    $('#rows input[id^="accode"]').each(function () {
      const rowId = this.id.replace("accode", "");
      if (!$(`#row${rowId} table`).length) return;
      const code = String($(this).val() || "").trim();
      if (code && !map.has(code)) map.set(code, rowId);
    });
    return map;
  }

  const skuLookup = new Map();
  function ensureDatalist() {
    let dl = document.getElementById("axtron-sku-datalist");
    if (!dl) {
      dl = document.createElement("datalist");
      dl.id = "axtron-sku-datalist";
      document.body.appendChild(dl);
    }
    if (skuLookup.size === 0) {
      const frag = document.createDocumentFragment();
      $("#pname_s option").each(function () {
        const code = String($(this).val() || "").trim();
        const label = $(this).text().replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
        if (!code || !label) return;
        const entry = { code, label };
        skuLookup.set(label, entry);
        skuLookup.set(label.toLowerCase(), entry);
        skuLookup.set(code.toLowerCase(), entry);
        const opt = document.createElement("option");
        opt.value = label;
        frag.appendChild(opt);
      });
      dl.innerHTML = "";
      dl.appendChild(frag);
    }
    return dl;
  }

  function recalcPortalTotals(billTotal = lastBillTotal) {
    let sumQty = 0;
    let sumAmt = 0;
    let sumDisc = 0;
    $('#rows input[id^="accode"]').each(function () {
      const rid = this.id.replace("accode", "");
      if (!$(`#row${rid} table`).length) return;
      sumQty += parseFloat($(`#qty${rid}`).val()) || 0;
      sumAmt += parseFloat($(`#amount${rid}`).val()) || 0;
      sumDisc += parseFloat($(`#discountamount${rid}`).val()) || 0;
    });
    $("#tqty").val(L.round2(sumQty));
    $("#tamount").val(L.round2(sumAmt));
    $("#grandtotal").val(L.round2(sumAmt));
    $("#discount").val(L.round2(sumDisc));
    if (typeof window.freightchrg === "function") window.freightchrg();
    else {
      const freight = parseFloat($("#freight").val()) || 0;
      const cashrec = parseFloat($("#cashrec").val()) || 0;
      const prev = parseFloat($("#previousbalance").val()) || 0;
      const net = L.round2(sumAmt + freight - sumDisc);
      const bal = L.round2(net - cashrec);
      $("#netamount").val(net);
      $("#balance").val(bal);
      $("#currentinvoice").val(bal);
      $("#closingbalance").val(L.round2(prev + bal));
    }
    updateTotalBanner(billTotal);
  }

  function updateTotalBanner(billTotal = lastBillTotal) {
    const formTotal = parseFloat(
      String($("#netamount").val() || $("#grandtotal").val() || "0").replace(/,/g, ""),
    ) || 0;
    const rowCount = $('#rows input[id^="accode"]').filter(function () {
      const rid = this.id.replace("accode", "");
      return $(`#row${rid} table`).length > 0;
    }).length;
    $("#axtron-total-banner").remove();
    if (!rowCount && !billTotal) return formTotal;
    const banner = document.createElement("div");
    banner.id = "axtron-total-banner";
    banner.style.cssText =
      "padding:6px 10px;margin:4px 0;border-radius:3px;font-weight:600;font-size:12px;";
    if (billTotal > 0 && Math.abs(formTotal - billTotal) > 1) {
      banner.style.background = "#ffebee";
      banner.style.border = "1.5px solid #c62828";
      banner.style.color = "#b71c1c";
      banner.textContent =
        `Total mismatch: Bill Rs. ${billTotal} vs Form Rs. ${formTotal} ` +
        `(Diff Rs. ${Math.abs(billTotal - formTotal).toFixed(0)})`;
      $("#rows").before(banner);
    } else if (billTotal > 0 && rowCount > 0) {
      banner.style.background = "#e8f5e9";
      banner.style.border = "1.5px solid #2e7d32";
      banner.style.color = "#1b5e20";
      banner.textContent = `Total matched: Bill Rs. ${billTotal} (${rowCount} rows)`;
      $("#rows").before(banner);
    }
    return formTotal;
  }

  function installLiveBannerObservers() {
    if (window.__axtronObserversInstalled) return;
    window.__axtronObserversInstalled = true;
    const rowsEl = document.getElementById("rows");
    let timer = null;
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(() => updateTotalBanner(lastBillTotal), 80);
    };
    if (rowsEl) {
      new MutationObserver(schedule).observe(rowsEl, { childList: true, subtree: true });
    }
    $(document).on("input change", "#freight, #cashrec, #discount", schedule);
  }
  installLiveBannerObservers();

  function recalcRow(rowId, { fromDiscountAmount = false } = {}) {
    const qty = parseFloat($(`#qty${rowId}`).val()) || 0;
    const rate = parseFloat($(`#rate${rowId}`).val()) || 0;
    const dper = parseFloat($(`#discountper${rowId}`).val()) || 0;
    const damt = parseFloat($(`#discountamount${rowId}`).val()) || 0;
    if (fromDiscountAmount) {
      const gross = L.round2(qty * rate);
      const pct = gross > 0 ? L.round2((damt / gross) * 100) : 0;
      $(`#amount${rowId}`).val(gross);
      $(`#discountper${rowId}`).val(pct);
      $(`#total${rowId}`).val(L.round2(gross - damt));
    } else {
      const calc = L.calcRowAmounts({ qty, rate, discountper: dper });
      $(`#amount${rowId}`).val(calc.amount);
      $(`#discountamount${rowId}`).val(calc.discountamount);
      $(`#total${rowId}`).val(calc.total);
    }
    recalcPortalTotals(lastBillTotal);
  }

  function deletePortalRow(rowId) {
    const rowEl = document.getElementById(`row${rowId}`);
    if (rowEl) rowEl.innerHTML = "";
    recalcPortalTotals(lastBillTotal);
  }

  function applyRateAlerts(rowId, { effRate, lastRate, prate }) {
    $(`#axtron-low-rate-${rowId}`).remove();
    $(`#axtron-cost-warn-${rowId}`).remove();
    const rateInput = $(`#rate${rowId}`);
    if (!rateInput.length) return;
    const res = L.classifyRateAnomaly({ effRate, lastRate, prate });
    rateInput.removeAttr("data-below-cost");
    rateInput.css({ border: "", background: "", color: "", "font-weight": "" });

    if (res.belowCost) {
      rateInput.attr("data-below-cost", "1");
      rateInput.css({
        border: "2px solid #b71c1c", background: "#ffebee", color: "#b71c1c", "font-weight": "700",
      });
      const costDiv = document.createElement("div");
      costDiv.id = `axtron-cost-warn-${rowId}`;
      costDiv.style.cssText =
        "color:#b71c1c;font-size:11px;font-weight:700;line-height:1.15;margin-top:2px;";
      costDiv.textContent = `below cost (${res.prate})`;
      rateInput.after(costDiv);
    }
    if (res.lowerThanLast) {
      if (!res.belowCost) {
        rateInput.css({
          border: "2px solid #d32f2f", background: "#ffebee", color: "#b71c1c", "font-weight": "600",
        });
      }
      const box = document.createElement("div");
      box.id = `axtron-low-rate-${rowId}`;
      box.style.cssText = "color:#c62828;font-size:11px;line-height:1.2;margin-top:2px;";
      box.appendChild(document.createTextNode(`lower (last ${res.lastRate}) · `));
      const mkAct = (label, act, color) => {
        const a = document.createElement("a");
        a.href = "#";
        a.setAttribute("data-act", act);
        a.style.cssText = `color:${color};text-decoration:underline;`;
        a.textContent = label;
        return a;
      };
      box.append(
        mkAct("Keep", "keep", "#444"),
        document.createTextNode(" | "),
        mkAct("Disc diff", "disc", "#0a6cbf"),
        document.createTextNode(" | "),
        mkAct(`Use ${res.lastRate}`, "use", "#0a6cbf"),
      );

      box.addEventListener("click", (e) => {
        const act = e.target?.getAttribute?.("data-act");
        if (!act) return;
        e.preventDefault();
        const curQty = parseFloat($(`#qty${rowId}`).val()) || 0;
        const curBillRate = parseFloat(rateInput.val()) || 0;
        if (act === "keep") {
          rateInput.css({ border: "1.5px solid #2e7d32", background: "#e8f5e9", color: "#1b5e20" });
          box.style.color = "#2e7d32";
          box.textContent = `kept (${curBillRate})`;
        } else if (act === "disc") {
          const d = L.calcDiscDiffForLowerRate({ qty: curQty, billRate: curBillRate, lastRate: res.lastRate });
          rateInput.val(d.rate);
          $(`#amount${rowId}`).val(d.amount);
          $(`#discountper${rowId}`).val(d.discountper);
          $(`#discountamount${rowId}`).val(d.discountamount);
          $(`#total${rowId}`).val(d.total);
          applyRateAlerts(rowId, { effRate: d.rate, lastRate: res.lastRate, prate });
          box.remove();
          const discDiv = document.createElement("div");
          discDiv.id = `axtron-low-rate-${rowId}`;
          discDiv.style.cssText = "color:#2e7d32;font-size:11px;line-height:1.15;margin-top:2px;";
          discDiv.textContent = `disc ${d.discountamount} (rate ${d.rate})`;
          rateInput.after(discDiv);
          recalcPortalTotals(lastBillTotal);
        } else if (act === "use") {
          rateInput.val(res.lastRate);
          applyRateAlerts(rowId, { effRate: res.lastRate, lastRate: res.lastRate, prate });
          recalcRow(rowId);
        }
      });
      rateInput.after(box);
    }
  }

  function appendDirectRow({
    code, aname, whCode, whLabel, unit, qty, rate, amount, status, statusNote,
    rawBillName, sizeSpec, billTotal, missingQty, mergeTargetRowId, lastRate, prate,
  }) {
    ensureDatalist();
    const rowIdNum = Math.max(1, parseInt($("#addto").val(), 10) || 1);
    const rowId = String(rowIdNum);
    const nextId = rowIdNum + 1;

    const div = document.createElement("div");
    div.id = `row${rowId}`;
    const tbl = document.createElement("table");
    tbl.className = "table table-condensed table-bordered table-hover";
    const tbody = document.createElement("tbody");
    const tr = document.createElement("tr");
    if (status === "low_stock") tr.style.background = "#fff3e0";
    else if (status === "unmatched" || status === "duplicate" || status === "ambiguous") {
      tr.style.background = "#fff8e1";
    }
    tbl.appendChild(tbody);
    tbody.appendChild(tr);
    div.appendChild(tbl);

    const makeTd = (width, html) => {
      const td = document.createElement("td");
      if (width) td.style.width = width;
      td.innerHTML = html;
      tr.appendChild(td);
      return td;
    };

    const tdCode = makeTd(
      "5%",
      `<input type="text" class="form-control-a" name="accode${rowId}" id="accode${rowId}" readonly/>` +
      `<input type="hidden" class="form-control-a" name="warehousecode${rowId}" id="warehousecode${rowId}" readonly/>`,
    );
    $(tdCode).find(`#accode${rowId}`).val(code || "");
    $(tdCode).find(`#warehousecode${rowId}`).val(whCode || "");

    const tdWh = makeTd(
      "10%",
      `<input type="text" class="form-control-a" name="warehouse${rowId}" id="warehouse${rowId}" readonly/>`,
    );
    $(tdWh).find("input").val(whLabel || "");

    const tdName = makeTd(
      "20%",
      `<input type="text" class="form-control-a" name="aname${rowId}" id="aname${rowId}" readonly/>`,
    );
    $(tdName).find("input").val(aname || "");

    const tdUnit = makeTd(
      "8%",
      `<input type="text" class="form-control-a" name="unit${rowId}" id="unit${rowId}" readonly/>`,
    );
    $(tdUnit).find("input").val(unit || "");

    const qVal = qty != null && !Number.isNaN(qty) ? qty : 0;
    const rVal = rate != null && !Number.isNaN(rate) ? rate : (
      qVal > 0 && amount != null && !Number.isNaN(amount) ? L.round2(amount / qVal) : 0
    );
    const aVal = amount != null && !Number.isNaN(amount) ? amount : (
      qVal > 0 && rVal > 0 ? L.round2(qVal * rVal) : 0
    );

    const tdQty = makeTd(
      "8%",
      `<input type="text" class="qty form-control-a" style="text-align:right" name="qty${rowId}" id="qty${rowId}"/>`,
    );
    $(tdQty).find("input").val(qVal);

    const tdRate = makeTd(
      "8%",
      `<input type="text" class="form-control-a" style="text-align:right" name="rate${rowId}" id="rate${rowId}"/>`,
    );
    $(tdRate).find("input").val(rVal);

    const tdAmt = makeTd(
      "8%",
      `<input type="text" class="amount form-control-a" style="text-align:right" name="amount${rowId}" id="amount${rowId}" readonly/>`,
    );
    $(tdAmt).find("input").val(aVal);

    const tdDper = makeTd(
      "8%",
      `<input type="text" class="form-control-a" style="text-align:right" name="discountper${rowId}" id="discountper${rowId}" value="0"/>`,
    );
    const tdDamt = makeTd(
      "10%",
      `<input type="text" class="discountamount form-control-a" style="text-align:right" name="discountamount${rowId}" id="discountamount${rowId}" value="0"/>`,
    );
    const tdTot = makeTd(
      "10%",
      `<input type="text" class="total form-control-a" style="text-align:right" name="total${rowId}" id="total${rowId}" readonly/>`,
    );
    $(tdTot).find("input").val(aVal);

    const tdAction = makeTd(
      "",
      `<a class="tooltips btn btn-primary btn-lg ax-edit" style="padding:6px 6px;font-size:17px;" href="javascript:"><i class="entypo-pencil"></i><span>Edit Row</span></a> ` +
      `<a class="tooltips btn btn-danger btn-lg ax-del" style="padding:6px 6px;font-size:17px;" href="javascript:"><i class="entypo-trash"></i><span>Delete Row</span></a> ` +
      `<a style="padding:6px 6px;font-size:17px;">${rowId}</a>`,
    );
    tdAction.querySelector(".ax-edit")?.addEventListener("click", () => {
      if (typeof window.editrow === "function") window.editrow(rowIdNum);
    });
    tdAction.querySelector(".ax-del")?.addEventListener("click", () => {
      if (typeof window.deleterowcnfrm === "function") window.deleterowcnfrm(rowIdNum);
    });

    const qEl = $(tdQty).find("input");
    const rEl = $(tdRate).find("input");
    const dpEl = $(tdDper).find("input");
    const daEl = $(tdDamt).find("input");
    let activeLastRate = lastRate || 0;
    const activePrate = prate || 0;
    if (missingQty) qEl.css({ border: "2px solid #b26a00", background: "#fff8e1" });

    qEl.on("input", () => recalcRow(rowId));
    rEl.on("input", () => {
      recalcRow(rowId);
      const curR = parseFloat(rEl.val()) || 0;
      applyRateAlerts(rowId, { effRate: curR, lastRate: activeLastRate, prate: activePrate });
    });
    dpEl.on("input", () => recalcRow(rowId));
    daEl.on("input", () => recalcRow(rowId, { fromDiscountAmount: true }));

    if (status === "low_stock") tr.setAttribute("data-low-stock", "1");

    if (statusNote || status === "unmatched" || status === "duplicate" || status === "low_stock" || status === "ambiguous") {
      const note = document.createElement("div");
      note.style.cssText = "font-size:11px;line-height:1.25;margin-top:3px;color:" +
        (status === "low_stock" ? "#e65100" : "#b71c1c");

      note.appendChild(document.createTextNode(`${statusNote || "Select ERP SKU below"} · `));
      if (status === "duplicate" && mergeTargetRowId) {
        const mergeLink = document.createElement("a");
        mergeLink.href = "#";
        mergeLink.setAttribute("data-act", "merge");
        mergeLink.style.cssText = "color:#0a6cbf;text-decoration:underline;";
        mergeLink.textContent = `Merge -> Row ${mergeTargetRowId}`;
        note.append(mergeLink, document.createTextNode(" | "));
      }
      const delLink = document.createElement("a");
      delLink.href = "#";
      delLink.setAttribute("data-act", "del");
      delLink.style.cssText = "color:#b71c1c;text-decoration:underline;";
      delLink.textContent = "Remove";
      note.appendChild(delLink);
      note.addEventListener("click", (e) => {
        const act = e.target?.getAttribute?.("data-act");
        if (!act) return;
        e.preventDefault();
        if (act === "del") {
          deletePortalRow(rowId);
        } else if (act === "merge" && mergeTargetRowId) {
          const targetQ = $(`#qty${mergeTargetRowId}`);
          const targetR = parseFloat($(`#rate${mergeTargetRowId}`).val()) || 0;
          const addQ = parseFloat(qEl.val()) || 0;
          const curR = parseFloat(rEl.val()) || 0;
          if (targetR > 0 && curR > 0 && Math.abs(targetR - curR) > 0.01) {
            if (!window.confirm(`Row ${mergeTargetRowId} rate is ${targetR} vs this row ${curR}. Merge quantity anyway?`)) {
              return;
            }
          }
          targetQ.val(L.round2((parseFloat(targetQ.val()) || 0) + addQ));
          recalcRow(mergeTargetRowId);
          deletePortalRow(rowId);
        }
      });
      tdName.appendChild(note);

      const picker = document.createElement("input");
      picker.type = "text";
      picker.id = `inline-${rowId}`;
      picker.setAttribute("list", "axtron-sku-datalist");
      picker.className = "form-control-a axtron-inline-sku";
      picker.style.cssText = "margin-top:3px;font-size:12px;border:1.5px solid #0a6cbf;background:#fff;";
      picker.placeholder = status === "low_stock"
        ? "Swap SKU (optional)..."
        : `Type ERP SKU for "${rawBillName || ""}"...`;
      picker.addEventListener("change", async () => {
        const picked = String(picker.value || "").trim();
        const match = skuLookup.get(picked) || skuLookup.get(picked.toLowerCase());
        if (!match) return;
        const others = findExistingRowsByCode();
        others.delete(String($(`#accode${rowId}`).val() || "").trim());
        if (others.has(match.code)) {
          note.style.color = "#c62828";
          note.textContent = `Duplicate: ${match.code} already on Row ${others.get(match.code)}`;
          return;
        }
        $(`#accode${rowId}`).val(match.code);
        $(`#aname${rowId}`).val(match.label);
        const live = await fetchItemData(match.code, $(`#warehousecode${rowId}`).val() || whCode);
        if (live?.unit) $(`#unit${rowId}`).val(live.unit);
        const curRate = parseFloat(rEl.val()) || 0;
        const liveRate = parseFloat(live?.rate) || 0;
        activeLastRate = liveRate;
        applyRateAlerts(rowId, { effRate: curRate, lastRate: activeLastRate, prate: activePrate });
        const liveStock = parseFloat(live?.stock);
        const curQty = parseFloat(qEl.val()) || 0;
        if (curQty > 0 && liveStock < curQty) {
          tr.setAttribute("data-low-stock", "1");
          tr.style.background = "#fff3e0";
          note.style.color = "#e65100";
          note.textContent = `Low/0 stock (${Number.isNaN(liveStock) ? 0 : liveStock} < ${curQty})`;
        } else {
          tr.removeAttribute("data-low-stock");
          tr.style.background = "#e8f5e9";
          note.style.color = "#2e7d32";
          note.textContent = "Matched";
        }
        recalcPortalTotals(billTotal);
        if (rawBillName) {
          window.postMessage({
            type: "axtron-inline-alias",
            raw: rawBillName,
            size_sig: sizeSpec || "",
            code: match.code,
          }, ORIGIN);
        }
      });
      tdName.appendChild(picker);
    }

    $("#rows").append(div);
    $("#addto").val(nextId);
    if (code && rVal > 0) {
      applyRateAlerts(rowId, { effRate: rVal, lastRate: lastRate || 0, prate: prate || 0 });
    }
    recalcPortalTotals(billTotal);
    return rowId;
  }

  function collectSaveState() {
    const rows = [];
    $('#rows input[id^="accode"]').each(function () {
      const rowId = this.id.replace("accode", "");
      if (!$(`#row${rowId} table`).length) return;
      const rEl = $(`#rate${rowId}`);
      const trEl = rEl.closest("tr");
      rows.push({
        rowId,
        accode: String($(this).val() || "").trim(),
        qty: parseFloat($(`#qty${rowId}`).val()) || 0,
        rate: parseFloat(rEl.val()) || 0,
        belowCost: rEl.attr("data-below-cost") === "1",
        lowStock: trEl.attr("data-low-stock") === "1",
      });
    });
    return {
      vdate: $("#vdate").val(),
      partySelected: $("#acname").val(),
      partyCode: $("#pcode").val(),
      cashrec: parseFloat($("#cashrec").val()) || 0,
      netamount: parseFloat(String($("#netamount").val() || $("#grandtotal").val() || "0").replace(/,/g, "")) || 0,
      billTotal: lastBillTotal,
      smsChecked: $("#sms").is(":checked"),
      rows,
    };
  }

  function installSaveGuard() {
    if (window.__axtronSaveGuardInstalled) return;
    window.__axtronSaveGuardInstalled = true;
    let passing = false;
    const guard = (event) => {
      if (passing) return true;
      const verdict = L.validateSaveState(collectSaveState());
      if (verdict.hardBlock) {
        event.preventDefault();
        event.stopImmediatePropagation();
        const el = document.getElementById(verdict.hardBlock.field);
        el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
        el?.focus?.();
        window.alert(verdict.hardBlock.reason);
        return false;
      }
      if (verdict.warnings.length > 0) {
        const ok = window.confirm(
          "Confirm before Saving:\n\n- " + verdict.warnings.join("\n- "),
        );
        if (!ok) {
          event.preventDefault();
          event.stopImmediatePropagation();
          return false;
        }
      }
      passing = true;
      setTimeout(() => { passing = false; }, 1200);
      return true;
    };
    document.addEventListener("submit", (e) => {
      if (e.target && e.target.id === "form1") guard(e);
    }, true);
    document.addEventListener("click", (e) => {
      if (e.target?.closest?.("#submit")) guard(e);
    }, true);
  }
  installSaveGuard();

  async function preFetchItems(items, warehouse) {
    const out = new Array(items.length).fill(null);
    const jobs = items.map((item, i) => ({
      i,
      prod: resolveOption(item.match, "#pname_s", item.name, item.english_name),
      neededQty: (parseFloat(item.qty) > 0 ? parseFloat(item.qty) : 1),
    }));
    const BATCH = 4;
    for (let start = 0; start < jobs.length; start += BATCH) {
      await Promise.all(
        jobs.slice(start, start + BATCH).map(async (job) => {
          if (!job.prod) return;
          let chosenWh = warehouse;
          let live = await fetchItemData(job.prod.value, chosenWh);
          let stock = parseFloat(live?.stock);
          if (!(stock >= job.neededQty)) {
            for (const alt of MULTAN_WAREHOUSES) {
              if (alt === chosenWh) continue;
              const altLive = await fetchItemData(job.prod.value, alt);
              if (parseFloat(altLive?.stock) >= job.neededQty) {
                chosenWh = alt;
                live = altLive;
                stock = parseFloat(altLive?.stock);
                break;
              }
            }
          }
          out[job.i] = { prod: job.prod, chosenWh, live, stock };
        }),
      );
    }
    return out;
  }

  function addHeaderHelpers(bill) {
    $("#axtron-today-link").remove();
    if (!L.parseBillDate(bill.date)) {
      const a = document.createElement("a");
      a.id = "axtron-today-link";
      a.href = "#";
      a.style.cssText = "font-size:11px;color:#0a6cbf;margin-left:6px;text-decoration:underline;";
      a.textContent = "Set Today";
      a.onclick = (e) => {
        e.preventDefault();
        $("#vdate").val(L.todayDDMMYYYY());
        flashField("#vdate");
        a.remove();
      };
      $("#vdate").after(a);
    }

    $("#axtron-prev-diff").remove();
    const paperPrev = parseFloat(bill.previous_balance);
    if (!Number.isNaN(paperPrev) && bill.previous_balance != null) {
      const erpPrev = parseFloat(String($("#previousbalance").val() || "0").replace(/,/g, "")) || 0;
      if (Math.abs(paperPrev - erpPrev) > 1) {
        const diff = L.round2(paperPrev - erpPrev);
        const div = document.createElement("div");
        div.id = "axtron-prev-diff";
        div.style.cssText = "color:#b26a00;font-size:11px;line-height:1.15;";
        div.textContent = `paper prev: ${paperPrev} (diff ${diff})`;
        $("#previousbalance").after(div);
      }
    }

    $("#axtron-cash-link").remove();
    if (String($("#pcode").val() || "").trim() === "1101" && !(parseFloat($("#cashrec").val()) > 0)) {
      const a = document.createElement("a");
      a.id = "axtron-cash-link";
      a.href = "#";
      a.style.cssText = "font-size:11px;color:#0a6cbf;margin-left:6px;text-decoration:underline;";
      a.textContent = "Fill Cash = Net";
      a.onclick = (e) => {
        e.preventDefault();
        $("#cashrec").val(parseFloat($("#netamount").val()) || 0);
        recalcPortalTotals(lastBillTotal);
        a.remove();
      };
      $("#cashrec").after(a);
    }
  }

  let isFilling = false;

  async function fillBill(bill, warehouse) {
    if (isFilling) return;
    isFilling = true;
    try {
      await _fillBillInner(bill, warehouse);
    } finally {
      isFilling = false;
    }
  }

  async function _fillBillInner(bill, warehouse) {
    if (!(await sessionOk())) throw new Error("Portal session expired - log in again");
    const activeWh = pickDefaultWarehouse(warehouse);
    if (!activeWh) throw new Error("No warehouse available on this page");

    const billTotal = parseFloat(bill.total) || 0;
    lastBillTotal = billTotal;

    const date = L.parseBillDate(bill.date);
    if (date) {
      $("#vdate").val(date);
      flashField("#vdate");
    } else {
      say("Date missing/unclear - enter manually or click Set Today", "warn");
    }
    if (bill.serial_no) {
      $("#bnkno").val(bill.serial_no);
      flashField("#bnkno");
    }

    const remarkBits = [bill.contact_name, bill.margin_notes].filter(Boolean);
    if (remarkBits.length > 0 && !String($("#remarks").val() || "").trim()) {
      $("#remarks").val(remarkBits.join(" | "));
      flashField("#remarks");
    }

    const party = resolveOption(bill.party_match, "#acname", bill.party, bill.party_en);
    let partyFilled = false;
    if (party) {
      setSelect("#acname", party.value);
      await waitAjaxIdle();
      partyFilled = true;
      say(`Party: ${party.label}`, "good");
    } else {
      say(`Party "${bill.party || ""}" unmatched - select in panel or portal`, "warn");
    }

    if (bill.phone && !String($("#mobile").val() || "").trim()) {
      $("#mobile").val(bill.phone);
      flashField("#mobile");
    }

    const items = bill.items || [];
    const prefetched = await preFetchItems(items, activeWh);
    const existingByCode = findExistingRowsByCode();
    const counters = { added: 0, stock_blocked: 0, unmatched: 0 };

    items.forEach((item, i) => {
      const idx = i + 1;
      const qty = parseFloat(item.qty);
      const hasQty = qty > 0 && !Number.isNaN(qty);
      const effRate = item.rate != null ? parseFloat(item.rate) : (
        item.effective_rate != null ? parseFloat(item.effective_rate) : null
      );
      const amount = item.amount != null ? parseFloat(item.amount) : null;
      const pf = prefetched[i];
      const prod = pf?.prod || null;
      const isAmbig = Boolean(item.match?.ambiguous_size && !prod);
      const isDup = Boolean(prod && existingByCode.has(prod.value));

      if (!prod || isDup) {
        counters.unmatched += 1;
        counters.added += 1;
        const mergeRow = isDup ? existingByCode.get(prod.value) : null;
        const status = isDup ? "duplicate" : (isAmbig ? "ambiguous" : "unmatched");
        const statusNote = isDup
          ? `Duplicate (${prod.value})`
          : (isAmbig
            ? "Size missing on bill — pick SKU"
            : (item.match?.price_warning || "Unmatched — pick ERP SKU"));
        appendDirectRow({
          code: "",
          aname: prod ? `${item.name} [DUP: ${prod.label}]` : item.name,
          whCode: activeWh,
          whLabel: warehouseLabel(activeWh),
          unit: "Piece",
          qty: hasQty ? qty : 0,
          rate: effRate,
          amount,
          status,
          statusNote,
          rawBillName: item.name,
          sizeSpec: item.size_spec || "",
          billTotal,
          missingQty: !hasQty,
          mergeTargetRowId: mergeRow,
        });
        say(`Line ${idx}: ${statusNote}`, "warn");
        return;
      }

      const live = pf.live || {};
      const stock = pf.stock;
      const lastRate = parseFloat(live.rate) || parseFloat(item.match?.party_last_rate) || 0;
      const prate = parseFloat(item.match?.prate) || 0;
      const unit = live.unit || "Piece";
      const neededQty = hasQty ? qty : 1;
      const lowStock = !(stock >= neededQty);
      if (lowStock) counters.stock_blocked += 1;
      counters.added += 1;

      const rowId = appendDirectRow({
        code: prod.value,
        aname: prod.label,
        whCode: pf.chosenWh,
        whLabel: warehouseLabel(pf.chosenWh),
        unit,
        qty: hasQty ? qty : 0,
        rate: effRate != null ? effRate : (lastRate > 0 ? lastRate : 0),
        amount,
        status: lowStock ? "low_stock" : (!hasQty ? "missing_qty" : "ok"),
        statusNote: lowStock
          ? `Low/0 stock (${Number.isNaN(stock) ? 0 : stock} < ${neededQty})`
          : (!hasQty ? "Qty missing on bill" : ""),
        rawBillName: item.name,
        sizeSpec: item.size_spec || "",
        billTotal,
        missingQty: !hasQty,
        lastRate,
        prate,
      });
      existingByCode.set(prod.value, rowId);
      const anom = L.classifyRateAnomaly({ effRate, lastRate, prate });
      say(
        `Line ${idx}: ${prod.label} [WH ${pf.chosenWh}]` +
          (anom.lowerThanLast ? ` (lower: last ${lastRate}, bill ${effRate})` : "") +
          (anom.belowCost ? ` (BELOW COST ${prate})` : ""),
        anom.lowerThanLast || anom.belowCost || lowStock ? "warn" : "good",
      );
    });

    const freightSum = L.extractFreightSum(bill);
    if (freightSum > 0) {
      $("#freight").val(freightSum);
      flashField("#freight");
    }
    const cashRec = parseFloat(bill.cash_received);
    if (cashRec > 0) {
      $("#cashrec").val(cashRec);
      flashField("#cashrec");
    }

    recalcPortalTotals(billTotal);
    addHeaderHelpers(bill);

    const formTotal = updateTotalBanner(billTotal);
    if ($("#sms").is(":checked")) {
      say("SMS box is checked — real SMS sends on Save unless unticked.", "warn");
    }
    say(
      `Filled ${counters.added}/${items.length} rows (${counters.stock_blocked} low stock, ${counters.unmatched} need check). Verify and Save.`,
      counters.unmatched === 0 && counters.stock_blocked === 0 ? "good" : "warn",
    );
    window.postMessage({
      type: "axtron-fill-done",
      summary: {
        serial_no: bill.serial_no || "",
        party_filled: partyFilled,
        added: counters.added,
        total_items: items.length,
        stock_blocked: counters.stock_blocked,
        unmatched: counters.unmatched,
        bill_total: billTotal,
        form_total: formTotal,
      },
    }, ORIGIN);
  }

  function readOptions(selector) {
    const out = [];
    $(`${selector} option`).each(function () {
      const value = String($(this).val() || "").trim();
      const label = $(this).text().replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
      if (value && label) out.push({ value, label });
    });
    return out;
  }

  let catalogEmitted = false;
  function announce(includeCatalog) {
    const warehouses = readOptions("#warehose_s");
    const payload = { type: "axtron-filler-ready", warehouses };
    if (includeCatalog || !catalogEmitted) {
      payload.parties = readOptions("#acname").map((o) => ({ code: o.value, label: o.label }));
      payload.products = readOptions("#pname_s").map((o) => ({ code: o.value, label: o.label }));
      catalogEmitted = true;
    }
    window.postMessage(payload, ORIGIN);
  }

  window.addEventListener("message", async (event) => {
    if (event.source !== window || event.origin !== ORIGIN) return;
    const data = event.data || {};
    if (data.type === "axtron-ping") announce(true);
    if (data.type !== "axtron-fill") return;
    if (!data.bill || typeof data.bill !== "object" || !Array.isArray(data.bill.items)) return;
    try {
      await fillBill(data.bill, data.warehouse);
    } catch (error) {
      say(error.message, "warn");
    }
  });

  announce(true);
})();
