// Run with: node --test lib/stores/server-owned.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { mergeServerOwned } = await import("./server-owned.ts");
const line = (id, ts) => ({ id, module: "finance", at: "2026-12-27", ts, by: "Ann", text: id });

test("a saved trail is shown again, less lines from when demo records were on real accounts", () => {
  const saved = { trail: [line("new", "2026-12-27T10:00:00.000Z"), line("demo", "2026-10-28T10:00:00.000Z"), line("no time")], invoices: ["old"], vouchers: ["v"] };
  const shown = mergeServerOwned(["invoices"])(saved, { trail: [], invoices: ["server"], vouchers: [] });
  assert.deepEqual([shown.trail.map((entry) => entry.id), shown.invoices, shown.vouchers], [["new"], ["server"], ["v"]]);
  // A store without a trail does not get one.
  assert.deepEqual(mergeServerOwned(["rate"])({ rate: 5 }, { rate: 2 }), { rate: 2 });
});
