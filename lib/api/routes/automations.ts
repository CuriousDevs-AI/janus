/**
 * Extra API paths the browser may call for automations, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const automationsRoutes: RegExp[] = [
  // Per-workflow figures counted on the server, and notices about failed or paused workflows.
  /^business\/automations\/stats$/,
  /^business\/automation-notices(\/read)?$/,
  // Real records to test a draft on.
  /^business\/automation-records$/,
  // Published versions, and restoring one into the draft.
  /^business\/automations\/\d+\/versions(\/\d+\/restore)?$/,
  // The secret a Call a webhook step signs with, for the receiving app.
  /^business\/automations\/\d+\/webhook-secret$/,
  // Acting on a run: turn down an approval, cancel, retry from the failed step.
  /^business\/automations\/executions\/\d+\/(reject|cancel|retry)$/,
  // AI agents (workflows whose single step is "AI decides the next step"): list, save, switch on
  // and off, and their run log.
  /^business\/agents(\/\d+(\/(on|off|runs))?)?$/,
];
