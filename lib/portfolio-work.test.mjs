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

test("an approval that waits for someone else is not in the reader's work", () => {
  const raised = { ...notes, kind: "credit_notes_elsewhere", waitingFor: "Meera Iyer" };
  assert.deepEqual(workFor([company([raised])]), []);
  const work = workFor([company([{ ...notes, kind: "credit_notes", waitingFor: null }, raised])]);
  assert.deepEqual(work.map((item) => [item.kind, item.title]), [["approve", "1 credit note waiting"]]);
});
