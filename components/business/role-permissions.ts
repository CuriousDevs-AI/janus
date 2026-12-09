/**
 * Every permission a role can hold, in the words an owner would use, grouped by the workspace it
 * opens or works in. The server's list (/roles/permissions) decides what can be chosen; anything it
 * knows that is not named here is shown under "Other" by its key, so nothing is hidden.
 */
export type PermissionGroup = { title: string; items: [key: string, label: string][] };

export const PERMISSION_GROUPS: PermissionGroup[] = [
  { title: "CRM & Sales", items: [
    ["leads:read_own", "Open CRM & Sales and work their own leads and deals"],
    ["leads:write", "Add and change leads, deals and customers"],
    ["leads:read_all", "See every lead and deal in the company"],
    ["leads:assign", "Hand leads to other people"],
    ["sources:manage", "Connect where leads come from (forms, ads, WhatsApp)"],
    ["channels:manage", "Set up chat and messaging channels"],
    ["templates:manage", "Write message templates"],
    ["messages:send_marketing", "Send marketing messages"],
    ["sequences:manage", "Build follow-up sequences"],
    ["quotes:approve", "Approve quotes above the discount limit"],
    ["goals:manage", "Set sales goals and targets"],
    ["forecast:submit", "Submit their own forecast"],
    ["forecast:adjust", "Adjust the team's forecast"],
    ["forecast:read_all", "See every forecast"],
  ] },
  { title: "Customer Support", items: [
    ["leads:read_team", "Open Customer Support, and see their team's leads in CRM"],
  ] },
  { title: "HR & People", items: [
    ["hr:team", "Look after their own team: leave, attendance, reviews"],
    ["hr:approve", "Approve leave, attendance and expenses"],
    ["hr:read", "See every employee record, leave and attendance"],
    ["hr:manage", "Run HR: hiring, onboarding, policies and HR settings"],
    ["announcements:post", "Post company announcements"],
  ] },
  { title: "Finance & Accounting", items: [
    ["billing:manage", "Open Finance: invoices, bills, payments and bank lines"],
  ] },
  { title: "Projects & Delivery", items: [
    ["projects:manage", "Open Projects: projects, milestones, tasks and timesheets"],
  ] },
  { title: "Operations & Inventory", items: [
    ["stock:adjust", "Open Operations: stock, purchases and dispatches"],
  ] },
  { title: "IT & Infrastructure", items: [
    ["it:manage", "Open IT: helpdesk, assets, access and change requests"],
  ] },
  { title: "Business Management", items: [
    ["members:manage", "Invite people, switch them off and give extra access"],
    ["roles:manage", "Change people's roles and make the company's own roles"],
    ["settings:manage", "Change business settings and read the audit trail"],
    ["workspaces:manage", "Switch workspaces on and off, and export all records"],
    ["approvals:manage", "Decide approvals waiting in the workspaces"],
    ["reports:read", "Read the business's reports"],
  ] },
  { title: "AI & Automation", items: [
    ["ai:manage", "Set up AI: models, keys and usage"],
    ["agents:manage", "Set up AI agents"],
    ["automations:manage", "Build and switch on workflows"],
    ["knowledge:manage", "Add and change what Janus knows"],
  ] },
  { title: "Portfolio", items: [
    ["portfolio:read", "See this company's figures on the Portfolio"],
    ["portfolio:finance", "See this company's money on the Portfolio"],
  ] },
];

const LABELS = new Map(PERMISSION_GROUPS.flatMap((group) => group.items));

/**
 * What a permission needs, as the server applies it (org/service.py with_implied): seeing a team's
 * or every lead, and changing leads and deals, come with opening CRM & Sales.
 */
const NEEDS: Record<string, string> = { "leads:read_team": "leads:read_own", "leads:read_all": "leads:read_own", "leads:write": "leads:read_own" };

/** The ticks after ticking or unticking one: ticking brings what it needs, unticking drops what needs it. */
export function toggled(current: Set<string>, key: string): Set<string> {
  const next = new Set(current);
  if (next.has(key)) {
    next.delete(key);
    for (const [other, need] of Object.entries(NEEDS)) if (need === key) next.delete(other);
  } else {
    next.add(key);
    if (NEEDS[key]) next.add(NEEDS[key]);
  }
  return next;
}

/** The plain-English name of a permission, or its key when Janus has no words for it yet. */
export const permissionLabel = (key: string) => LABELS.get(key) ?? key;

/** The groups for the permissions the server allows, with any it knows that are not named here. */
export function groupsFor(allowed: string[]): PermissionGroup[] {
  const known = new Set(allowed);
  const groups = PERMISSION_GROUPS.map((group) => ({ ...group, items: group.items.filter(([key]) => known.has(key)) })).filter((group) => group.items.length);
  const other = allowed.filter((key) => !LABELS.has(key));
  return other.length ? [...groups, { title: "Other", items: other.map((key) => [key, key] as [string, string]) }] : groups;
}
