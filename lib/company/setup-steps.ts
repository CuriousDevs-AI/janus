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

/**
 * Whether the sidebar shows the workspaces switched on (else only Business Management). Setup is
 * the Owner's (app-shell sends only them to it): until they have chosen the workspaces they set
 * the company up first. Everyone else works in the workspaces already switched on. `undefined`
 * is "not loaded yet".
 */
export function workspacesOpen(
  role: string,
  setup: { setupCompleted: boolean; completedSteps?: string[] } | undefined,
  workspaces: { status: string }[] | undefined,
) {
  const switchedOn = Boolean(workspaces?.some((item) => item.status === "active"));
  if (role !== "owner") return !workspaces || switchedOn;
  return !setup || isSetupDone(setup) || ((setup.completedSteps ?? []).includes("workspaces") && switchedOn);
}

/**
 * Whether an unfinished setup holds this person back: only the Owner, whose setup it is to finish.
 * Not held back until the setup is loaded.
 */
export function setupHolds(role: string, setup: { setupCompleted: boolean; completedSteps?: string[] } | undefined) {
  return role === "owner" && setup !== undefined && !isSetupDone(setup);
}

// Until setup is done, only the setup itself and the pages its steps send you to are reachable:
// the Portfolio (where the wizard is), choosing a plan, your account, inviting people (People &
// Access), and connecting lead sources: Lead Sources and Plugins, where each one is connected and
// where a provider's sign-in returns to.
const SETUP_PAGES = ["/choose-plan", "/portfolio", "/verify-email", "/account", "/setup", "/lead-sources", "/plugins"];

/** Whether a page (path, with its query) opens while setup is unfinished; app-shell sends the rest to Company Setup. */
export function opensDuringSetup(href: string) {
  const [path, query] = href.split("?");
  return SETUP_PAGES.some((page) => path === page || path.startsWith(`${page}/`))
    || (path === "/settings" && new URLSearchParams(query).get("tab") === "team");
}
