// Run with: node --test lib/api/save-once.test.mjs
import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { joinSave, saveOnce } = await import("./save-once.ts");

let sent;
let answer;
beforeEach(() => {
  sent = [];
  answer = () => Response.json({ number: `BILL-${sent.length}` }, { status: 201 });
  globalThis.fetch = async (url, init) => {
    sent.push({ key: new Headers(init.headers).get("Idempotency-Key"), body: JSON.parse(init.body) });
    await new Promise((done) => setTimeout(done, 5));
    return answer();
  };
});

test("two quick presses save one record and show it once; the next save is a new one", async () => {
  let shown = 0;
  const press = () => saveOnce("/finance/bills", { amount: 1 }, () => { shown += 1; });
  const [first, second] = await Promise.all([press(), press()]);
  assert.deepEqual([sent.length, shown, first.number, second.number], [1, 1, "BILL-1", "BILL-1"]);
  await press();
  assert.equal(sent.length, 2);
  assert.notEqual(sent[0].key, sent[1].key);
});

test("a press while the screen is still reloading joins the save too", async () => {
  let reload;
  const press = () => saveOnce("/operations/dispatches", { qty: 1 }, () => new Promise((done) => { reload = done; }));
  const first = press();
  while (!reload) await new Promise((done) => setTimeout(done, 2));
  const second = press();
  reload();
  await Promise.all([first, second]);
  assert.equal(sent.length, 1);
});

test("a save that failed is sent again as the same one, its own key included", async () => {
  const press = () => saveOnce("/operations/purchase-orders", { vendor: "Shop" }, () => {}, { prefix: "po" });
  answer = () => { throw new TypeError("Failed to fetch"); };
  await assert.rejects(press());
  answer = () => Response.json({ number: "PO-1" });
  await press();
  assert.equal(sent.length, 2);
  assert.equal(sent[0].key, sent[1].key);
  assert.deepEqual(sent.map((one) => one.body.key), [`po-${sent[0].key}`, `po-${sent[0].key}`]);
});

test("joined presses share one save, and the next press after it is a new one", async () => {
  let runs = 0;
  const press = () => joinSave("top-up", async () => { runs += 1; await null; return null; });
  await Promise.all([press(), press()]);
  assert.equal(runs, 1);
  await press();
  assert.equal(runs, 2);
});
