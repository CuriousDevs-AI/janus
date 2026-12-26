// Run with: node --test lib/auth/leave-browser.test.mjs
import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const kept = new Map();
const localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key), key: (index) => [...kept.keys()][index] ?? null, get length() { return kept.size; } };
globalThis.window = { localStorage, dispatchEvent: () => true };

const { hasWorkLeft, leaveBrowser } = await import("./leave-browser.ts");
const { rememberSession } = await import("../company/live-company.ts");

const ANN = "1:10";
const copy = (names) => ({ state: { networkItems: names.map((name) => ({ id: name, name })) }, version: 0 });
const EDITS = `janus.it.v1:edits:${ANN}:page1`;
const HR = ["janus.hr-career-demo.v1", "janus.hr-document-centre.v1", "janus.hr-import-demo.v1", "janus.hr-lifecycle-demo.v1", "janus.hr-operations-demo.v1", "janus.hr-org-demo.v1", "janus.hr-people-demo"].map((name) => `${name}:of:1`);
/** Another company's, not known to be on its server. */
const OTHER_HR = "janus.hr-people-demo:of:2";
const RECORDS = ["janus.it.v1", "janus.audit-log.v1", "janus.sessions.v1", "janus.setup.profile", "janus.portfolio.logos", "janus.lastWorkspace", "janus:activeCrmId", "janus.hr-saved:of:1", ...HR];
/** What exists nowhere else, and how Janus looks. */
const LOOKS = ["janus.hr-engage-demo.v1:of:1", OTHER_HR, "janus.user-profile.v1", "janus.companies", "janus.company-active", "janus.account.appearance", "janus.ws.crm-sales.appearance", "janus.sidebar.prefs", "janus:leads:columns", "janus.workflow-layout.12", "janus.hr-older-told:1", "another-app"];

beforeEach(() => {
  kept.clear();
  for (const key of [...RECORDS, ...LOOKS]) kept.set(key, "{}");
  kept.set("janus.store-owner", ANN);
  kept.set("janus.live-tenant", "1");
});
const waiting = () => kept.set(EDITS, JSON.stringify({ base: copy(["wifi", "dns"]), mine: copy(["wifi", "dns", "vpn"]) }));

test("signing out leaves only how Janus looks, and what exists nowhere else", async () => {
  waiting();
  await leaveBrowser();
  assert.deepEqual([...kept.keys()].sort(), [...LOOKS].sort());
  assert.equal(await hasWorkLeft(), false);
});

test("a session that ends by itself keeps the unsent changes, and nothing else of the company's", async () => {
  waiting();
  await leaveBrowser(true);
  assert.deepEqual([...kept.keys()].sort(), [...LOOKS, EDITS, "janus.live-tenant", "janus.store-owner"].sort());
  assert.equal(kept.get(EDITS).includes("dns"), false);
  assert.equal(kept.get(EDITS).includes("vpn"), true);
  assert.equal(await hasWorkLeft(), true);
  // The same person signs in again: their work is still here to send.
  assert.equal(rememberSession("1", ANN), false);
  assert.equal(kept.has(EDITS), true);
});

test("someone else signing in after that finds nothing of the person before", async () => {
  waiting();
  await leaveBrowser(true);
  assert.equal(rememberSession("1", "1:11"), true);
  assert.deepEqual([...kept.keys()].sort(), [...LOOKS, "janus.live-tenant", "janus.store-owner"].sort());
  // The reload that follows finds the browser theirs.
  assert.equal(rememberSession("1", "1:11"), false);
});

test("the same person in another company keeps their unsent changes for the first one", () => {
  waiting();
  assert.equal(rememberSession("2", "2:10"), true);
  assert.deepEqual([...kept.keys()].sort(), [...LOOKS, EDITS, "janus.live-tenant", "janus.store-owner"].sort());
});

test("a browser from before copies had an owner keeps them for the same company", () => {
  kept.delete("janus.store-owner");
  kept.set("janus.it.v1:unsaved", "1");
  assert.equal(rememberSession("1", ANN), false);
  assert.equal(kept.has("janus.it.v1:unsaved"), true);
  assert.equal(kept.has("janus.hr-people-demo:of:1"), true);
});

test("HR records the server may not have stay", async () => {
  kept.delete("janus.hr-saved:of:1");
  await leaveBrowser();
  assert.deepEqual([...kept.keys()].sort(), [...LOOKS, ...HR].sort());
});

test("someone's edits are told apart from a company with the same number", async () => {
  // Person 11 in company 10, then person 10 signs in to company 10.
  const theirs = "janus.it.v1:edits:10:11:page1";
  const mine = "janus.it.v1:edits:3:10:page2";
  kept.set("janus.store-owner", "10:11");
  for (const key of [theirs, mine]) kept.set(key, JSON.stringify({ base: null, mine: copy(["vpn"]) }));
  rememberSession("10", "10:10");
  assert.equal(kept.has(theirs), false);
  assert.equal(kept.has(mine), true);
});

test("nothing waiting is not taken for work left", async () => {
  // What an older page left beside edits it has since sent, and notes already moved to the account.
  kept.set("janus.it.v1:base", "null");
  kept.set("janus.it.v1:base:page1", "{}");
  kept.set("janus.personal-tasks.v1", JSON.stringify({ state: { tasks: [] } }));
  assert.equal(await hasWorkLeft(), false);
  kept.set("janus.personal-tasks.v1", JSON.stringify({ state: { tasks: [{ id: "n-1", title: "Call Asha" }] } }));
  assert.equal(await hasWorkLeft(), true);
});
