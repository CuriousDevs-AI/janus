// Run with: node --test lib/stores/hr-server-sync.test.mjs
import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import "../test-imports.mjs";

// Each page load gets modules of its own, as in a browser.
let loads = 0;
registerHooks({
  resolve(specifier, context, next) {
    const found = next(specifier, context);
    return loads && found.url.startsWith("file:") && !found.url.includes("node_modules") ? { ...found, url: `${found.url.split("?")[0]}?page=${/\?page=(\d+)/.exec(context.parentURL ?? "")?.[1] ?? loads}` } : found;
  },
});

const storage = () => {
  const map = new Map();
  return { map, getItem: (key) => map.get(key) ?? null, setItem: (key, value) => map.set(key, value), removeItem: (key) => map.delete(key), key: (index) => [...map.keys()][index] ?? null, get length() { return map.size; } };
};
const { toast } = await import("sonner");
const told = [];
toast.warning = (text) => told.push(text);
toast.error = toast.warning;
toast.success = () => {};

/** Each company's server records by kind; `session` is who the browser is signed in as. */
let server;
let session;
let hr;
let browser;
let fired;
globalThis.fetch = async (url, init) => {
  const { pathname, searchParams } = new URL(url, "http://janus.invalid");
  const [tenant, person] = session.split(":");
  const moved = searchParams.get("company") !== tenant || searchParams.get("person") !== person;
  if (moved) return Response.json({ error: { code: "session_moved", message: "moved" } }, { status: 409 });
  const held = (server[tenant] ??= {});
  if (pathname.endsWith("/seed")) {
    for (const [kind, items] of Object.entries(JSON.parse(init.body).records)) held[kind] ??= items.map((data) => ({ kind, key: data.id, version: 1, data }));
  } else if (init?.method === "PUT") {
    const [kind, key] = pathname.split("/").slice(-2);
    const record = { kind, key, version: 1, data: JSON.parse(init.body).data };
    held[kind] = [...(held[kind] ?? []).filter((item) => item.key !== key), record];
    return Response.json(record);
  }
  return Response.json({ me: null, admin: hr, seeded: true, records: hr ? held : {} });
};

/** Opens Janus's HR in a tab: `tab` is its sessionStorage. Reloads while the page says it must. */
async function open(owner, { tab = storage(), who = owner, pull = true, only = false } = {}) {
  for (let tries = 1; ; tries += 1) {
    assert.ok(tries < 4, "the page reloads for ever");
    loads += 1;
    globalThis.window = { localStorage: browser, sessionStorage: tab, dispatchEvent: (event) => fired.push(event.type) };
    const sync = await import("./hr-server-sync.ts");
    const { useHrPeopleStore } = await import("./hr-people-store.ts");
    const company = await import("../company/live-company.ts");
    const shown = () => useHrPeopleStore.getState().employees.map((item) => item.name);
    const before = shown();
    tab.setItem("janus.session.v1", JSON.stringify({ tenant: { id: who.split(":")[0] } }));
    if (company.rememberSession(who.split(":")[0], who, only)) continue;
    if (pull) await sync.pull();
    return { sync, shown, before, store: useHrPeopleStore };
  }
}
const people = (...names) => JSON.stringify({ state: { employees: names.map((name) => ({ id: name.toLowerCase(), name })) }, version: 3 });
const PEOPLE = "janus.hr-people-demo";
const names = (tenant) => (server[tenant]?.employee ?? []).map((item) => item.data.name);
const everything = () => JSON.stringify([...browser.map]);

beforeEach(() => {
  server = {};
  hr = true;
  session = "1:10";
  browser = storage();
  fired = [];
  told.length = 0;
});
/** A browser holding records company 1's server never got. */
const own = () => {
  browser.setItem(`${PEOPLE}:of:1`, people("Asha"));
  browser.setItem("janus.live-tenant", "1");
};
/** The same from before the copies had a company, last in company 1. */
const old = (...names) => {
  browser.setItem(PEOPLE, people(...(names.length ? names : ["Asha"])));
  browser.setItem("janus.live-tenant", "1");
};

test("one company in one browser: what only the browser has is uploaded once", async () => {
  old();
  const page = await open("1:10", { only: true });
  assert.deepEqual(names("1"), ["Asha"]);
  assert.deepEqual(page.shown(), ["Asha"]);
  assert.deepEqual(told, []);
  // A new record is saved, and is there on the next page.
  page.store.setState((state) => ({ employees: [...state.employees, { id: "ravi", name: "Ravi" }] }));
  assert.deepEqual((await open("1:10", { pull: false })).shown(), ["Asha", "Ravi"]);
});

test("in another company, one's records are neither shown nor uploaded, and are given back in their own", async () => {
  own();
  session = "2:10";
  const there = await open("2:10");
  assert.deepEqual(there.shown(), []);
  assert.deepEqual(there.before, []);
  assert.deepEqual(names("2"), []);
  // The other company's own work does not replace them.
  there.store.setState({ employees: [{ id: "bina", name: "Bina" }] });
  assert.equal(everything().includes("Asha"), true);
  session = "1:10";
  const back = await open("1:10");
  assert.deepEqual(back.shown(), ["Asha"]);
  assert.deepEqual(names("1"), ["Asha"]);
  assert.equal(JSON.stringify(server[2]).includes("Asha"), false);
  assert.equal(JSON.stringify(server[1]).includes("Bina"), false);
  assert.deepEqual(told, []);
});

test("someone else's sign-in in another company does not see them; another HR admin of their own may upload them", async () => {
  own();
  session = "2:20";
  assert.deepEqual((await open("2:20")).shown(), []);
  session = "1:11";
  await open("1:11");
  assert.deepEqual(names("1"), ["Asha"]);
});

test("someone of the same company who is not HR does not replace them", async () => {
  own();
  hr = false;
  session = "1:12";
  assert.deepEqual((await open("1:12")).shown(), []);
  assert.deepEqual(names("1"), []);
  hr = true;
  session = "1:10";
  const page = await open("1:10");
  assert.deepEqual(names("1"), ["Asha"]);
  assert.deepEqual(page.shown(), ["Asha"]);
  assert.equal(everything().includes("aside"), false);
});

/** What HR is asked about old records on this page, if anything. */
const asked = (page) => page.sync.useOlderRecords.getState().found;
const record = (kind, data) => ({ kind, key: data.id, version: 1, data });
const LEAVE = { id: "leave-9", employeeId: "asha" };
/** Old copies with an employee and a leave request. */
const oldWithLeave = () => {
  old();
  browser.setItem(PEOPLE, JSON.stringify({ state: { employees: [{ id: "asha", name: "Asha" }], leaveRequests: [LEAVE] }, version: 3 }));
};

test("two companies, everything already on the server: the old copy goes, and nobody is asked", async () => {
  oldWithLeave();
  server = { 1: { employee: [record("employee", { id: "asha", name: "Asha", title: "Lead" })], leave: [record("leave", LEAVE)] } };
  const page = await open("1:10");
  assert.equal(asked(page), null);
  assert.deepEqual(page.shown(), ["Asha"]);
  assert.equal([...browser.map.keys()].some((key) => key.includes("unknown") || key === PEOPLE), false);
  assert.deepEqual(told, []);
});

test("two companies, something missing: not shown or uploaded, and asked; Not now changes nothing", async () => {
  oldWithLeave();
  server = { 1: { employee: [record("employee", { id: "asha", name: "Asha" })] } };
  const page = await open("1:10");
  assert.deepEqual(asked(page), { employees: 0, others: 1, canAdd: true });
  assert.equal(server[1].leave, undefined);
  const kept = everything();
  page.sync.useOlderRecords.setState({ found: null }); // Not now
  // Reading again, as HR does every minute, does not ask again; the next page does.
  await page.sync.pull();
  assert.equal(asked(page), null);
  assert.equal(everything(), kept);
  assert.deepEqual(asked(await open("1:10")), { employees: 0, others: 1, canAdd: true });
});

test("two companies, something missing: Add uploads it and the old copy goes", async () => {
  oldWithLeave();
  const page = await open("1:10");
  assert.deepEqual(asked(page), { employees: 1, others: 1, canAdd: true });
  assert.deepEqual(page.shown(), []);
  assert.equal(await page.sync.addOlderRecords(), null);
  assert.deepEqual(names("1"), ["Asha"]);
  assert.equal(server[1].leave.length, 1);
  assert.deepEqual(page.shown(), ["Asha"]);
  assert.equal(everything().includes("unknown"), false);
});

test("Add leaves aside what the server does not take, and says how much", async () => {
  oldWithLeave();
  server = { 1: { employee: [record("employee", { id: "ravi", name: "Ravi" })] } };
  const page = await open("1:10");
  assert.deepEqual(await page.sync.addOlderRecords(), { employees: 1, others: 0, canAdd: false });
  assert.equal(browser.getItem(`${PEOPLE}:of:unknown-1`).includes("Asha"), true);
});

test("another company's first employee has the same id, but is not taken for this one's", async () => {
  // Last in company 1 by the browser's note, but the person now opens company 2.
  browser.setItem(PEOPLE, JSON.stringify({ state: { employees: [{ id: "emp-001", name: "Asha", email: "asha@example.com" }], leaveRequests: [{ id: "leave-9", employeeId: "emp-001" }] }, version: 3 }));
  browser.setItem("janus.live-tenant", "1");
  server = { 2: { employee: [record("employee", { id: "emp-001", name: "Bina", email: "bina@example.com" })] } };
  session = "2:10";
  const page = await open("2:10");
  assert.deepEqual(asked(page), { employees: 1, others: 1, canAdd: false });
  // Her leave would be filed under Bina.
  await page.sync.addOlderRecords();
  assert.equal(server[2].leave, undefined);
  assert.equal(browser.getItem(`${PEOPLE}:of:unknown-1`).includes("Asha"), true);
});

test("someone who is not HR is not asked", async () => {
  old();
  hr = false;
  assert.equal(asked(await open("1:10")), null);
  assert.equal(everything().includes("Asha"), true);
});

test("one company, but the browser was last in another, or does not say: asked too", async () => {
  for (const note of [null, "2"]) {
    browser = storage();
    server = {};
    old();
    if (note) browser.setItem("janus.live-tenant", note);
    else browser.removeItem("janus.live-tenant");
    const page = await open("1:10", { only: true });
    assert.deepEqual(names("1"), []);
    assert.deepEqual(asked(page), { employees: 1, others: 0, canAdd: true });
  }
});

test("another tab moving the session: the open page uploads, saves and deletes nothing there", async () => {
  own();
  const page = await open("1:10", { pull: false });
  session = "2:10";
  await assert.rejects(page.sync.pull(), { code: "session_moved" });
  assert.deepEqual(server[2] ?? {}, {});
  assert.deepEqual(fired, ["janus-session-changed"]);
  // The other tab has opened company 2; the first, before it reloads, still writes under its own.
  const other = await open("2:10");
  assert.deepEqual(other.shown(), []);
  page.store.setState({ employees: [{ id: "asha", name: "Asha" }, { id: "late", name: "Late" }] });
  assert.deepEqual((await open("2:10")).shown(), []);
  assert.deepEqual(names("2"), []);
  session = "1:10";
  await open("1:10");
  assert.deepEqual(names("1"), ["Asha", "Late"]);
});

test("a session moved between the read and the upload uploads nothing there", async () => {
  own();
  const page = await open("1:10", { pull: false });
  const answer = globalThis.fetch;
  globalThis.fetch = async (...args) => {
    const response = await answer(...args);
    session = "2:10";
    return response;
  };
  try {
    await assert.rejects(page.sync.pull(), { code: "session_moved" });
  } finally {
    globalThis.fetch = answer;
  }
  assert.deepEqual(server[2] ?? {}, {});
  assert.equal(everything().includes("Asha"), true);
});

test("a tab last in another company than the browser shows neither one's records before it knows", async () => {
  own();
  await open("1:10");
  const tab = storage();
  tab.setItem("janus.session.v1", JSON.stringify({ tenant: { id: "2" } }));
  session = "2:10";
  assert.deepEqual((await open("2:10", { tab })).before, []);
});

test("a full browser keeps the records it has", async () => {
  old();
  const set = browser.setItem;
  browser.setItem = (key, value) => { if (key.includes(":of:")) throw new Error("full"); set(key, value); };
  await open("1:10", { pull: false, only: true });
  assert.equal(browser.getItem(PEOPLE), people("Asha"));
});
