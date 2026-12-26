/** Invoices raised at a fixed interval for a subscription or retainer: the schedules and their dates. */

export type Frequency = "monthly" | "quarterly" | "half-yearly" | "yearly";
export const PERIOD_MONTHS: Record<Frequency, number> = { monthly: 1, quarterly: 3, "half-yearly": 6, yearly: 12 };

export interface RecurringInvoice {
  id: string; customer: string; customerCompany: string; item: string; hsn: string; rate: number; gstRate: number; sameState: boolean;
  frequency: Frequency; nextDate: string; active: boolean; invoicesRaised: number; createdBy: string;
  /** The day of the month it was set up for, so the 31st is the 31st again after February. */
  dayOfMonth: number;
}

/** The examples every company starts with: their customers do not exist, so they are never invoiced. */
const EXAMPLES: RecurringInvoice[] = [
  { id: "ri-1", customer: "Priya Sharma", customerCompany: "TechNova Solutions Pvt Ltd", item: "Monthly SaaS subscription — Enterprise plan", hsn: "998314", rate: 75000, gstRate: 18, sameState: true, frequency: "monthly", nextDate: "2026-12-01", dayOfMonth: 1, active: true, invoicesRaised: 3, createdBy: "Janus" },
  { id: "ri-2", customer: "Vikram Kapoor", customerCompany: "Greenfield Agritech", item: "Quarterly support retainer", hsn: "998313", rate: 125000, gstRate: 18, sameState: false, frequency: "quarterly", nextDate: "2027-01-01", dayOfMonth: 1, active: true, invoicesRaised: 2, createdBy: "Janus" },
  { id: "ri-3", customer: "Anjali Desai", customerCompany: "Meridian Consulting", item: "Annual AMC — hardware maintenance", hsn: "998719", rate: 240000, gstRate: 18, sameState: true, frequency: "yearly", nextDate: "2027-04-01", dayOfMonth: 1, active: false, invoicesRaised: 1, createdBy: "Janus" },
];

const EXAMPLE_IDS = new Set(EXAMPLES.map(({ id }) => id));
export const isExample = ({ id }: Pick<RecurringInvoice, "id">) => EXAMPLE_IDS.has(id);

/** The company's schedules, then the examples, each as it was last saved. */
export function withExamples(saved: RecurringInvoice[]): RecurringInvoice[] {
  return [...saved.filter((schedule) => !isExample(schedule)), ...EXAMPLES.map((example) => saved.find(({ id }) => id === example.id) ?? example)];
}

/** The date after `nextDate`, in whole calendar months; the last day of a month too short for the schedule's day. */
export function followingDate({ nextDate, frequency, dayOfMonth }: Pick<RecurringInvoice, "nextDate" | "frequency" | "dayOfMonth">): string {
  const [year, month] = nextDate.split("-").map(Number);
  const target = month - 1 + PERIOD_MONTHS[frequency];
  const lastDay = new Date(Date.UTC(year, target + 1, 0)).getUTCDate();
  return new Date(Date.UTC(year, target, Math.min(dayOfMonth, lastDay))).toISOString().slice(0, 10);
}
