import assert from "node:assert/strict";
import { test } from "node:test";
import { changedFields, keepDraft, readDraft } from "./deal-draft.ts";

test("only what was changed is kept", () => {
  const saved = { name: "Racks", amount: "1000.00", stage: "new", nextStep: "" };
  assert.deepEqual(changedFields(saved, { ...saved, amount: "1000" }), {});
  assert.deepEqual(changedFields(saved, { ...saved, stage: "lost", lostReason: "Too costly" }), { stage: "lost", lostReason: "Too costly" });
});

test("a draft is per person and deal, and an empty one is removed", () => {
  const store = new Map();
  globalThis.window = { sessionStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) } };
  keepDraft("1", "9", "form", { stage: "lost" });
  assert.deepEqual(readDraft("1", "9", "form"), { stage: "lost" });
  assert.equal(readDraft("2", "9", "form"), null);
  assert.equal(readDraft("1", "9", "note"), null);
  keepDraft("1", "9", "form", {});
  assert.equal(store.size, 0);
  delete globalThis.window;
});
