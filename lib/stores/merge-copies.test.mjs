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

test("the trail says a change was not saved when someone else had changed that record first", () => {
  const quote = (status, id = "q1", number = "QT-2026-0101") => ({ id, number, status });
  const log = (id, text) => ({ id, module: "finance", at: "2026-12-27", ts: `2026-12-27T10:00:0${id}Z`, by: "Ann", text });
  const copy = (quotations, trail) => ({ state: { quotations, trail }, version: 0 });
  const other = quote("sent", "q2", "QT-2026-0102");
  const base = copy([quote("sent"), other], [log("1", "Marked quotation QT-2026-0101 sent")]);
  const mine = copy([quote("rejected"), { ...other, status: "accepted" }], [log("3", "Marked quotation QT-2026-0102 accepted"), log("2", "Marked quotation QT-2026-0101 rejected"), ...base.state.trail]);
  const server = copy([quote("invoiced"), other], base.state.trail);
  const merged = mergeCopies("janus.finance.v1", base, mine, server);
  assert.equal(merged.clash, true);
  assert.deepEqual(merged.data.state.quotations.map((row) => row.status), ["invoiced", "accepted"]);
  const trail = ["Marked quotation QT-2026-0102 accepted", "Not saved, as someone else had changed it first: Marked quotation QT-2026-0101 rejected", "Marked quotation QT-2026-0101 sent"];
  assert.deepEqual(merged.data.state.trail.map((line) => line.text), trail);
  // The next save, made on this screen's copy, leaves the line as it is.
  assert.deepEqual(mergeCopies("janus.finance.v1", mine, mine, merged.data).data.state.trail.map((line) => line.text), trail);
});
