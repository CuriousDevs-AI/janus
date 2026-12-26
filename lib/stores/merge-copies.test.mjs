// Run with: node --test lib/stores/merge-copies.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { changesOnly, mergeCopies } = await import("./merge-copies.ts");

/** The same numbers on every run, so a failure can be repeated. */
function numbers(seed) {
  let value = seed;
  return (below) => { value = (value * 1103515245 + 12345) % 2147483648; return Math.floor((value / 2147483648) * below); };
}
const copy = (value) => JSON.parse(JSON.stringify(value));

/** A few changes a person could make: rows added at either end, changed, removed or moved, and a setting changed. */
function changed(state, next, who) {
  const now = copy(state);
  for (let n = next(5); n > 0; n -= 1) {
    const row = { id: `${who}-${n}`, name: who };
    const at = next(now.milestones.length);
    const act = next(who === "mine" ? 5 : 4);
    if (act === 0) now.milestones.unshift(row);
    else if (act === 1) now.milestones.push(row);
    else if (act === 2) now.milestones[at].name = who;
    // The first row stays: new rows are put above it, and a copy without it could not say so.
    else if (act === 3) now.milestones = now.milestones.filter((row, index) => index !== at || row.id === "m-0");
    else now.milestones.push(now.milestones.splice(at, 1)[0]);
  }
  if (next(2)) now.trail.unshift({ id: `${who}-t`, ts: `2026-12-27T10:0${next(9)}:00Z`, text: who });
  if (next(3) === 0) now.settings.rate = next(100);
  if (next(3) === 0) now.tags = [...now.tags, who];
  return now;
}

test("keeping only the changes merges to the same as keeping the whole copies", () => {
  const rows = (name) => Array.from({ length: 6 }, (_, n) => ({ id: `${name}-${n}`, name: "start" }));
  const start = { milestones: rows("m"), trail: [{ id: "t-0", ts: "2026-12-27T09:00:00Z", text: "start" }], settings: { rate: 1 }, tags: ["a", "b"], untouched: rows("u") };
  for (let seed = 1; seed <= 2000; seed += 1) {
    const next = numbers(seed * 7919);
    const wrap = (state) => ({ state, version: 0 });
    const [base, mine] = [wrap(start), wrap(changed(start, next, "mine"))];
    const few = changesOnly(base, mine);
    for (const server of [base, wrap(changed(start, next, "theirs"))])
      assert.deepEqual(mergeCopies("janus.projects.v1", few.base, few.mine, copy(server)), mergeCopies("janus.projects.v1", base, mine, copy(server)), `seed ${seed}`);
    assert.equal(JSON.stringify(few).includes("u-1"), false);
  }
});
