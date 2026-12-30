// Run with: node --test lib/portfolio-work.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "./test-imports.mjs";

const { workFor } = await import("../features/portfolio/lib/work.ts");

const company = (approvals) => ({
  id: "1", name: "Malhotra Textiles", approvals, attention: [], compliance: [], complianceGaps: [], complianceSetUp: true,
  documents: [], money: null, people: null, tds: null, gst: null, payroll: null, cash: null, delivery: null, support: null, stock: null, intercompany: null,
});
const notes = { label: "Credit notes", one: "Credit note", count: 1, to: "/workspace/finance-accounting?view=credit-notes" };

test("money, support and stock items open their own list, not the Portfolio", () => {
  const money = { overdue: "100", overdueInvoices: 1, ageing: { over60: "0" }, payableLate: "90", payableDueThisWeek: "10" };
  const work = workFor([{ ...company([]), money, support: { urgent: 1, escalated: 0, olderThanWeek: 0 }, stock: { belowReorder: 1, expiringBatches: 0 } }]);
  assert.deepEqual(Object.fromEntries(work.map((item) => [item.kind, item.to])), {
    collect: "/workspace/finance-accounting?view=receivables&workspace=finance-accounting",
    pay: "/workspace/finance-accounting?view=payables&workspace=finance-accounting",
    support: "/workspace/customer-support?view=tickets&workspace=customer-support",
    stock: "/workspace/operations-inventory?workspace=operations-inventory",
  });
  // Late and still to come are apart: 90 late, 10 more, never the late ones again.
  assert.match(work.find((item) => item.kind === "pay").detail, /10 more falls due/);
});

test("an approval that waits for someone else is not in the reader's work", () => {
  const raised = { ...notes, kind: "credit_notes_elsewhere", waitingFor: "Meera Iyer" };
  assert.deepEqual(workFor([company([raised])]), []);
  const work = workFor([company([{ ...notes, kind: "credit_notes", waitingFor: null }, raised])]);
  assert.deepEqual(work.map((item) => [item.kind, item.title]), [["approve", "1 credit note waiting"]]);
});
