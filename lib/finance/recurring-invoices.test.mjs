// Run with: node --test lib/finance/recurring-invoices.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { followingDate, isExample, withExamples } from "./recurring-invoices.ts";

test("a schedule moves on by calendar months and keeps its day after a short month", () => {
  const monthly = { frequency: "monthly", dayOfMonth: 31 };
  assert.equal(followingDate({ ...monthly, nextDate: "2026-12-31" }), "2027-01-31");
  assert.equal(followingDate({ ...monthly, nextDate: "2027-01-31" }), "2027-02-28");
  assert.equal(followingDate({ ...monthly, nextDate: "2027-02-28" }), "2027-03-31");
  assert.equal(followingDate({ frequency: "quarterly", dayOfMonth: 1, nextDate: "2026-12-01" }), "2027-03-01");
  assert.equal(followingDate({ frequency: "yearly", dayOfMonth: 29, nextDate: "2028-02-29" }), "2029-02-28");
});

test("the examples follow the company's own schedules, and a used one shows as saved", () => {
  const [first, second] = withExamples([]);
  const moved = { ...second, nextDate: "2027-04-01", invoicesRaised: 3 };
  const shown = withExamples([moved, { ...first, id: "ri-own" }]);
  assert.deepEqual(shown.map(({ id }) => id), ["ri-own", "ri-1", "ri-2", "ri-3"]);
  assert.equal(shown[2], moved);
  assert.deepEqual(shown.map(isExample), [false, true, true, true]);
});
