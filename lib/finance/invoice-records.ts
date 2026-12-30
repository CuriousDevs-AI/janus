"use client";

import { api, message } from "@/lib/api/client";
import { toPaise } from "@/lib/finance/finance-records";
import { trailEntry, withTrail } from "@/lib/stores/audit-trail";
import { type CreditNote, type Invoice, type Payment, useFinanceStore } from "@/lib/stores/finance-store";
import { periodLockProblem } from "@/lib/stores/period-lock-store";
import { todayIso } from "@/lib/today";
import { formatMoney } from "@/lib/format";

/**
 * Invoices, payments and credit notes are recorded on the server, in paise. The server works out the
 * totals and the amount still due, checks each change, and writes the audit row. The screen shows what
 * the server returned.
 */

interface ServerLine { item: string; hsn: string; qty: number; rate_paise: number; gst_rate: number; discount_paise?: number; taxable_paise?: number | null; cgst_paise?: number | null; sgst_paise?: number | null; igst_paise?: number | null }
interface ServerPayment { id: string; amount_paise: number; method: Payment["method"]; reference: string; paid_on: string; recorded_by: string }
interface ServerNote {
  id: string;
  number: string;
  kind: CreditNote["kind"];
  amount_paise: number;
  reason: string;
  status: CreditNote["status"];
  noted_on: string;
  ticket_ref: string | null;
  created_by: string;
  approved_by: string | null;
  rejected_by: string | null;
  rejected_reason: string | null;
}
interface ServerInvoice {
  id: string;
  number: string;
  customer: string;
  customer_company: string;
  deal_ref: string | null;
  buyer_gstin?: string | null;
  contact_id?: number | null;
  invoice_date: string;
  due_date: string;
  same_state: boolean;
  taxable_paise?: number;
  cgst_paise?: number;
  sgst_paise?: number;
  igst_paise?: number;
  total_paise: number;
  due_paise: number;
  opening?: boolean;
  created_by: string;
  lines: ServerLine[];
  payments: ServerPayment[];
  credit_notes: ServerNote[];
}

const TODAY = todayIso();
const rupees = (paise: number) => paise / 100;
const shown = (value: number) => formatMoney(value);

const toInvoice = (row: ServerInvoice): Invoice => ({
  id: row.id,
  number: row.number,
  customer: row.customer,
  customerCompany: row.customer_company,
  buyerGstin: row.buyer_gstin ?? undefined,
  dealId: row.deal_ref ?? undefined,
  customerId: row.contact_id ? String(row.contact_id) : undefined,
  date: row.invoice_date,
  dueDate: row.due_date,
  sameState: row.same_state,
  // A line raised from a quote carries its discounts; it shows at the rate after them.
  lines: row.lines.map((line) => ({ item: line.item, hsn: line.hsn, qty: line.qty, rate: line.discount_paise ? rupees(Math.round((line.rate_paise * line.qty - line.discount_paise) / line.qty)) : rupees(line.rate_paise), gstRate: line.gst_rate, serverTax: line.taxable_paise == null ? undefined : { taxable: rupees(line.taxable_paise), cgst: rupees(line.cgst_paise ?? 0), sgst: rupees(line.sgst_paise ?? 0), igst: rupees(line.igst_paise ?? 0) } })),
  serverTax: row.taxable_paise === undefined ? undefined : { taxable: rupees(row.taxable_paise), cgst: rupees(row.cgst_paise ?? 0), sgst: rupees(row.sgst_paise ?? 0), igst: rupees(row.igst_paise ?? 0) },
  payments: row.payments.map((payment) => ({
    id: payment.id,
    amount: rupees(payment.amount_paise),
    method: payment.method,
    reference: payment.reference,
    date: payment.paid_on,
  })),
  createdBy: row.created_by,
  serverTotal: rupees(row.total_paise),
  opening: row.opening || undefined,
});

const toNote = (row: ServerNote, invoiceId: string): CreditNote => ({
  id: row.id,
  number: row.number,
  invoiceId,
  amount: rupees(row.amount_paise),
  reason: row.reason,
  status: row.status,
  createdBy: row.created_by,
  approvedBy: row.approved_by ?? undefined,
  rejectedBy: row.rejected_by ?? undefined,
  rejectedReason: row.rejected_reason ?? undefined,
  date: row.noted_on,
  ticketId: row.ticket_ref ?? undefined,
  kind: row.kind,
});

/** Puts the server's copy of one invoice, with its credit notes, onto the screen. */
function apply(row: ServerInvoice, entry?: ReturnType<typeof trailEntry>) {
  const invoice = toInvoice(row);
  const notes = row.credit_notes.map((note) => toNote(note, row.id));
  useFinanceStore.setState((state) => ({
    invoices: state.invoices.some((item) => item.id === invoice.id)
      ? state.invoices.map((item) => (item.id === invoice.id ? invoice : item))
      : [invoice, ...state.invoices],
    creditNotes: [...state.creditNotes.filter((note) => note.invoiceId !== invoice.id), ...notes],
    trail: entry ? withTrail(state.trail, entry) : state.trail,
  }));
}

/**
 * Loads the company's invoices and credit notes from the server. In real mode the server's list
 * replaces the screen's copy, so invoices that only exist on this screen are not shown.
 */
export async function syncInvoices(): Promise<void> {
  const rows = await api<ServerInvoice[]>("/finance/invoices");
  useFinanceStore.setState({
    invoices: rows.map(toInvoice),
    creditNotes: rows.flatMap((row) => row.credit_notes.map((note) => toNote(note, row.id))),
  });
}

/**
 * One press is one record. While a save is on its way a second press of the same save joins it, and a
 * save that failed keeps its Idempotency-Key, so pressing again replays it and the server books it once.
 * The key is dropped once the server has the record; the next save is a new one.
 */
const saves = new Map<string, { key: string; running: Promise<ServerInvoice> | null }>();

function saveOnce(path: string, body: string, done: (row: ServerInvoice) => void, key: string = crypto.randomUUID()): Promise<ServerInvoice> {
  const id = `${path}\n${body}`;
  const save = saves.get(id) ?? { key, running: null };
  saves.set(id, save);
  save.running ??= api<ServerInvoice>(path, { method: "POST", headers: { "Idempotency-Key": save.key }, body })
    .then((row) => {
      saves.delete(id);
      done(row);
      return row;
    })
    .finally(() => { save.running = null; });
  return save.running;
}

type NewInvoice = Omit<Invoice, "id" | "number" | "payments" | "createdBy">;

/**
 * Books an invoice on the server and returns its number. The server assigns the number and works out the tax.
 * `key` names what is billed (one quotation, one period of a schedule) when it may be billed only once: whoever
 * asks again, on any screen, gets the invoice already made.
 */
export async function createInvoice(input: NewInvoice, by: string, key?: string): Promise<{ id: string; number: string; error: null } | { id: null; number: null; error: string }> {
  const locked = periodLockProblem(input.date);
  if (locked) return { id: null, number: null, error: locked };
  try {
    const body = JSON.stringify({
      customer: input.customer,
      customer_company: input.customerCompany,
      deal_ref: input.dealId ?? null,
      invoice_date: input.date,
      due_date: input.dueDate,
      same_state: input.sameState,
      lines: input.lines.map((line) => ({ item: line.item, hsn: line.hsn, qty: line.qty, rate_paise: toPaise(line.rate), gst_rate: line.gstRate, discount_paise: toPaise(line.discount ?? 0), unit: line.unit || null })),
    });
    const row = await saveOnce("/finance/invoices", body, (saved) =>
      // One someone else had already made for this key is not this person's to log.
      apply(saved, key && saved.created_by !== by ? undefined : trailEntry("finance", input.date, by, `Created invoice ${saved.number} for ${input.customer} · ${shown(rupees(saved.total_paise))}`)),
    key);
    return { id: row.id, number: row.number, error: null };
  } catch (error: unknown) {
    return { id: null, number: null, error: message(error) };
  }
}

/** Records money received against an invoice. The server refuses more than is still due. */
export async function recordInvoicePayment(invoiceId: string, payment: Omit<Payment, "id">, by: string): Promise<string | null> {
  const locked = periodLockProblem(payment.date);
  if (locked) return locked;
  try {
    const body = JSON.stringify({ amount_paise: toPaise(payment.amount), method: payment.method, reference: payment.reference, paid_on: payment.date });
    await saveOnce(`/finance/invoices/${encodeURIComponent(invoiceId)}/payments`, body, (row) =>
      apply(row, trailEntry("finance", payment.date, by, `Payment ${shown(payment.amount)} recorded on ${row.number} (${payment.method})`)),
    );
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Raises a credit note or a write-off. It reduces what is due only after someone else approves it. */
export async function raiseCreditNote(
  input: { invoiceId: string; amount: number; reason: string; date: string; ticketId?: string; kind?: CreditNote["kind"] },
  by: string,
): Promise<string | null> {
  const kind = input.kind ?? "credit";
  try {
    const body = JSON.stringify({ amount_paise: toPaise(input.amount), kind, reason: input.reason, noted_on: input.date, ticket_ref: input.ticketId ?? null });
    const label = kind === "write-off" ? "write-off" : "credit note";
    await saveOnce(`/finance/invoices/${encodeURIComponent(input.invoiceId)}/credit-notes`, body, (row) => {
      const note = row.credit_notes[row.credit_notes.length - 1];
      apply(row, trailEntry("finance", input.date, by, `Requested ${label} ${note.number} of ${shown(input.amount)} against ${row.number}`));
    });
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Approves a pending credit note. The server refuses the person who raised it and any note not pending. */
export async function approveCreditNote(id: string, by: string): Promise<string | null> {
  try {
    const row = await api<ServerInvoice>(`/finance/credit-notes/${encodeURIComponent(id)}/approve`, { method: "POST" });
    const note = row.credit_notes.find((item) => item.id === id);
    apply(row, trailEntry("finance", TODAY, by, `Approved credit note ${note?.number ?? id} of ${shown(rupees(note?.amount_paise ?? 0))}`));
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Rejects a pending credit note with a reason. */
export async function rejectCreditNote(id: string, reason: string, by: string): Promise<string | null> {
  try {
    const row = await api<ServerInvoice>(`/finance/credit-notes/${encodeURIComponent(id)}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason: reason.trim() }),
    });
    const note = row.credit_notes.find((item) => item.id === id);
    apply(row, trailEntry("finance", TODAY, by, `Rejected credit note ${note?.number ?? id}: ${reason.trim()}`));
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}
