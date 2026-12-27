// Run with: node --test lib/finance/government-numbers.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { challanRows, isRecorded, tdsDueDate } = await import("./government-numbers.ts");
const { useFinanceStore } = await import("../stores/finance-store.ts");
const { getState, setState } = useFinanceStore;
const IRN = "a1".repeat(32);
const invoice = (id) => ({ id, number: `INV-${id}`, customer: "Asha", customerCompany: "", date: "2026-11-10", dueDate: "2026-12-10", sameState: true, lines: [], payments: [], createdBy: "Ann" });
const numbers = (more) => ({ irn: IRN, ackNo: "112610036563310", ackDate: "2026-11-11", ewayBillNo: "", ...more });
const deposit = (more) => ({ month: "2026-10", section: "194C", amount: 500, depositDate: "2026-11-05", bsrCode: "0510032", challanNo: "00123", ...more });
const start = (more) => setState({ trail: [], invoices: [invoice("1"), invoice("2")], eInvoiceStatuses: [], tdsDeposits: [], ...more });

test("the portal's numbers are kept as typed, less spaces, with who recorded them", () => {
  start();
  assert.equal(getState().recordEInvoice("1", numbers({ irn: ` ${IRN.toUpperCase()} `, ewayBillNo: "3210 0123 4567" }), "Ann"), null);
  assert.deepEqual(getState().eInvoiceStatuses, [{ invoiceId: "1", irn: IRN, ackNo: "112610036563310", ackDate: "2026-11-11", ewayBillNo: "321001234567", status: "generated", recordedBy: "Ann" }]);
});

test("numbers that cannot be right are refused and nothing is saved", () => {
  start();
  for (const wrong of [{ irn: "" }, { irn: "abc" }, { irn: "z".repeat(64) }, { ackNo: "12" }, { ackDate: "" }, { ackDate: "2026-02-31" }, { ackDate: "2999-01-01" }, { ackDate: "2026-11-09" }, { ewayBillNo: "12" }]) {
    assert.ok(getState().recordEInvoice("1", numbers(wrong), "Ann"), JSON.stringify(wrong));
  }
  assert.deepEqual(getState().eInvoiceStatuses, []);
});

test("an IRN is one invoice's; one an older Janus made up is not counted and gives way", () => {
  const madeUp = { invoiceId: "2", irn: IRN, ackNo: "1", ackDate: "2026-11-10", status: "generated" };
  start({ eInvoiceStatuses: [madeUp] });
  assert.equal(isRecorded(madeUp), false);
  assert.equal(getState().recordEInvoice("1", numbers(), "Ann"), null);
  assert.match(getState().recordEInvoice("2", numbers(), "Ann"), /another invoice/);
  assert.equal(getState().recordEInvoice("2", numbers({ irn: "b2".repeat(32) }), "Ann"), null);
  assert.equal(getState().eInvoiceStatuses.length, 2);
  getState().removeEInvoice("2", "Ann");
  assert.deepEqual(getState().eInvoiceStatuses.map((status) => status.invoiceId), ["1"]);
});

test("an e-way bill can be recorded without an IRN", () => {
  start();
  assert.equal(getState().recordEInvoice("1", { irn: "", ackNo: "", ackDate: "", ewayBillNo: "321001234567" }, "Ann"), null);
  assert.equal(getState().eInvoiceStatuses[0].status, "pending");
});

test("TDS is due on the 7th of the next month, and on 30 April for March", () => {
  assert.deepEqual(["2026-10", "2026-12", "2027-03"].map(tdsDueDate), ["2026-11-07", "2027-01-07", "2027-04-30"]);
});

test("tax counts as deposited only once deposits for all of it are recorded", () => {
  const bills = [{ date: "2026-10-03", tds: 700.4, tdsSection: "194C" }, { date: "2026-10-20", tds: 300, tdsSection: "194C" }, { date: "2026-12-02", tds: 50 }, { date: "2026-12-03" }];
  const seen = (deposits, today = "2026-11-06") => challanRows(bills, deposits, today).map((row) => [row.month, row.section, row.deducted, row.deposited, row.status]);
  assert.deepEqual(seen([]), [["2026-12", "No section", 50, 0, "due"], ["2026-10", "194C", 1000.4, 0, "due"]]);
  assert.equal(seen([], "2026-11-08")[1][4], "overdue");
  assert.deepEqual(seen([deposit()])[1].slice(3), [500, "part deposited"]);
  assert.equal(seen([deposit()], "2026-11-08")[1][4], "overdue");
  assert.equal(seen([deposit(), deposit({ challanNo: "00124" })], "2026-11-08")[1][4], "deposited");
});

test("a deposit is checked, kept once, and can be removed", () => {
  start();
  for (const wrong of [{ amount: 0 }, { amount: NaN }, { depositDate: "" }, { depositDate: "2999-01-01" }, { depositDate: "2026-09-30" }, { bsrCode: "BSR-1" }, { challanNo: "123" }]) {
    assert.ok(getState().recordTdsDeposit(deposit(wrong), "Ann"), JSON.stringify(wrong));
  }
  assert.equal(getState().recordTdsDeposit(deposit(), "Ann"), null);
  assert.match(getState().recordTdsDeposit(deposit(), "Ann"), /already recorded/);
  assert.equal(getState().tdsDeposits.length, 1);
  assert.equal(getState().tdsDeposits[0].recordedBy, "Ann");
  getState().removeTdsDeposit(getState().tdsDeposits[0].id, "Ann");
  assert.deepEqual(getState().tdsDeposits, []);
});
