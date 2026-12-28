// Run with: node --test lib/stores/workspace-storage.test.mjs
import { after, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { createStore } from "zustand/vanilla";
import { createJSONStorage, persist } from "zustand/middleware";
import "../test-imports.mjs";

const kept = new Map();
const localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key), key: (index) => [...kept.keys()][index] ?? null, get length() { return kept.size; } };
const fired = [];
globalThis.window = { localStorage, dispatchEvent: (event) => fired.push(event.type) };
const { toast } = await import("sonner");
const told = [];
toast.error = (text) => told.push(text);
toast.warning = toast.error;

const NAME = "janus.projects.v1";
const wrap = (state) => ({ state, version: 0 });
const copy = (value) => JSON.parse(JSON.stringify(value));
const ms = (id, more = {}) => ({ id, name: id, status: "planned", ...more });
const line = (id, minute) => ({ id, ts: `2026-12-26T10:0${minute}:00Z`, text: id });
const START = { milestones: [ms("m-1"), ms("m-2")], rates: [{ person: "Ravi", hourlyCost: 500 }], versions: [{ id: "v-1" }], trail: [line("t-1", 1)] };

/** The server, as backend state/router.py answers: a stale save is refused. */
let held;
let online;
let onPut;
/** Who the browser is signed in as, when a test moves the session. */
let session;
/** What every answer waits for, when a test makes Janus slow. */
let answering;
globalThis.fetch = async (url, init) => {
  await answering;
  if (!online) throw new TypeError("offline");
  const asked = new URL(url, "http://janus.invalid").searchParams;
  if (session && `${asked.get("company")}:${asked.get("person")}` !== session) return Response.json({ error: { code: "session_moved", message: "" } }, { status: 409 });
  if (init?.method === "PUT") {
    const sent = JSON.parse(init.body);
    onPut?.();
    if (sent.expected_version !== held.version) return Response.json({ error: { code: "version_conflict", message: "" } }, { status: 409 });
    held = { version: held.version + 1, data: sent.data };
  }
  return Response.json({ store_key: NAME, ...held });
};
const someoneSaves = (change) => { held = { version: held.version + 1, data: wrap(change(copy(held.data.state))) }; };

/** A page load: a new browser tab's module, with what localStorage kept. */
let loads = 0;
async function open(name = NAME, { who = "", offline = false, may = ["*"] } = {}) {
  const page = await import(`./workspace-storage.ts?load=${loads += 1}`);
  if (who && !offline) page.claimStores(who, true);
  page.setStorePermissions(may, who, offline);
  const shown = JSON.parse(await page.workspaceStorage.getItem(name));
  return { page, state: shown?.state, save: (state) => page.workspaceStorage.setItem(name, JSON.stringify(wrap(state))) };
}
const settled = () => new Promise((resolve) => setTimeout(resolve, 500));
const ids = (rows) => rows.map((row) => row.id);

beforeEach(() => {
  kept.clear();
  told.length = 0;
  held = { version: 1, data: wrap(copy(START)) };
  online = true;
  onPut = undefined;
  session = undefined;
  answering = undefined;
  fired.length = 0;
});

const dispute = (state) => ({ ...state, milestones: state.milestones.map((m) => (m.id === "m-1" ? { ...m, dispute: { reason: "Tiles cracked" } } : m)), trail: [line("t-mine", 2), ...state.trail] });
const approve = (state) => ({ ...state, versions: [...state.versions, { id: "v-2" }], milestones: [...state.milestones.map((m) => (m.id === "m-2" ? { ...m, status: "done" } : m)), ms("m-3")], trail: [line("t-theirs", 3), ...state.trail] });
const both = () => {
  const { milestones, versions, trail } = held.data.state;
  assert.deepEqual(milestones, [ms("m-1", { dispute: { reason: "Tiles cracked" } }), ms("m-2", { status: "done" }), ms("m-3")]);
  assert.deepEqual(ids(versions), ["v-1", "v-2"]);
  assert.deepEqual(ids(trail), ["t-theirs", "t-mine", "t-1"]);
  assert.deepEqual(told, []);
};

test("a browser back from offline adds its work to what others saved since", async () => {
  const tab = await open();
  online = false;
  tab.save(dispute(tab.state));
  await settled();
  someoneSaves(approve);
  online = true;
  const again = await open();
  both();
  assert.deepEqual(again.state, held.data.state);
  assert.equal(again.page.hasUnsavedStores(), false);
});

test("a save refused as stale is sent again with only this browser's changes, and so is the next one", async () => {
  const tab = await open();
  someoneSaves(approve);
  tab.save(dispute(tab.state));
  await settled();
  both();
  // The screen still lacks their rows: its next save must not remove them.
  tab.save({ ...dispute(tab.state), rates: [{ person: "Ravi", hourlyCost: 600 }] });
  await settled();
  both();
  assert.deepEqual(held.data.state.rates, [{ person: "Ravi", hourlyCost: 600 }]);
});

test("someone saving again between the read and the save is not overwritten", async () => {
  const tab = await open();
  someoneSaves((state) => ({ ...state, versions: [...state.versions, { id: "v-2" }] }));
  let puts = 0;
  onPut = () => { puts += 1; if (puts === 2) someoneSaves((state) => ({ ...state, versions: [...state.versions, { id: "v-3" }] })); };
  tab.save(dispute(tab.state));
  await settled();
  assert.deepEqual(ids(held.data.state.versions), ["v-1", "v-2", "v-3"]);
  assert.ok(held.data.state.milestones[0].dispute);
});

test("a record both changed stays as the server has it, and the person is told", async () => {
  const tab = await open();
  someoneSaves((state) => ({ ...state, milestones: [ms("m-1", { status: "accepted" }), ms("m-2")], rates: [{ person: "Ravi", hourlyCost: 700 }] }));
  const mine = { ...dispute(tab.state), rates: [{ person: "Ravi", hourlyCost: 600 }], versions: [...tab.state.versions, { id: "v-mine" }] };
  tab.save(mine);
  await settled();
  assert.deepEqual(held.data.state.milestones[0], ms("m-1", { status: "accepted" }));
  assert.deepEqual(held.data.state.rates, [{ person: "Ravi", hourlyCost: 700 }]);
  assert.deepEqual(ids(held.data.state.versions), ["v-1", "v-mine"]);
  assert.deepEqual(told, ["Someone else changed this just now. Reload to see the latest."]);
});

test("a removed record stays removed, unless the other person changed it", async () => {
  const tab = await open();
  someoneSaves((state) => ({ ...state, milestones: [ms("m-1"), ms("m-2", { status: "done" }), ms("m-3")] }));
  tab.save({ ...tab.state, milestones: [] });
  await settled();
  assert.deepEqual(ids(held.data.state.milestones), ["m-2", "m-3"]);
  assert.equal(told.length, 1);
});

test("the trail a reloaded screen starts without is not removed by its first save", async () => {
  const tab = await open();
  tab.save({ ...tab.state, trail: [line("t-2", 2)] });
  await settled();
  assert.deepEqual(ids(held.data.state.trail), ["t-2", "t-1"]);
});

test("unsaved edits from a browser that kept no base lose nothing silently", async () => {
  kept.set(NAME, JSON.stringify(wrap(dispute(copy(START)))));
  kept.set(`${NAME}:unsaved`, "1");
  someoneSaves(approve);
  await open();
  assert.deepEqual(ids(held.data.state.milestones), ["m-1", "m-2", "m-3"]);
  assert.deepEqual(ids(held.data.state.versions), ["v-1", "v-2"]);
  assert.deepEqual(told, ["Someone else changed this just now. Showing the latest."]);
});

test("an erasure is no clash: the edit is kept, and the old words are sent for the server to take out", async () => {
  held.data.state.milestones = [ms("m-1", { name: "Tiles for Kavya" })];
  const tab = await open();
  someoneSaves((state) => ({ ...state, milestones: [ms("m-1", { name: "Tiles for [erased]" })] }));
  tab.save({ ...tab.state, milestones: [ms("m-1", { name: "Tiles for Kavya", status: "done" })] });
  await settled();
  // This stand-in server erases nothing; the real one keeps "[erased]" (test_privacy_workspace_stores.py).
  assert.deepEqual(held.data.state.milestones, [ms("m-1", { name: "Tiles for Kavya", status: "done" })]);
  assert.deepEqual(told, []);
});

test("figures each browser reads from their own API are no clash", async () => {
  const finance = "janus.finance.v1";
  held.data = wrap({ invoices: [{ id: "i-1", paid: 0 }], quotations: [] });
  const tab = await open(finance);
  someoneSaves((state) => ({ ...state, invoices: [{ id: "i-1", paid: 2 }] }));
  tab.save({ invoices: [{ id: "i-1", paid: 1 }], quotations: [{ id: "q-1" }] });
  await settled();
  assert.deepEqual(held.data.state, { invoices: [{ id: "i-1", paid: 2 }], quotations: [{ id: "q-1" }] });
  assert.deepEqual(told, []);
});

test("going back to the old value while a save is on its way is saved too", async () => {
  const tab = await open();
  onPut = () => { onPut = undefined; tab.save(tab.state); };
  tab.save({ ...tab.state, versions: [] });
  await settled();
  await settled();
  assert.deepEqual(held.data.state.versions, START.versions);
});

const added = (tab, id) => ({ ...tab.state, milestones: [...tab.state.milestones, ms(id)] });
/** Two tabs of this browser that each added a milestone while offline. */
async function twoOffline() {
  const one = await open();
  const two = await open();
  online = false;
  one.save(added(one, "m-one"));
  await settled();
  two.save(added(two, "m-two"));
  await settled();
  return [one, two];
}
const saved = (...more) => {
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", ...more].sort());
  assert.deepEqual(told, []);
};

test("two tabs offline: a reload shows and sends both tabs' work", async () => {
  await twoOffline();
  // Still offline, the other tab closed: a reload shows both.
  assert.deepEqual(ids((await open()).state.milestones).sort(), ["m-1", "m-2", "m-one", "m-two"]);
  someoneSaves((state) => ({ ...state, milestones: [...state.milestones, ms("m-3")] }));
  online = true;
  const again = await open();
  saved("m-one", "m-two", "m-3");
  assert.equal(again.page.hasUnsavedStores(), false);
  await open();
  assert.equal(held.version, 3);
});

test("two tabs offline: one saves and is closed, then the other is reloaded", async () => {
  const [one] = await twoOffline();
  online = true;
  one.save({ ...added(one, "m-one"), versions: [] });
  await settled();
  await open();
  saved("m-one", "m-two");
  assert.deepEqual(held.data.state.versions, []);
});

test("two tabs offline: both reloaded at once", async () => {
  await twoOffline();
  online = true;
  const pages = await Promise.all([open(), open()]);
  saved("m-one", "m-two");
  for (const { state } of pages) assert.deepEqual(ids(state.milestones).sort(), ["m-1", "m-2", "m-one", "m-two"]);
});

test("a tab whose work another tab sent works on from there: what was removed since stays removed", async () => {
  const [one] = await twoOffline();
  online = true;
  await open();
  someoneSaves((state) => ({ ...state, milestones: state.milestones.filter(({ id }) => id !== "m-one") }));
  one.save({ ...added(one, "m-one"), versions: [] });
  await settled();
  saved("m-two");
});

test("work added offline after an offline reload is sent with the work from before it", async () => {
  await twoOffline();
  const again = await open();
  again.save({ ...added(again, "m-late"), milestones: added(again, "m-late").milestones.map((m) => (m.id === "m-one" ? { ...m, status: "done" } : m)) });
  await settled();
  // The page opened without an answer from Janus, so it says where the change is.
  assert.deepEqual(told.splice(0), ["Janus can't be reached. Your changes are kept in this browser and saved when it is back."]);
  online = true;
  await open();
  saved("m-one", "m-two", "m-late");
  assert.equal(held.data.state.milestones.find(({ id }) => id === "m-one").status, "done");
});

test("two tabs that changed one record: the first stays and the person is told", async () => {
  const [one, two] = [await open(), await open()];
  online = false;
  one.save(dispute(one.state));
  two.save({ ...two.state, milestones: [ms("m-1", { status: "done" }), ms("m-2")] });
  await settled();
  online = true;
  await open();
  assert.equal(held.data.state.milestones[0].status === "done", !held.data.state.milestones[0].dispute);
  assert.deepEqual(told, ["Someone else changed this just now. Showing the latest."]);
});

const FINANCE = "janus.finance.v1";
const pv = (id, number, more = {}) => ({ id, number, paidTo: id, ...more });
const voucher = (id, number, minute) => (state) => ({ ...state, paymentVouchers: [pv(id, number), ...state.paymentVouchers], trail: [{ ...line(`t-${id}`, minute), text: `Payment voucher ${number}: to ${id}` }, ...state.trail] });

test("a number someone else took first: theirs stays, mine gets the next, on screen and in the trail, and I am told", async () => {
  held.data = wrap({ paymentVouchers: [pv("a", "PV-2026-0101"), pv("old", "PV-2026-0101")], trail: [] });
  const tab = await open(FINANCE);
  let screen = tab.state;
  tab.page.followStore({ getState: () => screen, setState: (change) => { screen = change(screen); tab.save(screen); }, persist: { getOptions: () => ({ name: FINANCE, version: 0 }) } });
  someoneSaves(voucher("theirs", "PV-2026-0102", 1));
  let puts = 0;
  onPut = () => { puts += 1; };
  screen = voucher("mine", "PV-2026-0102", 2)(screen);
  tab.save(screen);
  await settled();
  await settled();
  const now = held.data.state;
  assert.deepEqual(now.paymentVouchers.map((row) => [row.id, row.number]), [["mine", "PV-2026-0103"], ["theirs", "PV-2026-0102"], ["a", "PV-2026-0101"], ["old", "PV-2026-0101"]]);
  assert.deepEqual(now.trail.map((row) => row.text), ["Payment voucher PV-2026-0103: to mine (first numbered PV-2026-0102)", "Payment voucher PV-2026-0102: to theirs"]);
  assert.deepEqual(told, ["PV-2026-0102 was already taken. Yours is now PV-2026-0103."]);
  assert.equal(screen.paymentVouchers[0].number, "PV-2026-0103");
  assert.equal(puts, 2);
  // The next change to it is an ordinary one, and is not refused as someone else's.
  tab.save({ ...screen, paymentVouchers: screen.paymentVouchers.map((row) => (row.id === "mine" ? { ...row, paidTo: "Ravi" } : row)) });
  await settled();
  assert.equal(held.data.state.paymentVouchers[0].paidTo, "Ravi");
  assert.equal(told.length, 1);
});

test("two numbers taken by someone else: mine keep their order; a lost answer does not number again", async () => {
  held.data = wrap({ incidents: [], log: [] });
  const tab = await open("janus.it.v1");
  const inc = (id, number) => ({ id, number });
  someoneSaves(() => ({ incidents: [inc("x", "INC-1002")], log: [] }));
  const mine = { incidents: [inc("m2", "INC-1003"), inc("m1", "INC-1002")], log: [{ ...line("l-1", 1), text: "Opened INC-1002 (low): Router" }] };
  const real = globalThis.fetch;
  let lost = false;
  globalThis.fetch = async (url, init) => {
    const answer = await real(url, init);
    if (init?.method === "PUT" && answer.ok && !lost) { lost = true; throw new TypeError("lost"); }
    return answer;
  };
  tab.save(mine);
  await settled();
  globalThis.fetch = real;
  assert.deepEqual(told, []);
  await open("janus.it.v1");
  assert.deepEqual(held.data.state.incidents, [inc("x", "INC-1002"), inc("m2", "INC-1003"), inc("m1", "INC-1004")]);
  assert.deepEqual(held.data.state.log.map((row) => row.text), ["Opened INC-1004 (low): Router (first numbered INC-1002)"]);
  assert.deepEqual(told, ["INC-1002 was already taken. Yours is now INC-1004."]);
});

test("a second renewal for one customer, added from an old page, is refused", async () => {
  const renewals = "janus.renewals.v1";
  const renewal = (id, customerId) => ({ id, customerId, customerName: `Customer ${customerId}` });
  held.data = wrap({ renewals: [renewal("r-1", "1")] });
  const tab = await open(renewals);
  someoneSaves((state) => ({ renewals: [...state.renewals, renewal("r-2", "2")] }));
  tab.save({ renewals: [...tab.state.renewals, renewal("r-3", "2"), renewal("r-4", "4")] });
  await settled();
  assert.deepEqual(ids(held.data.state.renewals), ["r-1", "r-2", "r-4"]);
  assert.deepEqual(told, ["Customer 2 already has a renewal, so the second one was not added. Reload to see the latest."]);
});

test("one bank challan recorded by two people at once is kept once, and one IRN on one invoice", async () => {
  const finance = "janus.finance.v1";
  const deposit = (id, section = "194C") => ({ id, month: "2026-11", section, amount: 1000, depositDate: "2026-12-05", bsrCode: "0510032", challanNo: "00123", recordedBy: id });
  const irn = "ab".repeat(32);
  const einvoice = (invoiceId, own = irn) => ({ invoiceId, irn: own, status: "generated", recordedBy: "x" });
  const line = (id, text) => ({ id, ts: `2026-12-27T10:00:0${id.length}.000Z`, by: "x", text });
  const recorded = (section) => `Recorded TDS deposit of ₹1,000 for 2026-11, ${section} (BSR 0510032, challan 00123)`;
  held.data = wrap({ tdsDeposits: [], eInvoiceStatuses: [einvoice("i3", "cd".repeat(32))], trail: [] });
  const tab = await open(finance);
  someoneSaves(() => ({ tdsDeposits: [deposit("hers")], eInvoiceStatuses: [einvoice("i3", "cd".repeat(32)), einvoice("i1")], trail: [line("h", recorded("194C"))] }));
  // The same challan again, the same one for another section, and her IRN on a new and on an edited one.
  const mine = { tdsDeposits: [deposit("other", "194J"), deposit("mine")], eInvoiceStatuses: [einvoice("i3"), einvoice("i2")], trail: [line("m1", recorded("194C")), line("m22", recorded("194J"))] };
  tab.save(mine);
  await settled();
  const kept = () => [ids(held.data.state.tdsDeposits), held.data.state.eInvoiceStatuses.map((row) => [row.invoiceId, row.irn.slice(0, 2)])];
  const once = [["hers", "other"], [["i3", "cd"], ["i1", "ab"]]];
  assert.deepEqual(kept(), once);
  assert.equal(told.filter((text) => text.startsWith("Challan 00123 was just recorded for 2026-11, 194C by someone else")).length, 1);
  assert.equal(told.filter((text) => text.startsWith("This IRN was just recorded on another invoice")).length, 2);
  const texts = Object.fromEntries(held.data.state.trail.map((row) => [row.id, row.text]));
  assert.deepEqual(texts, { h: recorded("194C"), m1: `Not saved, as someone else had changed it first: ${recorded("194C")}`, m22: recorded("194J") });
  // The next change on the same page does not bring them back.
  tab.save({ ...mine, vouchers: ["v"] });
  await settled();
  assert.deepEqual([kept(), held.data.state.vouchers], [once, ["v"]]);
});

test("a ticket read from the server is nothing a person waits to have saved", async () => {
  const { onlyMirrored } = await import("./merge-copies.ts");
  const store = "janus.crm-records.v1";
  const ticket = (id, conversationId) => ({ id, conversationId });
  assert.equal(onlyMirrored(store, wrap({ tickets: [] }), wrap({ tickets: [ticket("s", "")] })), true);
  assert.equal(onlyMirrored(store, wrap({ tickets: [] }), wrap({ tickets: [ticket("s", ""), ticket("m", "c1")] })), false);
});

test("a store this person may not change is never sent, not even as it loads", async () => {
  const rules = "janus.workflow-rules.v1";
  held = { version: 0, data: null };
  let puts = 0;
  onPut = () => { puts += 1; };
  kept.set(rules, JSON.stringify(wrap({ matchTolerancePercent: 2 })));
  kept.set(`${rules}:unsaved`, "1");
  const page = await import(`./workspace-storage.ts?load=${loads += 1}`);
  page.setStorePermissions(["billing:manage"]);
  assert.equal(await page.workspaceStorage.getItem(rules), null);
  page.workspaceStorage.setItem(rules, JSON.stringify(wrap({ matchTolerancePercent: 2 })));
  await settled();
  assert.equal(puts, 0);
  assert.equal(page.hasUnsavedStores(), false);
});

test("a document is saved by whoever may change its record, not only by who manages settings", async () => {
  const name = "janus.record-documents.v1";
  for (const [permissions, saved] of [[["billing:manage"], true], [["stock:adjust"], true], [["settings:manage"], false], [["leads:read_team"], false]]) {
    kept.clear();
    held = { version: 1, data: wrap({ documents: [] }) };
    const page = await import(`./workspace-storage.ts?load=${loads += 1}`);
    page.setStorePermissions(permissions);
    await page.workspaceStorage.getItem(name);
    page.workspaceStorage.setItem(name, JSON.stringify(wrap({ documents: [{ id: "doc-1", recordKind: "invoice" }] })));
    await settled();
    assert.equal(held.data.state.documents.length, saved ? 1 : 0, permissions[0]);
  }
});

const OFFLINE = "Janus can't be reached. Your changes are kept in this browser and saved when it is back.";
const ANN = "1:10";
const BOB = "1:11";

test("a page reloaded while Janus cannot be reached keeps what is added, and sends it when it is back", async () => {
  await open(NAME, { who: ANN });
  online = false;
  const tab = await open(NAME, { who: ANN, offline: true });
  assert.deepEqual(tab.state, START);
  tab.save(dispute(tab.state));
  await settled();
  assert.deepEqual(told, [OFFLINE]);
  told.length = 0;
  someoneSaves(approve);
  online = true;
  // Without another reload: the session is confirmed, and the next change goes as well.
  assert.equal(tab.page.setStorePermissions(["*"], ANN), false);
  await settled();
  both();
  assert.equal(tab.page.hasUnsavedStores(), false);
});

test("what was added offline waits for its own person, and is sent when they open the page again", async () => {
  await open(NAME, { who: ANN });
  online = false;
  const tab = await open(NAME, { who: ANN, offline: true });
  tab.save(dispute(tab.state));
  await settled();
  told.length = 0;
  online = true;
  someoneSaves(approve);
  const again = await open(NAME, { who: ANN });
  both();
  assert.deepEqual(again.state, held.data.state);
});

test("offline, a browser shows a person only their own copy", async () => {
  await open(NAME, { who: ANN });
  online = false;
  assert.equal((await open(NAME, { who: BOB, offline: true })).state, undefined);
  assert.equal((await open(NAME, { who: "2:10", offline: true })).state, undefined);
  assert.equal((await open(NAME, { who: ANN, offline: true, may: ["leads:read"] })).state, undefined);
});

test("someone else signing in removes the copies and unsaved edits kept for the person before", async () => {
  const tab = await open(NAME, { who: ANN });
  online = false;
  tab.save(dispute(tab.state));
  await settled();
  online = true;
  assert.equal(tab.page.setStorePermissions(["*"], BOB), true);
  tab.page.claimStores(BOB, true);
  assert.deepEqual([...kept.keys()], ["janus.store-owner"]);
  assert.deepEqual(held.data.state, START);
});

test("a page showing a store this person may no longer read must reload", async () => {
  const tab = await open(NAME, { who: ANN });
  assert.equal(tab.page.setStorePermissions(["*"], ANN), false);
  assert.equal(tab.page.setStorePermissions(["leads:read"], ANN), true);
});

test("edits to a store this person may no longer change go, said once, and are not work left", async () => {
  const tab = await open(NAME, { who: ANN });
  online = false;
  tab.save(dispute(tab.state));
  await settled();
  online = true;
  assert.equal(tab.page.browserHasUnsaved(), true);
  for (let n = 0; n < 2; n += 1) {
    const again = await open(NAME, { who: ANN, may: ["billing:manage"] });
    assert.equal(again.page.browserHasUnsaved(), false);
    assert.deepEqual(again.state, START);
  }
  assert.deepEqual(told, ["Some changes kept in this browser were not saved: you may no longer change those records."]);
  assert.deepEqual(held.data.state, START);
});

test("a save made after another tab moved the session is not saved there, but kept for its own company", async () => {
  session = ANN;
  const tab = await open(NAME, { who: ANN });
  session = "2:10";
  tab.save(dispute(tab.state));
  await settled();
  assert.deepEqual(held.data.state, START);
  assert.deepEqual(told, ["This browser is now open in another company or account, so your change was not saved there. It is kept, and saved when you open this company again."]);
  told.length = 0;
  // The other company's page neither shows nor sends it.
  tab.page.claimStores("2:10", false);
  assert.deepEqual((await open(NAME, { who: "2:10" })).state, START);
  assert.deepEqual(held.data.state, START);
  someoneSaves(approve);
  session = ANN;
  await open(NAME, { who: ANN });
  both();
});

test("a page that opens a store after the session moved asks for the session again", async () => {
  session = "2:10";
  await open(NAME, { who: ANN });
  assert.deepEqual(fired, ["janus-session-changed"]);
});

/** A screen with a real store on it, not opened yet: the page is up, the server's copy is not here. */
async function screen({ who = ANN, known = true, start = { milestones: [], rates: [], versions: [], trail: [], rule: 5 } } = {}) {
  const page = await import(`./workspace-storage.ts?load=${loads += 1}`);
  if (known) {
    page.claimStores(who, true);
    page.setStorePermissions(["*"], who);
  } else page.paintStoresFor(["*"], who);
  const store = createStore(persist(() => copy(start), { name: NAME, storage: createJSONStorage(() => page.workspaceStorage) }));
  page.followStore(store);
  return { page, store, add: (id) => store.setState((state) => ({ milestones: [ms(id), ...state.milestones], trail: [line(`t-${id}`, 5), ...state.trail] })) };
}
const later = (time) => new Promise((resolve) => setTimeout(resolve, time));
const slowBy = (time) => { answering = later(time); };
after(() => { online = true; answering = undefined; });

test("what is added while a slow Janus still answers is saved with the records that were there, and stays on screen", async () => {
  slowBy(300);
  const { page, store, add } = await screen();
  add("m-early");
  await later(100);
  add("m-early-2");
  assert.equal(page.hasUnsavedStores(), true);
  assert.equal(page.browserHasUnsaved(), true);
  await later(900);
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", "m-early", "m-early-2"]);
  assert.deepEqual(held.data.state.rates, START.rates);
  assert.deepEqual(ids(held.data.state.trail).sort(), ["t-1", "t-m-early", "t-m-early-2"]);
  assert.deepEqual(ids(store.getState().milestones).sort(), ["m-1", "m-2", "m-early", "m-early-2"]);
  assert.equal(page.hasUnsavedStores(), false);
  assert.deepEqual(told, []);
});

test("what was not taken goes off the screen, and its \"done\" message too", async (t) => {
  const { store, add } = await screen();
  await later(100);
  const dismissed = [];
  // An earlier change's message, then the one its screen shows right after making this change.
  const shown = [{ id: 1, type: "success" }, { id: 2, type: "error" }];
  t.mock.method(toast, "getToasts", () => shown);
  t.mock.method(toast, "dismiss", (id) => dismissed.push(id));
  someoneSaves((state) => ({ ...state, milestones: state.milestones.map((row) => (row.id === "m-1" ? { ...row, name: "theirs" } : row)) }));
  store.setState((state) => ({ milestones: state.milestones.map((row) => (row.id === "m-1" ? { ...row, name: "mine" } : row)) }));
  shown.push({ id: 3, type: "success" });
  slowBy(700);
  await later(600);
  // A change made while that one is on its way has its own message, which stays.
  add("m-meanwhile");
  shown.push({ id: 4, type: "success" });
  await later(300);
  answering = undefined;
  await later(1500);
  assert.deepEqual([told, dismissed], [["Someone else changed this just now. Showing the latest."], [3]]);
  assert.equal(store.getState().milestones.find((row) => row.id === "m-1").name, "theirs");
  // The screen goes on from the server's copy: the next change is an ordinary one.
  add("m-next");
  await later(900);
  assert.equal(store.getState().milestones.find((row) => row.id === "m-1").name, "theirs");
  assert.deepEqual(ids(held.data.state.milestones), ["m-next", "m-meanwhile", "m-1", "m-2"]);
  assert.equal(told.length, 1);
});

test("a change made while the refused one is on its way stays on screen", async () => {
  const { store } = await screen();
  await later(100);
  const rename = (id, name) => store.setState((state) => ({ milestones: state.milestones.map((row) => (row.id === id ? { ...row, name } : row)) }));
  const names = (rows) => Object.fromEntries(rows.map((row) => [row.id, row.name]));
  someoneSaves((state) => ({ ...state, milestones: state.milestones.map((row) => (row.id === "m-1" ? { ...row, name: "theirs" } : row)) }));
  rename("m-1", "mine");
  slowBy(900);
  await later(500);
  rename("m-2", "second");
  await later(450);
  answering = undefined;
  await later(2500);
  assert.equal(names(held.data.state.milestones)["m-2"], "second");
  assert.deepEqual([names(store.getState().milestones)["m-1"], names(store.getState().milestones)["m-2"]], ["theirs", "second"]);
});

test("what is added while the first save of a store that is opening is on its way is saved too", async () => {
  slowBy(100);
  const { store, add } = await screen();
  add("m-early");
  onPut = () => { onPut = undefined; add("m-meanwhile"); };
  await later(1200);
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", "m-early", "m-meanwhile"]);
  assert.deepEqual(ids(store.getState().milestones).sort(), ["m-1", "m-2", "m-early", "m-meanwhile"]);
});

test("while Janus hangs a store opens with the browser's copy, says so, and is brought up to date when it answers", async () => {
  await open(NAME, { who: ANN });
  let answer;
  answering = new Promise((resolve) => { answer = resolve; });
  const { page, store, add } = await screen();
  add("m-early");
  await later(4200);
  assert.deepEqual(ids(store.getState().milestones).sort(), ["m-1", "m-2", "m-early"]);
  assert.deepEqual([...new Set(told)], [OFFLINE]);
  add("m-later");
  await later(500);
  someoneSaves((state) => ({ ...state, milestones: [...state.milestones, ms("m-theirs")] }));
  assert.deepEqual(held.data.state.milestones.length, 3);
  answer();
  await later(1000);
  const all = ["m-1", "m-2", "m-early", "m-later", "m-theirs"];
  assert.deepEqual(ids(held.data.state.milestones).sort(), all);
  assert.deepEqual(ids(store.getState().milestones).sort(), all);
  assert.equal(page.hasUnsavedStores(), false);
});

test("a save that hangs while a store opens does not keep it shut, and is not sent twice", async () => {
  const { page, store, add } = await screen();
  add("m-early");
  let answer;
  const { fetch } = globalThis;
  globalThis.fetch = async (url, init) => {
    if (init?.method === "PUT") await new Promise((resolve) => { answer ??= resolve; if (answer !== resolve) resolve(); });
    return fetch(url, init);
  };
  await later(4200);
  assert.deepEqual(ids(store.getState().milestones).sort(), ["m-1", "m-2", "m-early"]);
  add("m-later");
  answer();
  await later(1000);
  globalThis.fetch = fetch;
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", "m-early", "m-later"]);
  assert.equal(page.hasUnsavedStores(), false);
});

test("a tab closed before its store has opened leaves what was added for the next one", async () => {
  answering = new Promise(() => {});
  const { add } = await screen();
  add("m-early");
  answering = undefined;
  const again = await open(NAME, { who: ANN });
  assert.deepEqual(ids(again.state.milestones).sort(), ["m-1", "m-2", "m-early"]);
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", "m-early"]);
});

test("what a store starts with is never saved over the company's records, nor into an empty store", async () => {
  held.data.state.rule = 9;
  for (const empty of [false, true]) {
    if (empty) held = { version: 0, data: null };
    kept.clear();
    const before = copy(held);
    slowBy(100);
    const { page, store } = await screen();
    store.setState({ milestones: [], rule: 5 });
    await later(700);
    assert.deepEqual(held, before);
    assert.equal(store.getState().rule, empty ? 5 : 9);
    assert.equal(page.browserHasUnsaved(), false);
  }
  assert.deepEqual(told, []);
});

test("a change made before the session is confirmed is that of the person the page was painted for", async () => {
  const same = await screen({ known: false });
  same.add("m-early");
  assert.equal(same.page.browserHasUnsaved(), true);
  same.page.claimStores(ANN, true);
  assert.equal(same.page.setStorePermissions(["*"], ANN), false);
  await later(700);
  assert.deepEqual(ids(held.data.state.milestones).sort(), ["m-1", "m-2", "m-early"]);
  // The session is in another company by now: not saved there, and the page opens again.
  const other = await screen({ known: false });
  other.add("m-ann");
  assert.equal(other.page.setStorePermissions(["*"], "2:10"), true);
  await later(700);
  assert.ok(!ids(held.data.state.milestones).includes("m-ann"));
  assert.equal(other.page.browserHasUnsaved(), true);
  // With nothing changed there is nothing to open again for.
  assert.equal((await screen({ known: false })).page.setStorePermissions(["*"], "2:10"), false);
});

test("every synced store is followed from its start", () => {
  for (const file of readdirSync(new URL(".", import.meta.url)).filter((name) => name.endsWith("-store.ts"))) {
    const text = readFileSync(new URL(file, import.meta.url), "utf8");
    if (text.includes("=> workspaceStorage)")) assert.match(text, /^followStore\(use\w+Store\);$/m, file);
  }
});
