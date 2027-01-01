// Run with: node --test lib/stores/stock-worth.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import "../test-imports.mjs";

const { stockWorth } = await import("./operations-store.ts");

test("stock on the road and in batches is part of one total", () => {
  const items = [{ id: "box", rate: 28, trackBatch: false }, { id: "flour", rate: 450, trackBatch: true }];
  const movements = [
    { itemId: "box", locationId: 2, batchNo: null, qty: 100 },
    { itemId: "box", locationId: 2, batchNo: null, qty: -40 },
    { itemId: "flour", locationId: 2, batchNo: "A", qty: 2 },
  ];
  const transfers = [{ itemId: "box", qty: 40, status: "in transit" }, { itemId: "box", qty: 9, status: "received" }];
  const worth = stockWorth(items, movements, transfers);
  assert.deepEqual([worth.byLocation.get(2), worth.onRoad, worth.total], [60 * 28 + 900, 40 * 28, 100 * 28 + 900]);
});
