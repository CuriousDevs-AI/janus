// Run with: node --test lib/stores/line-tax.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { gstSummary, invoiceTotals, lineTotals } = await import("./finance-store.ts");
const line = (qty, rate, gstRate = 18, more = {}) => ({ item: "Box", hsn: "4819", qty, rate, gstRate, ...more });
const invoice = (lines, sameState = true, more = {}) => ({ id: "1", number: "INV-1", customer: "Asha", customerCompany: "", date: "2026-11-10", dueDate: "2026-12-10", sameState, lines, payments: [], createdBy: "Ann", ...more });

test("totals before saving are the server's to the paisa: each half of the tax is rounded on its line", () => {
  // The server's own figures for these lines (backend core/gst.py).
  assert.deepEqual(invoiceTotals(invoice([line(1, 100.05), line(7, 0.07)])), { taxable: 100.54, cgst: 9.04, sgst: 9.04, igst: 0, total: 118.62 });
  assert.deepEqual(invoiceTotals(invoice([line(1, 1000.05)], false)), { taxable: 1000.05, cgst: 0, sgst: 0, igst: 180.01, total: 1180.06 });
});

test("a half paisa is rounded up, also where a decimal cannot be kept exactly", () => {
  assert.equal(lineTotals(line(1.005, 1), false).taxable, 1.01);
  assert.deepEqual(lineTotals(line(1, 0.5, 5), true), { taxable: 0.5, cgst: 0.01, sgst: 0.01, igst: 0 });
  assert.deepEqual(lineTotals(line(2, 100, 0.25, { discount: 50 }), true), { taxable: 150, cgst: 0.19, sgst: 0.19, igst: 0 });
});

test("the GST screen adds up a saved invoice's own figures", () => {
  const serverTax = { taxable: 100.05, cgst: 9, sgst: 9, igst: 0 };
  const saved = invoice([line(3, 33.35, 18, { serverTax })], true, { serverTax, serverTotal: 118.05 });
  assert.deepEqual(gstSummary("2026-11", [saved], [], [], []).rows, [{ rate: 18, taxable: 100.05, cgst: 9, sgst: 9, igst: 0 }]);
});
