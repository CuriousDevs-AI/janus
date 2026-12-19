// Run with: node --test lib/portfolio-work.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";

// work.ts imports through "@/", which Node does not know.
const root = new URL("../", import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    if (!specifier.startsWith("@/")) return next(specifier, context);
    const file = [".ts", ".tsx", "/index.ts"].map((end) => new URL(specifier.slice(2) + end, root)).find((url) => existsSync(url));
    return next(file?.href ?? specifier, context);
  },
});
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
