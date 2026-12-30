/** What the sign-in pages say Janus does. Every line names something a person can open in Janus today
 * (see lib/nav-config.ts): change it here when a workspace gains or loses a feature. */
export type ModuleId = "sales" | "finance" | "hr" | "projects" | "inventory" | "support" | "it";

export const MODULES: { id: ModuleId; name: string; text: string }[] = [
  { id: "sales", name: "Sales", text: "Leads from every channel, follow-ups, deals and GST quotes." },
  { id: "finance", name: "Finance", text: "Invoices, bills, expenses, bank reconciliation, profit and loss." },
  { id: "hr", name: "HR", text: "Attendance, leave, payroll with PF and ESI, hiring and reviews." },
  { id: "projects", name: "Projects", text: "Tasks, milestones, timesheets and change requests." },
  { id: "inventory", name: "Inventory", text: "Stock, warehouses, purchase orders and dispatch." },
  { id: "support", name: "Support", text: "Tickets, response times, customer feedback and renewals." },
  { id: "it", name: "IT", text: "Helpdesk, company assets, software licences and access." },
];

export type PointId = "teams" | "payment" | "people" | "ai";

/** The four points beside the cube. Pointing at one lights the workspaces it is about. */
export const POINTS: { id: PointId; title: string; text: string; modules: ModuleId[] }[] = [
  { id: "teams", title: "Every team in one place", text: "Sales, finance, HR, projects, inventory, support and IT share one login. Each person sees only what their role allows.", modules: MODULES.map((module) => module.id) },
  { id: "payment", title: "From enquiry to payment", text: "Leads from IndiaMART, JustDial, Meta, WhatsApp and calls become deals, GST quotes and invoices, with payments tracked.", modules: ["sales", "finance"] },
  { id: "people", title: "People and daily work", text: "Attendance, leave, payroll, tasks and approvals, with changes kept in the audit log.", modules: ["hr", "projects"] },
  { id: "ai", title: "AI that helps, you decide", text: "Ask in English or Hinglish. Janus answers from your customer records and documents, and prepares the next step for you to approve.", modules: ["sales", "support"] },
];
