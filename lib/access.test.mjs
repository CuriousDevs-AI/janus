// Run with: node --test lib/access.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { mayOpenPlugins, portfolioCompany, seesPortfolio } from "./access.ts";

test("Plugins is offered only to people its page opens for", () => {
  assert.equal(mayOpenPlugins(["*"]), true);
  assert.equal(mayOpenPlugins(["sources:manage", "settings:manage"]), true);
  assert.equal(mayOpenPlugins(["sources:manage", "reports:read"]), true);
  // Connects sources, but Business Management (where Plugins lives) is closed to them.
  assert.equal(mayOpenPlugins(["sources:manage", "leads:read_own", "leads:write"]), false);
  assert.equal(mayOpenPlugins(["settings:manage"]), false);
});

test("the Portfolio opens by the role's permission, not its name", () => {
  const own = { role: "Figures", status: "active", portfolio: true };
  assert.equal(seesPortfolio([own]), true);
  assert.equal(portfolioCompany(own), true);
  assert.equal(portfolioCompany({ ...own, sandbox: true }), false);
  assert.equal(seesPortfolio([{ ...own, status: "disabled" }]), false);
  assert.equal(seesPortfolio([{ role: "finance_manager", status: "active", portfolio: false }]), false);
  // A server from before the answer: the built-in roles that hold it.
  assert.equal(seesPortfolio([{ role: "finance_manager", status: "active" }]), true);
  assert.equal(seesPortfolio([{ role: "agent", status: "active" }]), false);
});
