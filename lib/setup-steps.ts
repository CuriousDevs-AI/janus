/**
 * The company-setup steps, in order, as the server names them. Setup is complete once every
 * required step is done (backend business/service.py get_setup); "Turn on AI" is optional.
 */
export const SETUP_STEPS = [
  { id: "business_details", required: true },
  { id: "workspaces", required: true },
  { id: "members", required: true },
  { id: "team_chat", required: true },
  { id: "ai_setup", required: false },
  { id: "data_connections", required: true },
] as const;

export type SetupStepId = (typeof SETUP_STEPS)[number]["id"];

/** Whether the company's setup is complete. */
export function isSetupDone(setup: { setupCompleted: boolean; completedSteps?: string[] }) {
  return setup.setupCompleted || SETUP_STEPS.every((step) => !step.required || (setup.completedSteps ?? []).includes(step.id));
}

/** How many of the setup steps are done, out of all of them; unknown names do not count. */
export function setupProgress(completedSteps: string[] = []) {
  return { done: SETUP_STEPS.filter((step) => completedSteps.includes(step.id)).length, total: SETUP_STEPS.length };
}
