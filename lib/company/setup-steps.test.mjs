// Run with: node --test lib/company/setup-steps.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { SETUP_STEPS, isSetupDone, opensDuringSetup, setupHolds, setupProgress, workspacesOpen } from "./setup-steps.ts";

const ALL = SETUP_STEPS.map((step) => step.id);
const REQUIRED = SETUP_STEPS.filter((step) => step.required).map((step) => step.id);

test("the banner and the wizard count the same six steps", () => {
  assert.deepEqual(setupProgress([]), { done: 0, total: 6 });
  assert.deepEqual(setupProgress(["business_details"]), { done: 1, total: 6 });
  assert.deepEqual(setupProgress(["business_details", "workspaces", "members", "team_chat", "ai_setup"]), { done: 5, total: 6 });
  assert.deepEqual(setupProgress(ALL), { done: 6, total: 6 });
  assert.deepEqual(setupProgress(["business_details", "an_old_step"]), { done: 1, total: 6 });
});

test("setup is complete with the required steps, with or without AI, as the server says", () => {
  assert.equal(isSetupDone({ setupCompleted: false, completedSteps: REQUIRED }), true);
  assert.equal(isSetupDone({ setupCompleted: false, completedSteps: ALL }), true);
  assert.equal(isSetupDone({ setupCompleted: false, completedSteps: ALL.filter((id) => id !== "team_chat") }), false);
  assert.equal(isSetupDone({ setupCompleted: true, completedSteps: [] }), true);
  assert.equal(isSetupDone({ setupCompleted: false }), false);
});

test("people the Owner invites work in the switched-on workspaces before setup is finished", () => {
  const unfinished = { setupCompleted: false, completedSteps: ["business_details"] };
  const crm = [{ status: "active" }];
  // The Owner sets the company up first; their invitees are not held back by it.
  assert.equal(workspacesOpen("owner", unfinished, crm), false);
  assert.equal(workspacesOpen("agent", unfinished, crm), true);
  assert.equal(workspacesOpen("admin", unfinished, crm), true);
  assert.equal(workspacesOpen("agent", unfinished, []), false);
  assert.equal(workspacesOpen("agent", unfinished, undefined), true);
  // The Owner sees them once the workspaces are chosen, or setup is done.
  assert.equal(workspacesOpen("owner", { ...unfinished, completedSteps: ["workspaces"] }, crm), true);
  assert.equal(workspacesOpen("owner", { setupCompleted: true }, []), true);
  assert.equal(workspacesOpen("owner", undefined, crm), true);
});

test("only the Owner is held back by an unfinished setup, once it is loaded", () => {
  const unfinished = { setupCompleted: false, completedSteps: ["business_details", "workspaces"] };
  assert.equal(setupHolds("owner", unfinished), true);
  assert.equal(setupHolds("admin", unfinished), false);
  assert.equal(setupHolds("owner", undefined), false);
  assert.equal(setupHolds("owner", { setupCompleted: false, completedSteps: REQUIRED }), false);
});

test("during setup only the pages its steps use open", () => {
  for (const href of ["/portfolio?view=companies", "/choose-plan", "/account/security", "/lead-sources", "/plugins?workspace=business&plugin=webhook", "/plugins/connect/google?code=x", "/plugins/oauth/google", "/plugins/meta/callback", "/settings?tab=team"]) assert.equal(opensDuringSetup(href), true, href);
  for (const href of ["/", "/dashboard?workspace=crm-sales", "/leads/1?workspace=crm-sales", "/inbox", "/team?workspace=team-chat", "/settings", "/settings?tab=workspace&view=overview", "/portfolios"]) assert.equal(opensDuringSetup(href), false, href);
});
