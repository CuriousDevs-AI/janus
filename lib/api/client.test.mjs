// Run with: node --test lib/api/client.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { APIError, api, apiFetch, message } from "./client.ts";

const PLAIN = "Janus can't be reached right now. Nothing was saved — try again in a minute.";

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

test("only a device that is offline is told so", () => {
  const real = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { value: { onLine: false }, configurable: true });
  assert.match(message(new TypeError("Failed to fetch")), /^You're offline\./);
  Object.defineProperty(globalThis, "navigator", real ?? { value: undefined, configurable: true });
});

test("a file asked for with an expired session is asked again once the session is refreshed", async () => {
  const asked = [];
  let signedIn = false;
  globalThis.fetch = async (url) => {
    asked.push(url);
    if (url === "/api/backend/auth/refresh") {
      signedIn = true;
      return new Response(null, { status: 204 });
    }
    if (!signedIn) return new Response(null, { status: 401 });
    return new Response(new Uint8Array([137, 80, 78, 71]), { status: 200 });
  };
  const response = await apiFetch("/portfolio/companies/4/logo");
  assert.equal(response.status, 200);
  assert.deepEqual(asked, [
    "/api/backend/portfolio/companies/4/logo",
    "/api/backend/me",
    "/api/backend/auth/refresh",
    "/api/backend/portfolio/companies/4/logo",
  ]);
  // The caller reads the status itself: "no logo" is an answer, not an error.
  globalThis.fetch = async () => new Response(null, { status: 204 });
  assert.equal((await apiFetch("/portfolio/companies/4/logo")).status, 204);
});
