import type { KnowledgeArea } from "@/lib/api/knowledge-types";

/**
 * What each workspace's knowledge is for. Knowledge is one feature across Janus, but a sales
 * team teaches it price lists and an HR team leave rules, so the page speaks to each.
 */
export const AREA_COPY: Record<KnowledgeArea, {
  title: string;
  description: string;
  /** The empty state's heading: "Teach AI …". */
  teach: string;
  empty: string;
  /** Who asks, for the test box: "Ask what … would ask". */
  asker: string;
  examples: string;
  starters: { tab: "file" | "url" | "text" | "fact"; label: string }[];
}> = {
  company: {
    title: "Knowledge",
    description: "Everything Janus AI may answer from, in every workspace you can open. Each source belongs to one workspace, or to the whole company.",
    teach: "about your business",
    asker: "someone at your company",
    examples: "office timings? · holiday on Diwali? · company PAN",
    empty: "Add what every team should know: office timings, holidays, company profile.",
    starters: [{ tab: "text", label: "Company profile" }, { tab: "fact", label: "Office timings" }, { tab: "file", label: "Holiday list" }],
  },
  "crm-sales": {
    title: "Sales knowledge",
    description: "Price lists, catalogues, FAQs and website pages. Chat suggestions and Janus Intelligence quote these and show which ones they used; nothing is sent to a customer without you.",
    teach: "your prices and products",
    asker: "a customer",
    examples: "2 inch pipe ka rate? · warranty on motors? · रिफंड कितने दिन में",
    empty: "Add your price list, catalogue, FAQ or website once. Chat suggestions then quote your real prices and policies instead of saying “let me check”.",
    starters: [{ tab: "file", label: "Price list (Excel)" }, { tab: "file", label: "Catalogue (PDF)" }, { tab: "text", label: "FAQ" }, { tab: "url", label: "Website page" }],
  },
  "customer-support": {
    title: "Support knowledge",
    description: "Help articles, return and warranty rules, troubleshooting steps. Replies to customers are suggested from these, with the source shown.",
    teach: "your support answers",
    asker: "a customer",
    examples: "return in how many days? · warranty claim kaise kare?",
    empty: "Add your return policy, warranty terms and common fixes, so support replies are the same every time.",
    starters: [{ tab: "text", label: "Return policy" }, { tab: "text", label: "Warranty terms" }, { tab: "fact", label: "Common question" }, { tab: "url", label: "Help page" }],
  },
  "hr-people": {
    title: "HR knowledge",
    description: "Policies employees ask about: leave, attendance, reimbursements, the handbook. “Ask about policy” answers from these, quoting the rule and where it is written.",
    teach: "your HR policies",
    asker: "an employee",
    examples: "how many paid leaves? · notice period kitna hai? · छुट्टी कैसे लूं",
    empty: "Add your leave policy, handbook and reimbursement rules. Employees then get the exact rule, with its source, instead of asking HR.",
    starters: [{ tab: "file", label: "Employee handbook" }, { tab: "text", label: "Leave policy" }, { tab: "text", label: "Reimbursement rules" }, { tab: "fact", label: "Holiday" }],
  },
  "hr-private": {
    title: "HR team knowledge",
    description: "Pay bands, case notes and HR-only procedures. Only people who see the company's HR read these; employees never do.",
    teach: "your HR team's own rules",
    asker: "someone in HR",
    examples: "salary band for sales manager? · warning letter steps?",
    empty: "Add what only HR should see: pay bands, disciplinary steps, case handling.",
    starters: [{ tab: "file", label: "Pay bands" }, { tab: "text", label: "Disciplinary steps" }],
  },
  "finance-accounting": {
    title: "Finance knowledge",
    description: "Payment terms, approval limits, expense rules and accounting notes, for the finance team's AI questions.",
    teach: "your finance rules",
    asker: "the finance team",
    examples: "vendor payment terms? · who approves above ₹50,000?",
    empty: "Add your payment terms, approval limits and expense rules.",
    starters: [{ tab: "text", label: "Payment terms" }, { tab: "text", label: "Approval limits" }, { tab: "file", label: "Expense policy" }],
  },
  "projects-delivery": {
    title: "Projects knowledge",
    description: "Delivery checklists, scope templates and client handover notes, for the projects team's AI questions.",
    teach: "your delivery process",
    asker: "the projects team",
    examples: "handover checklist? · change request steps?",
    empty: "Add your delivery checklist and handover steps.",
    starters: [{ tab: "text", label: "Delivery checklist" }, { tab: "file", label: "Scope template" }],
  },
  "operations-inventory": {
    title: "Operations knowledge",
    description: "Stock rules, packing and dispatch steps, supplier notes, for the operations team's AI questions.",
    teach: "your stock and dispatch rules",
    asker: "the operations team",
    examples: "reorder level for pipes? · dispatch steps?",
    empty: "Add your packing and dispatch steps and reorder rules.",
    starters: [{ tab: "text", label: "Dispatch steps" }, { tab: "text", label: "Reorder rules" }, { tab: "file", label: "Supplier list" }],
  },
  "it-infrastructure": {
    title: "IT knowledge",
    description: "How-to articles, runbooks and IT policies. People find the fix themselves, and IT answers from the same articles.",
    teach: "your IT how-tos",
    asker: "an employee",
    examples: "VPN kaise connect kare? · reset my password · printer not working",
    empty: "Add how-to articles (VPN, Wi-Fi, printer, passwords) and your IT policies.",
    starters: [{ tab: "text", label: "How-to article" }, { tab: "text", label: "IT policy" }, { tab: "file", label: "Runbook" }],
  },
};

const AREAS = Object.keys(AREA_COPY) as KnowledgeArea[];

/** The knowledge area of the workspace a page was opened from; null for Business, Team Chat and
 * the Portfolio, which show everything the person may read. */
export function areaOf(workspace: string | null | undefined): KnowledgeArea | null {
  return workspace && workspace !== "company" && (AREAS as string[]).includes(workspace) ? (workspace as KnowledgeArea) : null;
}
