// Run with: node --test lib/finance/ledger-records.test.mjs
import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { EXAMPLE_ASSETS, besideExamples, isExampleRecord, journalProblem } = await import("./ledger-records.ts");
const { useFinanceStore } = await import("../stores/finance-store.ts");
const { usePeriodLockStore } = await import("../stores/period-lock-store.ts");
const { mergeCopies } = await import("../stores/merge-copies.ts");

const state = () => useFinanceStore.getState();
const start = state();
const LINES = [{ account: "Insurance expense", debit: 120.1, credit: 0 }, { account: "Cash & bank", debit: 0, credit: 120.1 }];
const saved = () => JSON.parse(JSON.stringify(useFinanceStore.persist.getOptions().partialize(state())));
const copy = () => ({ state: saved(), version: 0 });
beforeEach(() => {
  usePeriodLockStore.setState({ lockedThrough: null });
  useFinanceStore.setState({ ...start, trail: [], bills: [{ id: "b-1", number: "BILL-1", vendor: "Shop", amount: 1000, payments: [] }], invoices: [{ id: "i-1", number: "INV-1", customer: "Asha", customerId: "7", lines: [], payments: [] }] }, true);
});

test("each of the four is among what is saved, with a line in the trail", () => {
  assert.equal(state().addFixedAsset({ name: "Van", category: "Vehicles", purchaseDate: "2026-04-01", cost: 100, usefulLifeYears: 5, depMethod: "SLM", salvageValue: 0, notes: "" }, "Ann"), null);
  assert.equal(state().raiseDebitNote({ billId: "b-1", amount: 100, reason: "Short" }, "Ann"), null);
  assert.equal(state().postJournalEntry({ date: "2026-12-01", narration: "Insurance", lines: LINES }, "Ann"), null);
  assert.equal(state().recordReminder({ invoiceId: "i-1", method: "phone", note: "Pays Friday" }, "Ann"), null);
  const kept = saved();
  assert.deepEqual(["fixedAssets", "debitNotes", "journalEntries", "paymentReminders"].map((list) => kept[list].length), [1, 1, 1, 1]);
  assert.equal(kept.trail.length, 4);
  assert.deepEqual([kept.paymentReminders[0].customer, kept.paymentReminders[0].customerId], ["Asha", "7"]);
});

test("a debit note is approved once, by someone else, and is not above its bill", () => {
  assert.match(state().raiseDebitNote({ billId: "b-1", amount: 1000.5, reason: "Short" }, "Ann"), /less than that/);
  state().raiseDebitNote({ billId: "b-1", amount: 100, reason: "Short" }, "Ann");
  const [{ id }] = state().debitNotes;
  assert.match(state().approveDebitNote(id, "Ann"), /other than/);
  assert.equal(state().approveDebitNote(id, "Bob"), null);
  assert.match(state().approveDebitNote(id, "Cat"), /already approved/);
});

test("a journal entry balances to the paisa and stays out of a locked period", () => {
  assert.equal(journalProblem([{ account: "A", debit: 0.1, credit: 0 }, { account: "B", debit: 0.2, credit: 0 }, { account: "C", debit: 0, credit: 0.3 }]), null);
  assert.match(journalProblem([{ account: "A", debit: 10, credit: 0 }, { account: "B", debit: 0, credit: 9.99 }]), /equal/);
  assert.match(journalProblem([{ account: "", debit: 10, credit: 0 }, { account: "B", debit: 0, credit: 10 }]), /Choose an account/);
  assert.match(journalProblem([{ account: "A", debit: 10, credit: 10 }]), /one amount/);
  usePeriodLockStore.setState({ lockedThrough: "2026-11-30" });
  assert.match(state().postJournalEntry({ date: "2026-11-15", narration: "Late", lines: LINES }, "Ann"), /locked/);
  assert.equal(state().journalEntries.length, 0);
});

test("two people reversing one entry at once leave one reversal", () => {
  state().postJournalEntry({ date: "2026-12-01", narration: "Insurance", lines: LINES }, "Ann");
  const base = copy();
  const opened = state();
  const [{ id, number }] = opened.journalEntries;
  const [ann, bob] = ["Ann", "Bob"].map((who) => {
    useFinanceStore.setState(opened, true);
    assert.equal(state().reverseJournalEntry(id, who), null);
    return copy();
  });
  assert.match(state().reverseJournalEntry(id, "Bob"), /already reversed/);
  const merged = mergeCopies("janus.finance.v1", base, bob, ann);
  assert.deepEqual([merged.clash, merged.refused.length, merged.renumberings], [false, 1, []]);
  const rows = merged.data.state.journalEntries;
  assert.deepEqual([rows.length, rows.filter((row) => row.reversalOf === id).length, rows.find((row) => row.number === number).reversed], [2, 1, true]);
  assert.equal(merged.data.state.trail.filter((line) => line.text.startsWith("Not saved")).length, 1);
});

test("two people posting at once get two numbers", () => {
  const base = copy();
  const opened = state();
  const [ann, bob] = ["Ann", "Bob"].map((who) => {
    useFinanceStore.setState(opened, true);
    state().postJournalEntry({ date: "2026-12-01", narration: `Of ${who}`, lines: LINES }, who);
    return copy();
  });
  const rows = mergeCopies("janus.finance.v1", base, bob, ann).data.state.journalEntries;
  assert.equal(new Set(rows.map((row) => row.number)).size, 2);
});

test("the examples are counted only while there is nothing else, and never as the company's own", () => {
  const van = { ...EXAMPLE_ASSETS[0], id: "fa-own" };
  assert.deepEqual(besideExamples([], EXAMPLE_ASSETS).counted, EXAMPLE_ASSETS);
  const { shown, counted } = besideExamples([van], EXAMPLE_ASSETS);
  assert.deepEqual([shown.length, counted], [6, [van]]);
  assert.deepEqual([isExampleRecord(van), isExampleRecord(EXAMPLE_ASSETS[0])], [false, true]);
});
