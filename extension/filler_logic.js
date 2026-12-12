// Pure, DOM-free calculation & validation helpers for Axtron form filling.
// Loaded in Chrome MAIN world before filler.js (and runnable under Node tests).
((root) => {
  const FREIGHT_KEYWORDS = [
    "پیٹرول", "پرزل", "لیبر", "کرایہ", "بلٹی", "مزدوری",
    "freight", "petrol", "labour", "labor", "exp", "delivery", "cartage",
  ];

  function round2(n) {
    return Math.round((Number(n) || 0) * 100) / 100;
  }

  function parseBillDate(text) {
    const m = /^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2}|\d{4})$/.exec(String(text || "").trim());
    if (!m) return null;
    const day = Number(m[1]);
    const month = Number(m[2]);
    const yearStr = m[3].length === 2 ? `20${m[3]}` : m[3];
    const year = Number(yearStr);
    if (month < 1 || month > 12 || day < 1 || day > 31) return null;
    const dt = new Date(Date.UTC(year, month - 1, day));
    if (dt.getUTCFullYear() !== year || dt.getUTCMonth() !== month - 1 || dt.getUTCDate() !== day) {
      return null;
    }
    return `${String(day).padStart(2, "0")}/${String(month).padStart(2, "0")}/${yearStr}`;
  }

  function todayDDMMYYYY(now = new Date()) {
    const d = String(now.getDate()).padStart(2, "0");
    const m = String(now.getMonth() + 1).padStart(2, "0");
    return `${d}/${m}/${now.getFullYear()}`;
  }

  function calcRowAmounts({ qty, rate, discountper = 0, discountamount = null }) {
    const q = Number(qty) || 0;
    const r = Number(rate) || 0;
    const amount = round2(q * r);
    let dAmt = 0;
    if (discountamount != null && discountamount !== "") {
      dAmt = round2(Number(discountamount) || 0);
    } else {
      const dPer = Number(discountper) || 0;
      dAmt = round2((amount * dPer) / 100);
    }
    return { amount, discountamount: dAmt, total: round2(amount - dAmt) };
  }

  function calcDiscDiffForLowerRate({ qty, billRate, lastRate }) {
    const q = Number(qty) || 0;
    const bRate = Number(billRate) || 0;
    const lRate = Number(lastRate) || 0;
    const amount = round2(q * lRate);
    const targetNet = round2(q * bRate);
    const diff = round2(amount - targetNet);
    const discountamount = diff > 0 ? diff : 0;
    const discountper = amount > 0 ? round2((discountamount / amount) * 100) : 0;
    return {
      rate: round2(lRate),
      amount,
      discountper,
      discountamount,
      total: round2(amount - discountamount),
    };
  }

  function classifyRateAnomaly({ effRate, lastRate, prate = 0 }) {
    const eff = effRate != null && !Number.isNaN(Number(effRate)) ? Number(effRate) : null;
    const last = Number(lastRate) || 0;
    const cost = Number(prate) || 0;
    const lowerThanLast = eff != null && eff > 0 && last > 0 && eff < last;
    const belowCost = eff != null && eff > 0 && cost > 0 && eff < cost;
    return { lowerThanLast, belowCost, lastRate: last, prate: cost };
  }

  function extractFreightSum(bill) {
    const typed = Array.isArray(bill?.freight_charges) ? bill.freight_charges : [];
    if (typed.length > 0) {
      return round2(typed.reduce((sum, f) => sum + (Number(f?.amount) || 0), 0));
    }
    const legacy = Array.isArray(bill?.footer_lines) ? bill.footer_lines : [];
    return round2(
      legacy.reduce((sum, f) => {
        const label = String(f?.label || "").toLowerCase();
        const amt = Number(f?.amount) || 0;
        if (amt > 0 && FREIGHT_KEYWORDS.some((kw) => label.includes(kw))) {
          return sum + amt;
        }
        return sum;
      }, 0),
    );
  }

  function validateSaveState(state) {
    const rows = Array.isArray(state?.rows) ? state.rows : [];
    if (!String(state?.partySelected || "").trim() || !String(state?.partyCode || "").trim()) {
      return {
        hardBlock: {
          field: "acname",
          reason: "Select Party Name before Saving (portal checkgrandtotal misses empty party).",
        },
        warnings: [],
      };
    }
    if (!parseBillDate(state?.vdate)) {
      return {
        hardBlock: { field: "vdate", reason: "Enter a valid Vr. Date (DD/MM/YYYY) before Saving." },
        warnings: [],
      };
    }
    const seen = new Set();
    for (const row of rows) {
      const code = String(row?.accode || "").trim();
      if (!code) {
        return {
          hardBlock: {
            rowId: row.rowId,
            field: `inline-${row.rowId}`,
            reason: `Row ${row.rowId}: Pick an ERP product (or Remove the row) before Saving.`,
          },
          warnings: [],
        };
      }
      if (seen.has(code)) {
        return {
          hardBlock: {
            rowId: row.rowId,
            field: `inline-${row.rowId}`,
            reason: `Row ${row.rowId}: Duplicate product "${code}" — Merge with earlier row or Remove.`,
          },
          warnings: [],
        };
      }
      seen.add(code);
      if (!(Number(row?.qty) > 0)) {
        return {
          hardBlock: {
            rowId: row.rowId,
            field: `qty${row.rowId}`,
            reason: `Row ${row.rowId}: Enter Qty > 0 before Saving.`,
          },
          warnings: [],
        };
      }
    }
    if (rows.length === 0) {
      return { hardBlock: { field: "pname_s", reason: "Add at least 1 product row before Saving." }, warnings: [] };
    }
    if (String(state?.partyCode).trim() === "1101" && !(Number(state?.cashrec) > 0)) {
      return {
        hardBlock: { field: "cashrec", reason: "CASH IN HAND (1101) requires Cash Received > 0." },
        warnings: [],
      };
    }

    const warnings = [];
    const belowCostRows = rows.filter((r) => r.belowCost).map((r) => r.rowId);
    if (belowCostRows.length > 0) {
      warnings.push(`Below-cost rate on row(s) ${belowCostRows.join(", ")} — confirm before saving below cost`);
    }
    const lowStockRows = rows.filter((r) => r.lowStock).map((r) => r.rowId);
    if (lowStockRows.length > 0) {
      warnings.push(`Low/0 stock on row(s) ${lowStockRows.join(", ")}`);
    }
    const billTot = Number(state?.billTotal) || 0;
    const netAmt = Number(state?.netamount) || 0;
    if (billTot > 0 && Math.abs(billTot - netAmt) > 1) {
      warnings.push(
        `Total mismatch: Bill Rs. ${billTot} vs Form Rs. ${netAmt} (Diff Rs. ${Math.abs(billTot - netAmt).toFixed(0)})`,
      );
    }
    if (state?.smsChecked) {
      warnings.push("SMS checkbox is checked — real SMS will be sent to customer mobile");
    }
    return { hardBlock: null, warnings };
  }

  root.__axtronLogic = {
    round2,
    parseBillDate,
    todayDDMMYYYY,
    calcRowAmounts,
    calcDiscDiffForLowerRate,
    classifyRateAnomaly,
    extractFreightSum,
    validateSaveState,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
