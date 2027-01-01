// Run with: node --test lib/stores/finance-books.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { billDue, billsOf, cashFlowByMonth, contraToBank, creditBeforeGst, gstSummary, profitAndLoss } = await import("./finance-store.ts");
const invoice = (id, date, taxable) => ({ id, date, lines: [], payments: [], serverTax: { taxable, cgst: taxable * 0.09, sgst: taxable * 0.09, igst: 0 }, serverTotal: taxable * 1.18 });
const bill = (vendor, amount, tds = 0, paid = 0) => ({ vendor, amount, tds, date: "2026-12-01", payments: paid ? [{ amount: paid, date: "2026-12-02" }] : [] });

test("a vendor has only its own bills, not those of one that shares its first word", () => {
  const bills = [bill("QA Yarn Mills", 100), bill("QA Power Co", 50), bill("qa yarn  mills ", 10)];
  assert.equal(billsOf("QA Kanpur Packaging", bills).length, 0);
  assert.equal(billsOf("QA Yarn Mills", bills).length, 2);
});

test("what is owed on a bill takes TDS off once", () => {
  assert.equal(billDue(bill("A", 59000, 1000, 58000)), 0);
  assert.equal(billDue(bill("A", 118)), 118);
});

test("profit for a year leaves other years out, but keeps a credit note on last year's invoice", () => {
  const invoices = [invoice("1", "2026-03-31", 100000), invoice("2", "2026-12-01", 200000)];
  const notes = [{ invoiceId: "1", amount: 1180, status: "approved", kind: "credit", date: "2026-12-05" }];
  assert.equal(creditBeforeGst(notes[0], invoices), 1000);
  const thisYear = profitAndLoss(invoices, notes, [], [], (date) => date >= "2026-04-01");
  assert.equal(thisYear.sales, 200000);
  assert.equal(thisYear.profit, 199000);
});

test("a contra entry moves the bank's closing balance", () => {
  const contra = [{ from: "bank", to: "cash", amount: 2000, date: "2026-12-10" }];
  assert.equal(contraToBank(contra), -2000);
  assert.equal(cashFlowByMonth([], [], [], 5000, [], [], contra).at(-1).closing, 3000);
});

test("an approved debit note comes off what is owed, the cost and the GST credit", () => {
  const note = (status, date = "2027-01-05") => ({ amount: 1180, beforeGst: 1000, status, date });
  const noted = (...debitNotes) => ({ ...bill("A", 11800), gst: 1800, debitNotes });
  assert.equal(billDue(noted(note("pending"))), 11800);
  assert.equal(billDue(noted(note("rejected"), note("approved"))), 10620);
  assert.equal(profitAndLoss([], [], [noted(note("approved"))]).billCosts, 9000);
  // On its own date: December keeps the whole bill, January gives back the note's share.
  assert.equal(profitAndLoss([], [], [noted(note("approved"))], [], (date) => date < "2027-01-01").billCosts, 10000);
  assert.deepEqual(["2026-12", "2027-01"].map((month) => gstSummary(month, [], [], [], [noted(note("approved"))]).inputTax), [1800, -180]);
});

test("an opening balance is owed but is no cost", () => {
  const opening = { ...bill("A", 500), opening: true };
  assert.deepEqual([billDue(opening), profitAndLoss([], [], [opening]).billCosts], [500, 0]);
});
