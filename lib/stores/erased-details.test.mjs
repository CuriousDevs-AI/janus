// Run with: node --test lib/stores/erased-details.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const kept = new Map();
const localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key), key: (index) => [...kept.keys()][index] ?? null, get length() { return kept.size; } };
globalThis.window = { localStorage };
const { setStorePermissions, workspaceStorage } = await import("./workspace-storage.ts");
const { withServerState } = await import("../support/ticket-records.ts");

const NAME = "janus.renewals.v1";
const doc = (customerName) => ({ state: { renewals: [{ id: "r-1", customerId: "7", customerName }] }, version: 0 });

test("a copy saved from before an erasure is replaced by what the server kept", async () => {
  // Unsaved edits from before: they are compared with the server's copy as the store loads.
  kept.set(NAME, JSON.stringify(doc("Kavya Shahqa")));
  kept.set(`${NAME}:unsaved`, "1");
  const sent = [];
  globalThis.fetch = async (url, init) => {
    if (init?.method === "PUT") sent.push(JSON.parse(init.body));
    return Response.json({ store_key: NAME, version: init?.method === "PUT" ? 3 : 2, data: doc("[erased]") });
  };
  setStorePermissions(["leads:read_team"]);
  const loaded = await workspaceStorage.getItem(NAME);
  // Only the erased name differs, which is no change of this browser's: nothing is sent.
  assert.equal(sent.length, 0);
  assert.deepEqual(JSON.parse(loaded), doc("[erased]"));
  assert.deepEqual(JSON.parse(kept.get(NAME)), doc("[erased]"));
  assert.equal(kept.has(`${NAME}:unsaved`), false);
});

test("a ticket shows the server's subject and description, not this screen's older copy", () => {
  const row = { external_key: "tck-1", number: "#1012", subject: "[erased] broken lamp", description: "[erased]", customer: null, contact_id: "7", priority: "low", status: "open", assignee: null, resolution: null, raised_on: "2026-12-19", opened_at: "2026-12-19T05:00:00Z", due_at: "2026-12-19T13:00:00Z", resolved_at: null, updated_at: "2026-12-19T05:00:00Z" };
  const screen = { id: "tck-1", conversationId: "conv-1", subject: "Kavya broken lamp", description: "Kavya says call", dueAt: null };
  const shown = withServerState(row, screen);
  assert.equal(shown.subject, "[erased] broken lamp");
  assert.equal(shown.description, "[erased]");
  assert.equal(shown.dueAt, row.due_at);
});
