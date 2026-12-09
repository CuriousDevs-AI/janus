// Run with: node --test lib/api/client.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { APIError, api, message } from "./client.ts";

const PLAIN = "You're offline or Janus can't be reached. Nothing was saved — try again when you're connected.";

test("a request that cannot reach Janus fails in plain words, as an APIError with status 0", async () => {
  globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
  const error = await api("/leads", { method: "POST", body: "{}" }).catch((caught) => caught);
  assert.ok(error instanceof APIError);
  assert.equal(error.status, 0);
  assert.equal(error.code, "network");
  assert.equal(message(error), PLAIN);
});

test("a server error keeps its own message, and a cancel stays a cancel", async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ error: { code: "invalid", message: "Enter a mobile number." } }), { status: 422 });
  const error = await api("/leads").catch((caught) => caught);
  assert.equal(error.status, 422);
  assert.equal(message(error), "Enter a mobile number.");
  const cancel = new DOMException("The operation was aborted.", "AbortError");
  globalThis.fetch = async () => { throw cancel; };
  assert.equal(await api("/leads").catch((caught) => caught), cancel);
});

test("the browser's own network-failure words are never shown", () => {
  for (const text of ["Failed to fetch", "NetworkError when attempting to fetch resource.", "Load failed"])
    assert.equal(message(new TypeError(text)), PLAIN);
  assert.equal(message(new TypeError("x is not a function")), "x is not a function");
});
