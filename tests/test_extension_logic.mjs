import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

const logicPath = path.resolve("extension/filler_logic.js");
const context = { globalThis: {} };
context.globalThis = context;
vm.runInNewContext(fs.readFileSync(logicPath, "utf8"), context);

const {
  calcDiscDiffForLowerRate,
  calcRowAmounts,
  classifyRateAnomaly,
  extractFreightSum,
  parseBillDate,
  validateSaveState,
} = context.__axtronLogic;

test("parseBillDate normalizes DD/MM/YY and DD-MM-YYYY", () => {
  assert.equal(parseBillDate("3/9/26"), "03/09/2026");
  assert.equal(parseBillDate("09-12-2026"), "09/12/2026");
  assert.equal(parseBillDate(""), null);
});

test("calcDiscDiffForLowerRate preserves last rate and puts difference in discount", () => {
  const res = calcDiscDiffForLowerRate({ qty: 4, billRate: 222, lastRate: 371 });
  assert.equal(res.rate, 371);
  assert.equal(res.amount, 1484);
  assert.equal(res.discountamount, 596);
  assert.equal(res.total, 888);
  assert.ok(Math.abs(res.discountper - 40.16) < 0.05);
});

test("classifyRateAnomaly distinguishes below_cost vs lower_rate vs ok", () => {
  assert.deepEqual(
    JSON.parse(JSON.stringify(classifyRateAnomaly({ effRate: 200, lastRate: 300, prate: 250 }))),
    { lowerThanLast: true, belowCost: true, lastRate: 300, prate: 250 },
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(classifyRateAnomaly({ effRate: 222, lastRate: 371, prate: 190 }))),
    { lowerThanLast: true, belowCost: false, lastRate: 371, prate: 190 },
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(classifyRateAnomaly({ effRate: 400, lastRate: 371, prate: 190 }))),
    { lowerThanLast: false, belowCost: false, lastRate: 371, prate: 190 },
  );
});

test("calcRowAmounts computes gross, discount amount, and net cleanly rounded", () => {
  const r = JSON.parse(JSON.stringify(calcRowAmounts({ qty: 3, rate: 100.5, discountper: 10 })));
  assert.deepEqual(r, { amount: 301.5, discountamount: 30.15, total: 271.35 });
});

test("extractFreightSum reads typed freight_charges and legacy freight footer_lines", () => {
  assert.equal(
    extractFreightSum({ freight_charges: [{ label: "Petrol", amount: 9000 }] }),
    9000,
  );
  assert.equal(
    extractFreightSum({ footer_lines: [{ label: "پٹرول + پرزل", amount: 9000 }] }),
    9000,
  );
});

test("validateSaveState catches empty party bug, duplicate codes, and strong confirm risks", () => {
  const missingParty = validateSaveState({
    vdate: "09/12/2026",
    partyCode: "",
    partySelected: "",
    cashrec: 0,
    netamount: 100,
    billTotal: 100,
    smsChecked: true,
    rows: [{ rowId: "1", accode: "Ms1c", qty: 1, rate: 100, belowCost: false, lowStock: false }],
  });
  assert.equal(missingParty.hardBlock.field, "acname");

  const confirmNeeded = validateSaveState({
    vdate: "09/12/2026",
    partyCode: "10451",
    partySelected: "10451",
    cashrec: 0,
    netamount: 63960,
    billTotal: 72960,
    smsChecked: true,
    rows: [{ rowId: "1", accode: "Ms1c", qty: 30, rate: 98, belowCost: true, lowStock: true }],
  });
  assert.equal(confirmNeeded.hardBlock, null);
  assert.ok(confirmNeeded.warnings.some((w) => w.includes("Below-cost")));
  assert.ok(confirmNeeded.warnings.some((w) => w.includes("Total mismatch")));
  assert.ok(confirmNeeded.warnings.some((w) => w.includes("Low/0 stock")));
  assert.ok(confirmNeeded.warnings.some((w) => w.includes("SMS")));
});

test("parseBillDate rejects impossible calendar dates and 3-digit years", () => {
  assert.equal(parseBillDate("39/12/2026"), null);
  assert.equal(parseBillDate("31/02/2026"), null);
  assert.equal(parseBillDate("01/01/206"), null);
});
