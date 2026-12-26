// Run with: node --test lib/finance/place-of-supply.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { customerRecord, isSameState, stateOf } = await import("./place-of-supply.ts");

test("a state comes from the GSTIN first, then the address, and is never guessed", () => {
  assert.equal(stateOf({ gstin: "29", state: "Kerala" }), "Karnataka");
  assert.equal(stateOf({ gstin: "", state: " new delhi " }), "Delhi");
  assert.equal(stateOf({ state: "Somewhere" }), null);
  assert.equal(stateOf(undefined), null);
  assert.equal(isSameState("Kerala", "Kerala"), true);
  assert.equal(isSameState("Kerala", "Karnataka"), false);
  assert.equal(isSameState("Kerala", null), null);
  assert.equal(isSameState(null, null), null);
});

test("a customer is found by company, then by contact, and not when two fit", () => {
  const row = (id, company, contactName) => ({ id, company, contactName, name: company });
  const customers = [row("1", "Asha Works", "Asha"), row("2", "Asha Works", "Ravi"), row("3", "Side Mills", "Meena")];
  assert.equal(customerRecord(customers, "ravi", " asha works ")?.id, "2");
  assert.equal(customerRecord(customers, "Someone", "Asha Works"), undefined);
  assert.equal(customerRecord(customers, "Someone", "Side Mills")?.id, "3");
  assert.equal(customerRecord(customers, "Meena", "")?.id, "3");
  assert.equal(customerRecord(customers, "side mills", "")?.id, "3");
  assert.equal(customerRecord([row("4", "", "")], "", ""), undefined);
});
