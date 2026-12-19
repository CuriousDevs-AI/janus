// Run with: node --test lib/company/setup-steps.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { SETUP_STEPS, isSetupDone, setupProgress } from "./setup-steps.ts";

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
