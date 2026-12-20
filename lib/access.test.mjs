// Run with: node --test lib/access.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { mayOpenPlugins } from "./access.ts";

test("Plugins is offered only to people its page opens for", () => {
  assert.equal(mayOpenPlugins(["*"]), true);
  assert.equal(mayOpenPlugins(["sources:manage", "settings:manage"]), true);
  assert.equal(mayOpenPlugins(["sources:manage", "reports:read"]), true);
  // Connects sources, but Business Management (where Plugins lives) is closed to them.
  assert.equal(mayOpenPlugins(["sources:manage", "leads:read_own", "leads:write"]), false);
  assert.equal(mayOpenPlugins(["settings:manage"]), false);
});
