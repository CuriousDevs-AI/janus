// Run with: node --test lib/support/sla.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { minutesLeft, slaStateAt, timeLeft } = await import("./sla.ts");
const now = Date.parse("2027-01-02T10:00:00Z");
const due = (minutes, status = "open") => ({ status, dueAt: new Date(now + minutes * 60_000).toISOString() });

test("the time left counts down, and a missed one is late", () => {
  assert.equal(minutesLeft(due(200), now), 200);
  assert.equal(minutesLeft(due(200), now + 60_000), 199);
  assert.deepEqual([due(200), due(60), due(0), due(-5)].map((t) => slaStateAt(t, now)), ["on track", "due soon", "breached", "breached"]);
  assert.deepEqual([due(200), due(0), due(-65), due(-3 * 1440)].map((t) => timeLeft(t, now)), ["3h 20m left", "Due now", "1h 5m late", "3d late"]);
});

test("a solved ticket, or one without a due time, has no clock", () => {
  for (const ticket of [due(-5, "resolved"), due(-5, "closed"), { status: "open" }]) {
    assert.equal(slaStateAt(ticket, now), "none");
    assert.equal(timeLeft(ticket, now), "—");
  }
});
