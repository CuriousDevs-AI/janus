/**
 * Which workspaces a signed-in person may open, from their role's permissions. The API enforces
 * the same rules; this keeps the menus from offering what would only be refused.
 */

export const WORKSPACE_PERMISSION: Record<string, string> = {
  "crm-sales": "leads:read_own",
  "hr-people": "hr:self",
  "finance-accounting": "billing:manage",
  "projects-delivery": "projects:manage",
  "customer-support": "leads:read_team",
  "operations-inventory": "stock:adjust",
  "it-infrastructure": "it:manage",
};

function has(permissions: string[], permission: string) {
  return permissions.includes("*") || permissions.includes(permission);
}

/** Business Management (company overview, people, workspaces, settings) is for owners and admins. */
export function managesBusiness(permissions: string[]) {
  return has(permissions, "workspaces:manage") || has(permissions, "settings:manage");
}

/** Business Management opens for those who manage the business and for roles given the company's
 * figures (reports:read: Business Overview and Business Reports, as a Finance manager has); each of
 * its pages still needs the permission its menu item names. The server's approval links follow the
 * same rule (business/engine.py SEES_BUSINESS): an approver it does not open is sent elsewhere. */
export function seesBusiness(permissions: string[]) {
  return managesBusiness(permissions) || has(permissions, "reports:read");
}

/** Plugins is a Business Management page: connecting sources (sources:manage) opens it only for those
 * Business Management opens for. A link to it is offered by this rule. */
export function mayOpenPlugins(permissions: string[]) {
  return seesBusiness(permissions) && has(permissions, "sources:manage");
}

export function mayOpenWorkspace(id: string, permissions: string[]) {
  if (id === "team-chat") return true;
  if (id === "business") return seesBusiness(permissions);
  // People managers see HR & People for the company's people, without their own HR record.
  if (id === "hr-people" && has(permissions, "members:manage")) return true;
  const required = WORKSPACE_PERMISSION[id];
  return required ? has(permissions, required) : false;
}

type WorkspaceEntry = { id: string; name: string; description: string };
const BUSINESS: WorkspaceEntry = { id: "business", name: "Business Management", description: "Overview, people, workspaces, reports and settings." };
const CRM: WorkspaceEntry = { id: "crm-sales", name: "CRM & Sales", description: "Leads, deals, conversations and customer operations." };
/** Team Chat serves the whole company, so it is in every list of workspaces. */
const TEAM_CHAT: WorkspaceEntry = { id: "team-chat", name: "Team Chat", description: "Channels, direct messages, voice and screen sharing." };

/**
 * The workspaces a person may open in this company (the sidebar's switcher and ⌘K): Business
 * Management, the workspaces switched on (GET /workspaces), and Team Chat, kept to what their
 * permissions open. None until the company has a workspace switched on.
 */
export function openableWorkspaces(switchedOn: Array<{ type: string; name: string; description: string; status: string }> | undefined, ready: boolean, permissions: string[]): WorkspaceEntry[] {
  if (!ready) return [];
  const fromApi = (switchedOn ?? []).filter((item) => item.status === "active").map((item) => ({ id: item.type.replaceAll("_", "-"), name: item.name, description: item.description })).filter((item) => item.id !== "business");
  const list = [BUSINESS, ...(fromApi.length ? fromApi : [CRM])];
  return (list.some((item) => item.id === "team-chat") ? list : [...list, TEAM_CHAT]).filter((item) => mayOpenWorkspace(item.id, permissions));
}

type PortfolioTenant = { role: string; status: string; portfolio?: boolean };

/** Built-in roles holding portfolio:read, for a server that does not say so company by company yet. */
const PORTFOLIO_ROLES = ["owner", "admin", "group_admin", "company_admin", "finance_manager", "operations_manager", "group_finance", "group_analyst"];

/** Whether the person's role in this company, built-in or the company's own, opens the Portfolio
 * (portfolio:read, which the server reads from the role: /me tenants[].portfolio). */
export function sharesPortfolio(tenant: PortfolioTenant) {
  return tenant.status === "active" && (tenant.portfolio ?? PORTFOLIO_ROLES.includes(tenant.role));
}

/** Whether any of a person's companies shows them the Portfolio. */
export function seesPortfolio(tenants: PortfolioTenant[]) {
  return tenants.some(sharesPortfolio);
}
/** Whether a company is one of the person's Portfolio companies, whose logo and figures they read:
 * one that shares the Portfolio with them, and not a sandbox (a copy for trying things). */
export function portfolioCompany(tenant: PortfolioTenant & { sandbox?: boolean }) {
  return !tenant.sandbox && sharesPortfolio(tenant);
}
/** Portfolio roles that include money. */
export const MONEY_ROLES = ["owner", "group_admin", "company_admin", "finance_manager", "group_finance"];
export const roleLabel = (role: string) => ({ owner: "Owner", admin: "Admin", manager: "Manager", agent: "Agent", group_finance: "Group finance", group_analyst: "Read-only", group_admin: "Portfolio administrator", company_admin: "Company administrator", finance_manager: "Finance manager", operations_manager: "Operations manager" } as Record<string, string>)[role] ?? role;

/** Where a person starts after signing in: the first workspace they can work in. */
export function homeForPermissions(permissions: string[]) {
  if (managesBusiness(permissions)) return "/settings?tab=workspace&view=overview&workspace=business";
  // A group role works across companies, so it starts on the Portfolio.
  if (has(permissions, "portfolio:read")) return "/portfolio?view=overview";
  if (has(permissions, "leads:write")) return "/dashboard?workspace=crm-sales";
  if (has(permissions, "leads:read_own")) return "/leads?workspace=crm-sales";
  return "/team?workspace=team-chat";
}

/** The workspace a person's home page is in, for the menus of a page they cannot open. */
export function homeWorkspace(permissions: string[]) {
  return new URLSearchParams(homeForPermissions(permissions).split("?")[1]).get("workspace") ?? "team-chat";
}

/** Workspaces whose permission can be given to one member on top of their role (the server's GRANTABLE). */
export const GRANTABLE_WORKSPACES = ["finance-accounting", "operations-inventory", "projects-delivery", "it-infrastructure"];
