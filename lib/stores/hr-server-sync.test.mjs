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
async function open(owner, { tab = storage(), who = owner, pull = true } = {}) {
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
    if (company.rememberSession(who.split(":")[0], who)) continue;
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
/** A browser from before the copies had a company, last in company 1. */
const old = () => {
  browser.setItem(PEOPLE, people("Asha"));
  browser.setItem("janus.live-tenant", "1");
};

test("one company in one browser: what only the browser has is uploaded once", async () => {
  old();
  const page = await open("1:10");
  assert.deepEqual(names("1"), ["Asha"]);
  assert.deepEqual(page.shown(), ["Asha"]);
  assert.deepEqual(told, []);
  // A new record is saved, and is there on the next page.
  page.store.setState((state) => ({ employees: [...state.employees, { id: "ravi", name: "Ravi" }] }));
  assert.deepEqual((await open("1:10", { pull: false })).shown(), ["Asha", "Ravi"]);
});

test("in another company, one's records are neither shown nor uploaded, and are given back in their own", async () => {
  old();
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
  old();
  session = "2:20";
  assert.deepEqual((await open("2:20")).shown(), []);
  session = "1:11";
  await open("1:11");
  assert.deepEqual(names("1"), ["Asha"]);
});

test("someone of the same company who is not HR does not replace them", async () => {
  old();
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

test("records of an unknown company are kept, not shown or uploaded, and the person is told", async () => {
  browser.setItem(PEOPLE, people("Asha"));
  for (let n = 0; n < 2; n += 1) {
    const page = await open("1:10");
    assert.deepEqual(page.shown(), []);
    // Reading again, as HR does every minute, does not say it again.
    await page.sync.pull();
  }
  assert.deepEqual(names("1"), []);
  assert.equal(browser.getItem(`${PEOPLE}:of:unknown`), people("Asha"));
  assert.equal(told.length, 2);
  assert.match(told[0], /do not say which company they belong to/);
});

test("the two notes of the last company disagreeing is unknown too", async () => {
  old();
  browser.setItem("janus.store-owner", "2:10");
  await open("1:10");
  assert.deepEqual(names("1"), []);
  assert.equal(browser.getItem(`${PEOPLE}:of:unknown`), people("Asha"));
});

test("another tab moving the session: the open page uploads, saves and deletes nothing there", async () => {
  old();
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
  old();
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
  old();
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
  await open("1:10", { pull: false });
  assert.equal(browser.getItem(PEOPLE), people("Asha"));
});
