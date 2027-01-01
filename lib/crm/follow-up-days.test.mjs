import assert from "node:assert/strict";
import { test } from "node:test";
import { notSunday } from "./follow-up-days.ts";

test("a suggested Sunday becomes Monday, other days stay", () => {
  assert.equal(notSunday("2027-01-03"), "2027-01-04");
  assert.equal(notSunday("2027-01-02"), "2027-01-02");
  assert.equal(notSunday("2027-01-04"), "2027-01-04");
});
