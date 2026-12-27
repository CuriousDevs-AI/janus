import type { Bill, EInvoiceStatus, TdsDeposit } from "@/lib/stores/finance-store";

/**
 * Numbers the government or a bank gives: Janus is not connected to either, so it only keeps the ones a
 * person typed in from the portal or the receipt, and never makes one.
 */

export interface EInvoiceInput { irn: string; ackNo: string; ackDate: string; ewayBillNo: string }
export type TdsDepositInput = Pick<TdsDeposit, "month" | "section" | "amount" | "depositDate" | "bsrCode" | "challanNo">;

const real = (date: string) => /^\d{4}-\d{2}-\d{2}$/.test(date) && !Number.isNaN(Date.parse(date)) && new Date(date).toISOString().startsWith(date);

/**
 * Whether a person typed this one in. Before December 2026 Janus filled in random numbers here
 * itself; those have no `recordedBy` and are never shown.
 */
export const isRecorded = (status: EInvoiceStatus) => Boolean(status.recordedBy);

/** Without the spaces a copied number may have. */
export const cleanEInvoice = (input: EInvoiceInput): EInvoiceInput => {
  const bare = (value: string) => value.replace(/\s/g, "");
  return { irn: bare(input.irn).toLowerCase(), ackNo: bare(input.ackNo), ackDate: input.ackDate, ewayBillNo: bare(input.ewayBillNo) };
};

/** What is wrong with a (cleaned) e-invoice, or null. An e-way bill may stand alone; an IRN comes with its acknowledgement. */
export function eInvoiceProblem(input: EInvoiceInput, invoice: { id: string; date: string }, others: EInvoiceStatus[], today: string): string | null {
  const { irn, ackNo, ackDate, ewayBillNo } = input;
  if (!irn && !ewayBillNo) return "Enter the IRN or the e-way bill number.";
  if (irn || ackNo || ackDate) {
    if (!/^[0-9a-f]{64}$/.test(irn)) return `An IRN is 64 characters, 0 to 9 and a to f. This one has ${irn.length}${irn.length === 64 ? ", but some are not allowed" : ""}.`;
    if (!/^\d{15}$/.test(ackNo)) return "The acknowledgement number is 15 digits.";
    if (!real(ackDate)) return "Enter the acknowledgement date.";
    if (ackDate > today) return "The acknowledgement date cannot be in the future.";
    if (ackDate < invoice.date) return "The acknowledgement date cannot be before the invoice's date.";
  }
  if (ewayBillNo && !/^\d{12}$/.test(ewayBillNo)) return "An e-way bill number is 12 digits.";
  if (irn && others.some((other) => isRecorded(other) && other.invoiceId !== invoice.id && other.irn === irn)) return "This IRN is already recorded on another invoice.";
  return null;
}

/** What is wrong with a TDS deposit, or null. */
export function tdsDepositProblem(input: TdsDepositInput, others: TdsDeposit[], today: string): string | null {
  if (!(input.amount > 0)) return "Enter the amount of tax deposited.";
  if (!real(input.depositDate)) return "Enter the date of the deposit.";
  if (input.depositDate > today) return "The deposit date cannot be in the future.";
  if (input.depositDate < `${input.month}-01`) return "The deposit date cannot be before the month the tax was deducted in.";
  if (!/^\d{7}$/.test(input.bsrCode)) return "The BSR code is 7 digits.";
  if (!/^\d{5}$/.test(input.challanNo)) return "The challan number is 5 digits, with any zeros in front.";
  const twin = (other: TdsDeposit) => (["month", "section", "depositDate", "bsrCode", "challanNo"] as const).every((key) => other[key] === input[key]);
  return others.some(twin) ? "This challan is already recorded for this month and section." : null;
}

/** Tax deducted in a month is due on the 7th of the next one; March's on 30 April. */
export function tdsDueDate(month: string): string {
  const [year, number] = month.split("-").map(Number);
  if (number === 3) return `${year}-04-30`;
  return number === 12 ? `${year + 1}-01-07` : `${year}-${String(number + 1).padStart(2, "0")}-07`;
}

export type ChallanStatus = "deposited" | "part deposited" | "due" | "overdue";
export interface ChallanRow { month: string; section: string; deducted: number; deposited: number; dueDate: string; status: ChallanStatus; deposits: TdsDeposit[] }
/** What a bill with TDS but no section is listed under. */
export const NO_SECTION = "No section";

/** The tax deducted per month and section, newest month first, with the deposits recorded for it. */
export function challanRows(bills: Pick<Bill, "date" | "tds" | "tdsSection">[], deposits: TdsDeposit[], today: string): ChallanRow[] {
  const paise = new Map<string, number>();
  const keyOf = (row: { month: string; section: string }) => `${row.month}|${row.section}`;
  for (const bill of bills) {
    if (!((bill.tds ?? 0) > 0)) continue;
    const key = keyOf({ month: bill.date.slice(0, 7), section: bill.tdsSection || NO_SECTION });
    paise.set(key, (paise.get(key) ?? 0) + Math.round(bill.tds! * 100));
  }
  // A deposit stays listed when its bills are gone, so it can still be seen and removed.
  for (const deposit of deposits) if (!paise.has(keyOf(deposit))) paise.set(keyOf(deposit), 0);
  return [...paise].map(([key, deducted]) => {
    const [month, section] = key.split("|");
    const own = deposits.filter((deposit) => keyOf(deposit) === key).sort((a, b) => a.depositDate.localeCompare(b.depositDate));
    const deposited = own.reduce((sum, deposit) => sum + Math.round(deposit.amount * 100), 0);
    const dueDate = tdsDueDate(month);
    // Tax is deposited in whole rupees, so less than a rupee short is not short.
    const status: ChallanStatus = own.length && deducted - deposited < 100 ? "deposited" : dueDate < today ? "overdue" : own.length ? "part deposited" : "due";
    return { month, section, deducted: deducted / 100, deposited: deposited / 100, dueDate, status, deposits: own };
  }).sort((a, b) => b.month.localeCompare(a.month) || a.section.localeCompare(b.section));
}
