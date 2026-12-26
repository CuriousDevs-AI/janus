// Run with: node --test lib/support/ticket-records.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const kept = new Map();
const localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key), key: (index) => [...kept.keys()][index] ?? null, get length() { return kept.size; } };
globalThis.window = { localStorage };
globalThis.localStorage = localStorage;

const ticket = (n, status) => ({ id: String(n), external_key: `tkt-${n}`, number: `T-${n}`, subject: `Ticket ${n}`, description: null, customer: null, contact_id: null, priority: "medium", status, assignee: null, resolution: null, raised_on: "2026-12-20" });
let answerStore;
const storeAnswered = new Promise((resolve) => { answerStore = resolve; });
globalThis.fetch = async (url) => {
  if (String(url).includes("/workspace-state/")) {
    await storeAnswered;
    return Response.json({ store_key: "janus.crm-records.v1", version: 1, data: { state: { tickets: [] }, version: 1 } });
  }
  return Response.json([ticket(1, "resolved"), ticket(2, "open")]);
};

test("tickets that arrive before the screen's own copy are not lost when it loads", async () => {
  const { setStorePermissions } = await import("../stores/workspace-storage.ts");
  setStorePermissions(["leads:read_team"]);
  const { useAppStore } = await import("../stores/app-store.ts");
  const { syncSupportTickets } = await import("./ticket-records.ts");
  const synced = syncSupportTickets();
  await new Promise((resolve) => setTimeout(resolve, 50));
  answerStore();
  await synced;
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.deepEqual(useAppStore.getState().tickets.map((t) => [t.number, t.status]), [["T-1", "resolved"], ["T-2", "open"]]);
});
