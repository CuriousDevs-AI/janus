// Run with: node --test lib/stores/new-id.test.mjs
import { mock, test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { mergeCopies } = await import("./merge-copies.ts");
const { useFinanceStore } = await import("./finance-store.ts");
const { useITStore } = await import("./it-store.ts");
const { useFeedbackStore } = await import("./feedback-store.ts");
const { useProjectsStore } = await import("./projects-store.ts");

const copy = (value) => ({ state: JSON.parse(JSON.stringify(value)), version: 0 });

/** What two browsers hold after each adds a record to the same copy, in the same millisecond. */
function added(store, add) {
  const start = store.getState();
  const both = ["Ann", "Bob"].map((who) => {
    store.setState(start, true);
    assert.equal(add(store.getState(), who), null);
    return copy(store.getState());
  });
  store.setState(start, true);
  return [copy(start), ...both];
}

const cases = [
  ["janus.finance.v1", useFinanceStore, "paymentVouchers", (state, who) => state.addPaymentVoucher({ date: "2026-12-27", paidTo: `Shop of ${who}`, amount: 100, mode: "cash", narration: "Tea" }, who)],
  ["janus.it.v1", useITStore, "monitors", (state, who) => state.addMonitor({ name: `Site of ${who}`, kind: "website" }, who)],
  ["janus.feedback.v1", useFeedbackStore, "feedback", (state, who) => state.recordFeedback({ ticketId: `tck-${who}`, rating: 4, comment: `From ${who}`, ticketNumber: `#${who}`, recordedBy: who, date: "2026-12-27" })],
  ["janus.projects.v1", useProjectsStore, "milestones", (state, who) => state.addMilestone({ projectId: "prj-1", name: `Milestone of ${who}`, due: "2027-01-10", amount: 0 })],
];

for (const [name, store, list, add] of cases) {
  test(`two ${list} added in the same millisecond are two records after a merge`, () => {
    mock.timers.enable({ apis: ["Date"], now: new Date("2026-12-27T10:00:00Z") });
    try {
      const [base, ann, bob] = added(store, add);
      const [a, b] = [ann, bob].map((side) => side.state[list].find((row) => !base.state[list].some((old) => old.id === row.id)));
      assert.notEqual(a.id, b.id);
      const { data, clash } = mergeCopies(name, base, bob, ann);
      assert.equal(clash, false);
      const kept = data.state[list].map((row) => row.id);
      assert.ok(kept.includes(a.id) && kept.includes(b.id));
    } finally {
      mock.timers.reset();
    }
  });
}
