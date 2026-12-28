/** The fixed asset register, debit notes, journal entries and payment follow-ups, kept in the finance store. */

export interface FixedAsset { id: string; name: string; category: string; purchaseDate: string; cost: number; usefulLifeYears: number; depMethod: "SLM" | "WDV"; salvageValue: number; notes: string; addedBy: string }
export interface DebitNote { id: string; number: string; billId: string; amount: number; reason: string; date: string; status: "pending" | "approved" | "rejected"; raisedBy: string; approvedBy: string | null }
export interface JournalLine { account: string; debit: number; credit: number }
/** `reversalOf` is the id of the entry this one cancels. */
export interface JournalEntry { id: string; number: string; date: string; narration: string; lines: JournalLine[]; createdBy: string; reversed: boolean; reversalOf?: string }
/** `customer` and `customerId` are the invoice's, so that erasing them reaches the note too (backend state/privacy.py). */
export interface PaymentReminder { id: string; invoiceId: string; customer: string; customerId?: string; sentAt: string; method: "email" | "phone" | "whatsapp"; note: string; by: string }

/** The examples every company sees until it has its own beside them. They are never saved, changed or counted with its own. */
export const EXAMPLE_ASSETS: FixedAsset[] = [
  { id: "fa-1", name: "Office furniture (desks & chairs)", category: "Furniture & fittings", purchaseDate: "2025-04-01", cost: 420000, usefulLifeYears: 10, depMethod: "SLM", salvageValue: 42000, notes: "Head office, 2nd floor", addedBy: "Janus" },
  { id: "fa-2", name: "Dell PowerEdge server", category: "Plant & machinery", purchaseDate: "2025-07-15", cost: 350000, usefulLifeYears: 6, depMethod: "WDV", salvageValue: 35000, notes: "On-prem server rack", addedBy: "Janus" },
  { id: "fa-3", name: "Air conditioning system", category: "Plant & machinery", purchaseDate: "2026-01-10", cost: 180000, usefulLifeYears: 10, depMethod: "SLM", salvageValue: 18000, notes: "", addedBy: "Janus" },
  { id: "fa-4", name: "Company vehicle (Innova)", category: "Vehicles", purchaseDate: "2025-10-01", cost: 1850000, usefulLifeYears: 8, depMethod: "WDV", salvageValue: 185000, notes: "Company transport", addedBy: "Janus" },
  { id: "fa-5", name: "Leasehold improvements", category: "Building", purchaseDate: "2025-04-01", cost: 650000, usefulLifeYears: 5, depMethod: "SLM", salvageValue: 0, notes: "Office fit-out", addedBy: "Janus" },
];
export const EXAMPLE_DEBIT_NOTES: DebitNote[] = [
  { id: "dn-1", number: "DN-001", billId: "", amount: 15000, reason: "Short delivery — 3 cartons missing from consignment", date: "2026-11-05", status: "approved", raisedBy: "Janus", approvedBy: "Finance Manager" },
  { id: "dn-2", number: "DN-002", billId: "", amount: 8500, reason: "Damaged goods — defective material returned", date: "2026-11-12", status: "pending", raisedBy: "Janus", approvedBy: null },
];
export const EXAMPLE_JOURNAL: JournalEntry[] = [
  { id: "je-1", number: "JV-001", date: "2026-04-01", narration: "Opening balance — sundry debtors from previous year", lines: [{ account: "Trade receivables", debit: 125000, credit: 0 }, { account: "Reserves & surplus", debit: 0, credit: 125000 }], createdBy: "Janus", reversed: false },
  { id: "je-2", number: "JV-002", date: "2026-11-10", narration: "Provision for doubtful debts — 2% of receivables", lines: [{ account: "Bad debt expense", debit: 4500, credit: 0 }, { account: "Provision for doubtful debts", debit: 0, credit: 4500 }], createdBy: "Janus", reversed: false },
  { id: "je-3", number: "JV-003", date: "2026-11-15", narration: "Prepaid insurance — annual premium apportioned", lines: [{ account: "Insurance expense", debit: 12000, credit: 0 }, { account: "Prepaid insurance", debit: 0, credit: 12000 }], createdBy: "Janus", reversed: false },
];
export const EXAMPLE_REMINDERS: PaymentReminder[] = [
  { id: "pr-1", invoiceId: "", customer: "", sentAt: "2026-11-10", method: "email", note: "First reminder — payment overdue by 15 days", by: "Janus" },
  { id: "pr-2", invoiceId: "", customer: "", sentAt: "2026-11-15", method: "phone", note: "Called accounts team, promised payment by Friday", by: "Janus" },
];

const EXAMPLE_IDS = new Set([...EXAMPLE_ASSETS, ...EXAMPLE_DEBIT_NOTES, ...EXAMPLE_JOURNAL, ...EXAMPLE_REMINDERS].map(({ id }) => id));
export const isExampleRecord = ({ id }: { id: string }) => EXAMPLE_IDS.has(id);

/** What a list shows (the company's own, then the examples), and what its totals count: the examples only while there is nothing else. */
export function besideExamples<T>(own: T[], examples: T[]): { shown: T[]; counted: T[] } {
  return { shown: [...own, ...examples], counted: own.length ? own : examples };
}

/** Why a journal entry cannot be posted: it needs two accounts or more, one side per line, and equal totals. To the paisa. */
export function journalProblem(lines: JournalLine[]): string | null {
  const paise = (rupees: number) => Math.round(rupees * 100);
  if (lines.some((line) => !line.account && (line.debit || line.credit))) return "Choose an account for every amount.";
  if (lines.some((line) => line.debit < 0 || line.credit < 0 || (line.debit && line.credit))) return "Each line takes one amount: a debit or a credit.";
  const used = lines.filter((line) => line.debit || line.credit);
  if (used.length < 2) return "Enter at least one debit and one credit.";
  const [debit, credit] = [used.reduce((sum, line) => sum + paise(line.debit), 0), used.reduce((sum, line) => sum + paise(line.credit), 0)];
  return debit === credit ? null : "Total debits must equal total credits.";
}
