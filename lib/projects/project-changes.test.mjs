// Run with: node --test lib/projects/project-changes.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const kept = new Map();
globalThis.window = { localStorage: { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key) } };
const { refreshProjectChanges } = await import("./project-records.ts");
const { useProjectsStore } = await import("../stores/projects-store.ts");
const { setStorePermissions } = await import("../stores/workspace-storage.ts");
// The session is known, so the stores open; nothing here is theirs to load.
setStorePermissions([]);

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
  assert.deepEqual(sent, [["/api/backend/project-records/prj-1/changes", { description: "Add a bay", budget_change: "100.00", day_change: 1, screen_id: "chg-mine" }]]);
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

const line = (drawn) => ({ external_key: "ops", name: "Operations", owner_name: "Asha", allocated_paise: 1000000, drawn_paise: drawn, remaining_paise: 1000000 - drawn });
const move = (id, amount, drawn) => ({ id, line_key: "ops", amount_paise: amount, note: "Project: Bay", booked_on: "2026-10-10", budget: line(drawn) });

test("a project's budget line follows what the server moved for a change and for closing", async () => {
  const { useFinanceStore } = await import("../stores/finance-store.ts");
  useFinanceStore.setState({ budgetLines: [{ id: "ops", name: "Operations", owner: "Asha", allocated: 10000, drawn: 0 }], draws: [], trail: [] });
  useProjectsStore.setState({ projects: [], changes: [], versions: [], closures: [], timesheets: [] });
  const sent = [];
  let reply;
  globalThis.fetch = async (url, init) => {
    if (init?.method !== "POST") return Response.json([]);
    sent.push([String(url).replace("/api/backend", ""), new Headers(init.headers).get("Idempotency-Key"), JSON.parse(init.body)]);
    return Response.json(reply);
  };
  const store = useProjectsStore.getState();
  const drawn = () => useFinanceStore.getState().budgetLines[0].drawn;

  reply = move("1", 100000, 100000);
  assert.equal(await store.addProject({ name: "Bay", client: "Internal", type: "Internal", owner: "Asha", start: "2026-01-01", end: "2026-02-01", budget: 1000, budgetLineId: "ops" }, "Asha"), null);
  const [project] = useProjectsStore.getState().projects;
  assert.equal(sent[0][1], `project:${project.id}`);

  useProjectsStore.setState({ changes: [{ ...legacy("chg-9", "Ravi"), serverId: "9", projectId: project.id, budgetChange: 5000 }] });
  reply = { id: "9", budget_move: move("2", 500000, 600000) };
  assert.equal(await store.decideChange("chg-9", true, "Asha"), null);
  assert.equal(drawn(), 6000);

  // The screen sends what the work cost; the server says what goes back.
  reply = { budget_move: move("3", -90000, 510000) };
  assert.deepEqual(await store.closeProject(project.id, "Asha"), { released: 900 });
  assert.deepEqual(sent.at(-1)[2], { cost: "0.00" });
  assert.equal(drawn(), 5100);
  assert.deepEqual(useFinanceStore.getState().draws.map((d) => d.amount), [-900, 5000, 1000]);
  assert.match(useProjectsStore.getState().closures[0].lines[1].value, /released to the fund line ₹900/);

  // Nothing goes back when the work cost the whole budget, and nothing says it did.
  useProjectsStore.setState({ projects: [{ ...project, id: "prj-over", status: "active" }] });
  reply = { budget_move: null };
  assert.deepEqual(await store.closeProject("prj-over", "Asha"), { released: 0 });
  const { closures, trail } = useProjectsStore.getState();
  assert.doesNotMatch(JSON.stringify([closures.find((c) => c.projectId === "prj-over"), trail[0]]), /released/);
});
