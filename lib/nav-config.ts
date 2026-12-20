import type { LucideIcon } from "lucide-react";
import {
  AudioLines,
  PhoneCall,
  KeyRound,
  LockKeyhole,
  Calculator,
  CreditCard,
  BarChart3,
  TableProperties,
  Bell,
  BookOpen,
  Boxes,
  CalendarCheck,
  Bot,
  Building2,
  CalendarClock,
  ClipboardList,
  Code2,
  Database,
  Truck,
  FileText,
  FileCheck2,
  FlaskConical,
  Gauge,
  GitMerge,
  Hash,
  Handshake,
  ListChecks,
  Mail,
  Monitor,
  LayoutDashboard,
  LayoutTemplate,
  LifeBuoy,
  MessageCircle,
  OctagonAlert,
  Package,
  Plug,
  Radio,
  Receipt,
  ScrollText,
  Settings2,
  ShieldCheck,
  MessageSquare,
  UserRoundPlus,
  TrendingUp,
  Users,
  WalletCards,
  Workflow,
} from "lucide-react";
import type { WorkspaceId } from "@/lib/workspace-config";
import { managesBusiness, seesBusiness } from "@/lib/access";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";

export interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon | React.ComponentType<{ className?: string }>;
  /** The permission the page checks; with a list, any one of them opens it. */
  requiredPermission?: string | string[];
  /** Only in the preview; on real accounts this lives elsewhere (Engage is in Team Chat). */
  demoOnly?: boolean;
  /** Always visible in the sidebar — cannot be hidden by the user. */
  essential?: boolean;
  /** Other pages that live under this item and light it (Products under Quote Settings). */
  alsoFor?: string[];
  /** The server allows the company's Owner alone (by role, not a permission): only they see it listed. */
  ownerOnly?: boolean;
}

/** Whether someone with these permissions sees a menu item that needs `required`. */
export function mayOpenItem(required: NavItem["requiredPermission"], permissions: string[]) {
  if (!required || permissions.includes("*")) return true;
  return (Array.isArray(required) ? required : [required]).some((permission) => permissions.includes(permission));
}

/** Whether a menu (sidebar, ⌘K) lists the item for this person. Opened by address, a page still
 * says why it refuses someone; the menu just doesn't offer what would only refuse them. */
export function listsItem(item: NavItem, session: { permissions: string[]; role: string }) {
  if (item.demoOnly || !mayOpenItem(item.requiredPermission, session.permissions)) return false;
  // A page opened in Business Management (Plugins) is refused to those Business Management is closed to.
  if (/[?&]workspace=business\b/.test(item.href) && !seesBusiness(session.permissions)) return false;
  return !item.ownerOnly || session.role === "owner" || session.permissions.includes("*");
}

export interface NavSection {
  title: string;
  items: NavItem[];
}

/**
 * The menu item a page belongs to: the page is its page (or one that lives under it) and every
 * parameter in its link is on the page; parameters a page adds itself (a chat, an open task, a
 * tab, filters) do not count against it. When two items fit (Quotes and Quote Settings, HR
 * Overview and Employees) the most specific one wins.
 */
export function navItemFor(sections: NavSection[], pathname: string, searchParams: { get(key: string): string | null }): NavItem | undefined {
  const under = (path: string) => pathname === path || pathname.startsWith(`${path}/`);
  const ignored = new Set(["workspace", "period", "company", "preview", "add"]);
  function score(item: NavItem): number {
    const [itemPath, itemQuery] = item.href.split("?");
    // A page that lives under the item (Products under Quote Settings) belongs to it.
    const also = item.alsoFor?.find(under);
    if (also) return also.length * 10;
    if (!under(itemPath)) return -1;
    let matched = 0;
    for (const [key, value] of new URLSearchParams(itemQuery ?? "").entries()) {
      if (ignored.has(key)) continue;
      if (searchParams.get(key) !== value) return -1;
      matched += 1;
    }
    return itemPath.length * 10 + matched;
  }
  let best: NavItem | undefined;
  let bestScore = -1;
  for (const item of sections.flatMap((section) => section.items)) {
    const itemScore = score(item);
    if (itemScore > bestScore) { best = item; bestScore = itemScore; }
  }
  return best;
}

/** CRM navigation stays on the existing routes and is never duplicated. */
/**
 * AI & Automation: one section, the same in every workspace (same items, names, order and
 * permissions). Each page opens for the workspace it is reached from; Knowledge shows that
 * workspace's knowledge and the company-wide, and AI there answers from those only.
 */
export function aiAutomationSection(workspace: WorkspaceId): NavSection {
  const at = (path: string) => `${path}${path.includes("?") ? "&" : "?"}workspace=${workspace}`;
  return {
    title: "AI & Automation",
    items: [
      // In Business it answers from the company's own figures, which need portfolio:read.
      { label: "Janus Intelligence", href: workspace === "portfolio" ? "/portfolio?view=intelligence" : at("/ai"), icon: CuriousdevsLogo, requiredPermission: workspace === "business" ? "portfolio:read" : undefined },
      // The server's agent routes require agents:manage.
      { label: "AI Agents", href: at("/agents"), icon: Bot, requiredPermission: "agents:manage" },
      { label: "Knowledge", href: at("/knowledge"), icon: Database },
      // Approvers (approvals:manage) see the runs waiting for them there.
      { label: "Workflows", href: at("/automations"), icon: Workflow, requiredPermission: ["automations:manage", "approvals:manage"] },
      // Everyone sees their own part of it (how their AI answers did); ai:manage adds the company's.
      { label: "AI Dashboard", href: at("/evaluations"), icon: FlaskConical },
      { label: "AI Usage & Cost", href: at("/usage"), icon: Gauge, requiredPermission: "ai:manage" },
    ],
  };
}

export const crmNavSections: NavSection[] = [
  {
    title: "CRM & Sales",
    items: [
      // Menus follow what the server lets a person read (leads:read_own); pages hide the buttons a
      // read-only role cannot use, and the server checks every change.
      { label: "CRM Overview", href: "/dashboard", icon: LayoutDashboard, requiredPermission: "leads:read_own", essential: true },
      // A company's separate CRMs (a branch or a product line), each with its own stages. Called
      // Pipelines so it is not confused with Business Management → Workspaces (departments).
      { label: "Pipelines", href: "/crm", icon: Building2, requiredPermission: "settings:manage" },
      { label: "Lead Sources", href: "/lead-sources", icon: Radio, requiredPermission: "sources:manage", essential: true },
      { label: "Chats", href: "/inbox", icon: MessageCircle, essential: true },
      { label: "Leads", href: "/leads", icon: UserRoundPlus, requiredPermission: "leads:read_own", essential: true },
      { label: "Deals", href: "/deals", icon: Handshake, requiredPermission: "leads:read_own", essential: true },
      { label: "Customers", href: "/customers", icon: Users, requiredPermission: "leads:read_own", essential: true },
      { label: "Activities", href: "/activities", icon: CalendarCheck, requiredPermission: "leads:read_own" },
      // Public pages where customers pick a time; bookings land in Activities (calendars/booking.py).
      { label: "Booking Links", href: "/booking-links", icon: CalendarClock, requiredPermission: "leads:read_own" },
      { label: "Forecast", href: "/forecast", icon: TrendingUp, requiredPermission: "forecast:submit" },
      { label: "Templates", href: "/templates", icon: FileText, requiredPermission: "templates:manage" },
      { label: "Sequences", href: "/sequences", icon: Mail, requiredPermission: "leads:read_own" },
      { label: "Quotes", href: "/quotes", icon: FileCheck2, requiredPermission: "leads:read_own" },
      { label: "Sales Analytics", href: "/analytics", icon: BarChart3, requiredPermission: "leads:read_own" },
      // Calls from the company's call provider: connect rate, talk time and trackers per rep
      // (callintel/router.py, /v1/call-intel/insights); a rep sees their own calls.
      { label: "Call Insights", href: "/call-insights", icon: PhoneCall, requiredPermission: "leads:read_own" },
      // Reports a person builds, saves, shares and has emailed (crm/report_builder_router.py).
      { label: "Reports", href: "/reports", icon: TableProperties, requiredPermission: "leads:read_own" },
    ],
  },
  aiAutomationSection("crm-sales"),
  {
    // Only what sales needs set up or looked after. Company-wide things (approvals across every
    // department, the audit trail, people and access) live in Business Management, once.
    title: "CRM Management",
    items: [
      // The same page the bell's "See all notifications" opens: one list, not two.
      { label: "Notifications", href: "/notifications", icon: Bell },
      { label: "Duplicates", href: "/duplicates", icon: GitMerge, requiredPermission: "leads:read_all" },
      { label: "Custom Fields", href: "/custom-fields", icon: ListChecks, requiredPermission: "settings:manage" },
      // How leads are scored and graded Hot, Warm or Cold: rules, a learned model, or both.
      { label: "Lead Scoring", href: "/lead-scoring", icon: Gauge, requiredPermission: "settings:manage" },
      // Call recordings transcribed and summarised with the company's AI key; trackers, retention.
      { label: "Call Transcription", href: "/call-settings", icon: AudioLines, requiredPermission: "settings:manage" },
      // The company's own record types (site visits, machines…); each lists under "Custom records".
      { label: "Custom Objects", href: "/custom-objects", icon: Boxes, requiredPermission: "settings:manage" },
      // Sections and order of the company's own fields on lead, deal, customer and custom pages.
      { label: "Page Layouts", href: "/page-layouts", icon: LayoutTemplate, requiredPermission: "settings:manage" },
      // The product catalogue (/products) is opened from here: quotes and deals pick from it.
      { label: "Quote Settings", href: "/quotes/settings", icon: FileText, requiredPermission: "settings:manage", alsoFor: ["/products", "/quotes/price-books"] },
    ],
  },
];

/**
 * Business Management. Each item's requiredPermission is the one its page checks and its server
 * routes require, so nobody is offered a page that would only refuse them.
 */
export const businessNavSections: NavSection[] = [
  {
    title: "Business",
    items: [
      // /business/reports/summary needs reports:read; the company figures beside it need portfolio:read.
      { label: "Business Overview", href: "/settings?tab=workspace&view=overview", icon: LayoutDashboard, requiredPermission: "reports:read", essential: true },
      // Decisions waiting in every workspace, from this company's own records (/portfolio/summary?company=current).
      { label: "Approvals", href: "/approvals", icon: ShieldCheck, requiredPermission: "portfolio:read" },
      { label: "Business Reports", href: "/analytics", icon: BarChart3, requiredPermission: "reports:read" },
    ],
  },
  {
    title: "Management",
    items: [
      { label: "People & Access", href: "/settings?tab=team", icon: Users, requiredPermission: "members:manage" },
      { label: "Workspaces", href: "/settings?tab=workspace&view=workspaces", icon: Building2, requiredPermission: "workspaces:manage" },
      // Who changed what across the company, with filters, details and a CSV download.
      { label: "Audit Logs", href: "/audit?workspace=business", icon: ScrollText, requiredPermission: "settings:manage" },
      { label: "Sign-in & security", href: "/business/security", icon: LockKeyhole, requiredPermission: "settings:manage" },
      // DPDP Act 2023: requests from the people in the CRM, the consent log and the public request form.
      { label: "Privacy & DPDP", href: "/business/privacy", icon: ShieldCheck, requiredPermission: "settings:manage" },
      // Full backups (now and scheduled), restore, and the sandbox company. The server allows the Owner alone.
      { label: "Backups & sandbox", href: "/business/backups", icon: Database, requiredPermission: "workspaces:manage", ownerOnly: true },
      // Everything Janus connects to, connected once for the company; workspaces switch it on.
      { label: "Plugins", href: "/plugins?workspace=business", icon: Plug, requiredPermission: "sources:manage" },
      // API keys for the public REST API and outbound webhooks; its API docs page lives under it.
      { label: "Developers / API", href: "/business/developers", icon: Code2, requiredPermission: "settings:manage", alsoFor: ["/business/api-docs"] },
    ],
  },
  aiAutomationSection("business"),
  // Your own profile, password and notifications are in My account (the menu on your name), the
  // same in every workspace; this menu keeps the company's settings.
  {
    title: "Settings",
    items: [
      { label: "Company Profile", href: "/settings?tab=workspace&view=profile", icon: Building2, requiredPermission: "settings:manage" },
      { label: "Business Settings", href: "/settings?tab=workspace&view=settings", icon: Settings2, requiredPermission: "settings:manage" },
      // The plan is the Owner's account; others are told so on the page.
      { label: "Plan & billing", href: "/business/billing", icon: CreditCard, requiredPermission: "billing:manage" },
    ],
  },
];

/** The Owner's view across every company. Each item is one page of /portfolio. */
export const portfolioNavSections: NavSection[] = [
  { title: "Portfolio", items: [
    { label: "Overview", href: "/portfolio?view=overview", icon: LayoutDashboard, essential: true },
    { label: "Analytics", href: "/portfolio?view=analytics", icon: BarChart3 },
    { label: "Finance", href: "/portfolio?view=finance", icon: WalletCards },
    { label: "Work inbox", href: "/portfolio?view=work", icon: ShieldCheck },
    { label: "Activity", href: "/portfolio?view=activity", icon: ScrollText },
  ] },
  { title: "Manage", items: [
    { label: "Companies", href: "/portfolio?view=companies", icon: Building2, essential: true },
    { label: "Notifications", href: "/portfolio?view=notifications", icon: Bell },
    { label: "Compliance", href: "/portfolio?view=compliance", icon: CalendarCheck },
    { label: "AI Models & Keys", href: "/portfolio?view=ai-keys", icon: KeyRound, requiredPermission: "ai:manage" },
  ] },
  aiAutomationSection("portfolio"),
  { title: "Access", items: [
    { label: "Portfolio access", href: "/portfolio?view=people", icon: Users },
    { label: "Plan and billing", href: "/portfolio?view=billing", icon: CreditCard },
  ] },
];

const moduleNavSections: Record<Exclude<WorkspaceId, "portfolio" | "business" | "crm-sales">, NavSection[]> = {
  "team-chat": [
    { title: "Team Chat", items: [
      { label: "Chat", href: "/team?workspace=team-chat", icon: Hash, essential: true },
    ] },
    aiAutomationSection("team-chat"),
  ],
  "hr-people": [
    { title: "My HR", items: [
      { label: "Home", href: "/workspace/hr-people?view=my-home", icon: LayoutDashboard, essential: true },
      { label: "Engage", href: "/workspace/hr-people?view=engage", icon: CuriousdevsLogo, demoOnly: true },
      { label: "My profile", href: "/workspace/hr-people?view=my-profile", icon: UserRoundPlus },
      { label: "My onboarding", href: "/workspace/hr-people?view=my-onboarding", icon: UserRoundPlus },
      { label: "Document Center", href: "/workspace/hr-people?view=document-center", icon: FileText },
      { label: "My documents", href: "/workspace/hr-people?view=my-documents", icon: FileText },
      { label: "Ask about policy", href: "/workspace/hr-people?view=policy-qa", icon: CuriousdevsLogo },
    ] },
    { title: "Salary", items: [
      { label: "Payslips", href: "/workspace/hr-people?view=my-payslips", icon: Receipt },
      { label: "Reimbursements", href: "/workspace/hr-people?view=my-payslips&tab=reimbursements", icon: WalletCards },
      { label: "Tax Declaration", href: "/workspace/hr-people?view=my-payslips&tab=tax", icon: FileText },
      { label: "Loans & Advances", href: "/workspace/hr-people?view=loans", icon: CreditCard },
    ] },
    { title: "Leave", items: [
      { label: "Leave Apply", href: "/workspace/hr-people?view=leave-apply", icon: ClipboardList },
      { label: "Leave Balances", href: "/workspace/hr-people?view=leave-balances", icon: CalendarClock },
      { label: "Leave Calendar", href: "/workspace/hr-people?view=leave-calendar", icon: CalendarClock },
      { label: "Holiday Calendar", href: "/workspace/hr-people?view=holiday-calendar", icon: CalendarClock },
      { label: "My requests", href: "/workspace/hr-people?view=my-requests", icon: ClipboardList },
    ] },
    { title: "Attendance", items: [
      { label: "Attendance Info", href: "/workspace/hr-people?view=attendance-info", icon: CalendarClock },
      { label: "Regularization & Permission", href: "/workspace/hr-people?view=my-regularization", icon: ClipboardList },
    ] },
    { title: "Team", items: [
      { label: "My Team", href: "/workspace/hr-people?view=team", icon: Users, requiredPermission: "hr:team" },
      { label: "Pending Approvals", href: "/workspace/hr-people?view=approvals", icon: ShieldCheck, requiredPermission: "hr:approve" },
      { label: "Leave Management", href: "/workspace/hr-people?view=leave", icon: CalendarClock, requiredPermission: "hr:read" },
      { label: "Attendance", href: "/workspace/hr-people?view=attendance", icon: CalendarClock, requiredPermission: "hr:read" },
      { label: "Promotions & changes", href: "/workspace/hr-people?view=promotions", icon: Users, requiredPermission: "hr:team" },
      { label: "Performance & Reviews", href: "/workspace/hr-people?view=performance", icon: BarChart3, requiredPermission: "hr:read" },
      { label: "Expenses & Reimbursements", href: "/workspace/hr-people?view=expenses", icon: WalletCards, requiredPermission: "hr:read" },
    ] },
    { title: "Company", items: [
      { label: "HR Overview", href: "/workspace/hr-people", icon: LayoutDashboard, requiredPermission: "hr:read" },
      { label: "Employees", href: "/workspace/hr-people?view=employees", icon: Users, requiredPermission: "hr:read" },
      { label: "Recruitment", href: "/workspace/hr-people?view=recruitment", icon: UserRoundPlus, requiredPermission: "hr:manage" },
      { label: "Onboarding", href: "/workspace/hr-people?view=onboarding", icon: UserRoundPlus, requiredPermission: "hr:manage" },
      { label: "Offboarding", href: "/workspace/hr-people?view=offboarding", icon: ClipboardList, requiredPermission: "hr:manage" },
      { label: "Documents", href: "/workspace/hr-people?view=documents", icon: FileText, requiredPermission: "hr:read" },
      { label: "Signature & Audit", href: "/workspace/hr-people?view=signatures", icon: FileCheck2, requiredPermission: "hr:manage" },
      { label: "Payroll", href: "/workspace/hr-people?view=payroll", icon: Receipt, requiredPermission: "hr:payroll:read" },
      { label: "CTC & Salary Structure", href: "/workspace/hr-people?view=ctc", icon: Calculator, requiredPermission: "hr:payroll:read" },
      { label: "Shifts & Roster", href: "/workspace/hr-people?view=shifts", icon: CalendarClock, requiredPermission: "hr:read" },
      { label: "Training", href: "/workspace/hr-people?view=training", icon: BookOpen, requiredPermission: "hr:read" },
      { label: "My Assets & Requests", href: "/workspace/hr-people?view=assets", icon: Monitor, requiredPermission: "hr:read" },
      { label: "Loans & Advances", href: "/workspace/hr-people?view=loans", icon: CreditCard, requiredPermission: "hr:read" },
      { label: "HR Reports", href: "/workspace/hr-people?view=reports", icon: FileText, requiredPermission: "hr:read" },
      { label: "HR Compliance", href: "/workspace/hr-people?view=compliance", icon: ShieldCheck, requiredPermission: "hr:read" },
      { label: "PF, ESI & Challans", href: "/workspace/hr-people?view=statutory", icon: FileCheck2, requiredPermission: "hr:payroll:read" },
    ] },
    aiAutomationSection("hr-people"),
    { title: "Admin", items: [
      { label: "Departments & roles", href: "/workspace/hr-people?view=organization", icon: Users, requiredPermission: "hr:manage" },
      { label: "HR Settings", href: "/workspace/hr-people?view=settings", icon: Settings2, requiredPermission: "hr:manage" },
    ] },
  ],
  "finance-accounting": [
    { title: "Overview", items: [
      { label: "Finance Overview", href: "/workspace/finance-accounting", icon: LayoutDashboard, essential: true },
      { label: "Financial Ratios", href: "/workspace/finance-accounting?view=ratios", icon: TrendingUp },
      { label: "Day Book", href: "/workspace/finance-accounting?view=day-book", icon: BookOpen },
    ] },
    { title: "Masters", items: [
      { label: "Chart of Accounts", href: "/workspace/finance-accounting?view=chart-of-accounts", icon: BookOpen },
      { label: "Cost Centers", href: "/workspace/finance-accounting?view=cost-centers", icon: Building2 },
      { label: "Vendor Master", href: "/workspace/finance-accounting?view=vendor-master", icon: Users },
      { label: "Customer Master", href: "/workspace/finance-accounting?view=customer-master", icon: Users },
      { label: "Multi-Currency", href: "/workspace/finance-accounting?view=multi-currency", icon: CreditCard },
    ] },
    { title: "Sales & Receivables", items: [
      { label: "Income & Revenue", href: "/workspace/finance-accounting?view=income", icon: BarChart3 },
      { label: "Quotations", href: "/workspace/finance-accounting?view=quotations", icon: FileText },
      { label: "Invoices", href: "/workspace/finance-accounting?view=invoices", icon: Receipt },
      { label: "Recurring Invoices", href: "/workspace/finance-accounting?view=recurring-invoices", icon: CalendarClock },
      { label: "Credit Notes", href: "/workspace/finance-accounting?view=credit-notes", icon: Receipt },
      { label: "Debit Notes", href: "/workspace/finance-accounting?view=debit-notes", icon: FileText },
      { label: "Payments & Receivables", href: "/workspace/finance-accounting?view=receivables", icon: Handshake },
      { label: "Payment Reminders", href: "/workspace/finance-accounting?view=payment-reminders", icon: Bell },
      { label: "Receipt Vouchers", href: "/workspace/finance-accounting?view=receipt-vouchers", icon: Receipt },
    ] },
    { title: "Purchases & Payables", items: [
      { label: "Purchase Orders", href: "/workspace/finance-accounting?view=purchase-orders", icon: ClipboardList },
      { label: "Bills & Payables", href: "/workspace/finance-accounting?view=payables", icon: FileText },
      { label: "Expenses & Petty Cash", href: "/workspace/finance-accounting?view=expenses", icon: WalletCards },
      { label: "Payment Vouchers", href: "/workspace/finance-accounting?view=payment-vouchers", icon: FileText },
      { label: "Advance Payments", href: "/workspace/finance-accounting?view=advance-payments", icon: CreditCard },
    ] },
    { title: "Banking & Cash", items: [
      { label: "Cash & Bank Book", href: "/workspace/finance-accounting?view=cash-bank-book", icon: BookOpen },
      { label: "Cash Flow", href: "/workspace/finance-accounting?view=cash-flow", icon: BarChart3 },
      { label: "Bank Reconciliation", href: "/workspace/finance-accounting?view=reconciliation", icon: Handshake },
      { label: "Contra Entries", href: "/workspace/finance-accounting?view=contra-entries", icon: Handshake },
      { label: "Fund Requests", href: "/workspace/finance-accounting?view=funds", icon: Gauge },
    ] },
    { title: "Accounting", items: [
      { label: "Journal Entries", href: "/workspace/finance-accounting?view=journal-entries", icon: BookOpen },
      { label: "Party Ledger", href: "/workspace/finance-accounting?view=party-ledger", icon: ScrollText },
      { label: "Trial Balance", href: "/workspace/finance-accounting?view=trial-balance", icon: Calculator },
      { label: "Profit & Loss", href: "/workspace/finance-accounting?view=profit-loss", icon: FileText },
      { label: "Balance Sheet", href: "/workspace/finance-accounting?view=balance-sheet", icon: FileText },
      { label: "Fixed Assets", href: "/workspace/finance-accounting?view=fixed-assets", icon: Database },
    ] },
    { title: "Tax & Compliance", items: [
      { label: "GST Returns", href: "/workspace/finance-accounting?view=gst", icon: FileText },
      { label: "TDS Compliance", href: "/workspace/finance-accounting?view=tds", icon: ShieldCheck },
      { label: "E-Invoicing", href: "/workspace/finance-accounting?view=e-invoicing", icon: FileCheck2 },
    ] },
    { title: "Budgets & Planning", items: [
      { label: "Budgets", href: "/workspace/finance-accounting?view=budgets", icon: Gauge },
      { label: "Payroll & HR Costs", href: "/workspace/finance-accounting?view=hr-costs", icon: Users },
    ] },
    { title: "Controls", items: [
      { label: "Approvals Queue", href: "/workspace/finance-accounting?view=approvals", icon: ShieldCheck },
      { label: "Month-End Close", href: "/workspace/finance-accounting?view=month-end", icon: ShieldCheck },
      { label: "Period Locks", href: "/workspace/finance-accounting?view=periods", icon: ShieldCheck },
      { label: "FY Closing", href: "/workspace/finance-accounting?view=fy-closing", icon: ShieldCheck },
      { label: "Audit Trail Export", href: "/workspace/finance-accounting?view=audit-export", icon: FileCheck2 },
    ] },
    aiAutomationSection("finance-accounting"),
  ],
  "projects-delivery": [
    { title: "Projects & Delivery", items: [
      { label: "Projects Overview", href: "/workspace/projects-delivery", icon: LayoutDashboard, essential: true },
      { label: "All Projects", href: "/workspace/projects-delivery?view=projects", icon: ClipboardList },
      { label: "Tasks & Work Items", href: "/workspace/projects-delivery?view=tasks", icon: FileText },
      { label: "Milestones & Deliverables", href: "/workspace/projects-delivery?view=milestones", icon: CalendarClock },
      { label: "Change Requests", href: "/workspace/projects-delivery?view=changes", icon: Workflow },
      { label: "Resource Allocation", href: "/workspace/projects-delivery?view=resources", icon: Users },
      { label: "Timesheets", href: "/workspace/projects-delivery?view=timesheets", icon: CalendarClock },
      { label: "Project Calendar", href: "/workspace/projects-delivery?view=calendar", icon: CalendarClock },
      { label: "Client Delivery", href: "/workspace/projects-delivery?view=client-delivery", icon: Handshake },
      { label: "Project Timeline", href: "/workspace/projects-delivery?view=timeline", icon: MessageSquare },
      { label: "Project Reports", href: "/workspace/projects-delivery?view=reports", icon: BarChart3 },
    ] },
    aiAutomationSection("projects-delivery"),
  ],
  "customer-support": [
    { title: "Customer Support & Success", items: [
      { label: "Support Overview", href: "/workspace/customer-support", icon: LayoutDashboard, essential: true },
      { label: "Tickets", href: "/workspace/customer-support?view=tickets", icon: LifeBuoy, essential: true },
      { label: "Customers", href: "/customers?workspace=customer-support", icon: Users },
      { label: "Queues & Assignments", href: "/workspace/customer-support?view=queues", icon: Users },
      { label: "SLA Management", href: "/workspace/customer-support?view=sla", icon: Gauge },
      { label: "Customer Feedback", href: "/workspace/customer-support?view=feedback", icon: MessageCircle },
      { label: "Renewals & Success", href: "/workspace/customer-support?view=renewals", icon: Handshake },
      { label: "Support Reports", href: "/workspace/customer-support?view=reports", icon: BarChart3 },
    ] },
    aiAutomationSection("customer-support"),
  ],
  "operations-inventory": [
    { title: "Operations & Inventory", items: [
      { label: "Operations Overview", href: "/workspace/operations-inventory", icon: LayoutDashboard, essential: true },
      { label: "Inventory", href: "/workspace/operations-inventory?view=inventory", icon: Package, essential: true },
      { label: "Products & Stock", href: "/workspace/operations-inventory?view=products", icon: Package },
      { label: "Warehouses & Locations", href: "/workspace/operations-inventory?view=warehouses", icon: Building2 },
      { label: "Physical Count", href: "/workspace/operations-inventory?view=counts", icon: Database },
      { label: "Transit Transfers", href: "/workspace/operations-inventory?view=transfers", icon: Truck },
      { label: "Workflows", href: "/workspace/operations-inventory?view=workflows", icon: ShieldCheck },
      { label: "Procurement", href: "/workspace/operations-inventory?view=procurement", icon: FileText },
      { label: "Purchase Orders", href: "/workspace/operations-inventory?view=purchase-orders", icon: Receipt },
      { label: "Vendors", href: "/workspace/operations-inventory?view=vendors", icon: Users },
      { label: "Orders & Fulfillment", href: "/workspace/operations-inventory?view=orders", icon: Handshake },
      { label: "Operations Reports", href: "/workspace/operations-inventory?view=reports", icon: BarChart3 },
    ] },
    aiAutomationSection("operations-inventory"),
  ],
  "it-infrastructure": [
    { title: "IT & Infrastructure", items: [
      { label: "IT Overview", href: "/workspace/it-infrastructure", icon: LayoutDashboard, essential: true },
      { label: "IT Helpdesk", href: "/workspace/it-infrastructure?view=helpdesk", icon: LifeBuoy, essential: true },
      { label: "Incidents", href: "/workspace/it-infrastructure?view=incidents", icon: OctagonAlert },
      { label: "Problem Management", href: "/workspace/it-infrastructure?view=problems", icon: GitMerge },
      { label: "Change Management", href: "/workspace/it-infrastructure?view=changes", icon: Workflow },
      { label: "Infrastructure Monitoring", href: "/workspace/it-infrastructure?view=monitoring", icon: Gauge },
    ] },
    { title: "Assets & Access", items: [
      { label: "IT Assets", href: "/workspace/it-infrastructure?view=assets", icon: Database },
      { label: "Access Management", href: "/workspace/it-infrastructure?view=access", icon: ShieldCheck },
      { label: "Software & Licenses", href: "/workspace/it-infrastructure?view=licenses", icon: Plug },
      { label: "Software Requests", href: "/workspace/it-infrastructure?view=software-requests", icon: ClipboardList },
    ] },
    { title: "Vendors & Network", items: [
      { label: "Vendors & Contracts", href: "/workspace/it-infrastructure?view=vendor-contracts", icon: Handshake },
      { label: "Network & Domains", href: "/workspace/it-infrastructure?view=network", icon: Monitor },
    ] },
    { title: "People & Policies", items: [
      { label: "IT Onboarding", href: "/workspace/it-infrastructure?view=onboarding-checklists", icon: UserRoundPlus },
      { label: "IT Policies", href: "/workspace/it-infrastructure?view=it-policies", icon: FileCheck2 },
    ] },
    { title: "Reports & Settings", items: [
      { label: "IT Reports", href: "/workspace/it-infrastructure?view=reports", icon: BarChart3 },
      { label: "IT Settings", href: "/workspace/it-infrastructure?view=it-settings", icon: Settings2 },
    ] },
    aiAutomationSection("it-infrastructure"),
  ],
};

/** Whether a person may open a Business Management page: the workspace, and the permission of the
 * menu item the page belongs to. Other pages (setup, the AI key) are the Owner's and admins';
 * /business and its old addresses (/business/overview) only lead on to a page that checks itself. */
export function mayOpenBusinessPage(pathname: string, searchParams: { get(key: string): string | null }, permissions: string[]) {
  if (!seesBusiness(permissions)) return false;
  const item = navItemFor(businessNavSections, pathname, searchParams);
  if (item) return mayOpenItem(item.requiredPermission, permissions);
  return pathname === "/business" || pathname.startsWith("/business/") || managesBusiness(permissions);
}

export function getNavSectionsForWorkspace(workspaceId: WorkspaceId): NavSection[] {
  if (workspaceId === "crm-sales") return crmNavSections;
  if (workspaceId === "business") return businessNavSections;
  if (workspaceId === "portfolio") return portfolioNavSections;
  return moduleNavSections[workspaceId];
}

export function appendWorkspace(href: string, workspaceId: WorkspaceId) {
  if (/[?&]workspace=/.test(href)) return href;
  const separator = href.includes("?") ? "&" : "?";
  return `${href}${separator}workspace=${workspaceId}`;
}

export const CRM_ROUTE_PREFIXES = crmNavSections[0].items.map((item) => item.href);

export function isCrmRoute(pathname: string) {
  return CRM_ROUTE_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

/** Kept for existing consumers; new consumers should select by workspace. */
export const navSections = crmNavSections;
