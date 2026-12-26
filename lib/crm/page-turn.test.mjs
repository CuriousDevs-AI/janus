import assert from "node:assert/strict";
import { test } from "node:test";

import { restsOnTurn } from "./page-turn.ts";

const mouse = { x: 700, y: 600, touch: false, at: 1000 };
const finger = { ...mouse, touch: true };

test("a mouse that has not moved since Next is still on the pager, however long it waits", () => {
  assert.equal(restsOnTurn(mouse, 700, 600, 1700), true);
  assert.equal(restsOnTurn(mouse, 704, 597, 60_000), true);
  assert.equal(restsOnTurn(mouse, 720, 600, 1700), false);
});

test("a second tap near the first is not a decision, a later one is", () => {
  assert.equal(restsOnTurn(finger, 715, 610, 2000), true);
  assert.equal(restsOnTurn(finger, 760, 600, 2000), false);
  assert.equal(restsOnTurn(finger, 700, 600, 4100), false);
});

test("with no page turned, every click counts", () => {
  assert.equal(restsOnTurn(null, 700, 600, 1000), false);
});
