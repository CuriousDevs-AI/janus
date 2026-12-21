// Run with: node --test lib/projects/project-changes.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const kept = new Map();
globalThis.window = { localStorage: { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key) } };
const { refreshProjectChanges } = await import("./project-records.ts");
const { useProjectsStore } = await import("../stores/projects-store.ts");

const legacy = (id, requestedBy) => ({ id, projectId: "prj-1", description: "Add a bay", budgetChange: 100, dayChange: 1, status: "pending", requestedBy });

test("changes come from the server, and one asked for on this screen alone is sent there by the person who asked", async () => {
  useProjectsStore.setState({ changes: [legacy("chg-mine", "Asha"), legacy("chg-theirs", "Ravi")] });
  const sent = [];
  const server = [{ id: "7", project_key: "prj-1", description: "From the API", budget_change: "-50.00", day_change: 0, status: "approved", requested_by_name: "Ravi", decided_by_name: "Asha" }];
  globalThis.fetch = async (url, init) => {
    const path = String(url);
    if (init?.method === "POST") {
      sent.push([path, JSON.parse(init.body)]);
      const row = { id: "8", project_key: "prj-1", description: "Add a bay", budget_change: "100.00", day_change: 1, status: "pending", requested_by_name: "Asha", decided_by_name: null };
      server.unshift(row);
      return Response.json(row, { status: 201 });
    }
    if (path.endsWith("/project-records/changes")) return Response.json(server);
    return Response.json([{ external_key: "prj-1" }]);
  };
  await refreshProjectChanges("Asha");
  assert.deepEqual(sent, [["/api/backend/project-records/prj-1/changes", { description: "Add a bay", budget_change: "100.00", day_change: 1 }]]);
  const changes = useProjectsStore.getState().changes;
  assert.deepEqual(changes.map((c) => [c.id, c.serverId, c.status, c.requestedBy]), [
    ["chg-mine", "8", "pending", "Asha"],
    ["chg-7", "7", "approved", "Ravi"],
    // Someone else's waits for them: it is not sent in their name.
    ["chg-theirs", undefined, "pending", "Ravi"],
  ]);
  assert.equal(changes[1].budgetChange, -50);
});

test("a change without a server record is not decided on this screen", async () => {
  useProjectsStore.setState({ changes: [legacy("chg-old", "Ravi")] });
  globalThis.fetch = async () => assert.fail("nothing is sent");
  const problem = await useProjectsStore.getState().decideChange("chg-old", true, "Asha");
  assert.match(problem, /Ravi can send it again/);
  assert.equal(useProjectsStore.getState().changes[0].status, "pending");
});
