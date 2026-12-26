// Run with: node --test lib/stores/numbering.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { nextInSeries, nextNumber } = await import("./numbering.ts");

test("a document's number has its date's year and follows the highest used, not the count", () => {
  const rows = [{ number: "PV-2026-0140" }, { number: "PV-2026-0102" }];
  assert.equal(nextNumber("PV", [], "2026-12-31"), "PV-2026-0101");
  assert.equal(nextNumber("PV", rows, "2027-01-01"), "PV-2027-0141");
  assert.equal(nextInSeries([], 1002), 1002);
  assert.equal(nextInSeries([{ number: "INC-1009" }, {}], 1002), 1010);
});
