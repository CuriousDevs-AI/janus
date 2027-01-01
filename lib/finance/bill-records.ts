"use client";

import { api, message } from "@/lib/api/client";
import { saveOnce } from "@/lib/api/save-once";
import { toPaise } from "@/lib/finance/finance-records";
import { trailEntry, withTrail } from "@/lib/stores/audit-trail";
import { type Bill, type BillDebitNote, type Payment, useFinanceStore } from "@/lib/stores/finance-store";
import { periodLockProblem } from "@/lib/stores/period-lock-store";
import { todayIso } from "@/lib/today";
import { formatMoney } from "@/lib/format";

/**
 * Vendor bills are recorded on the server, in paise. The server checks each bill against the goods
 * received on its purchase order, holds a payment until the bill matches, and refuses more than is owed.
 * A debit note comes off what is owed once someone other than the person who raised it approves it.
 * The screen shows what the server returned.
 */

interface ServerPayment { id: string; amount_paise: number; method: Payment["method"]; reference: string; paid_on: string; recorded_by: string }
interface ServerDebitNote { id: string; number: string; amount_paise: number; before_gst_paise: number; reason: string; status: BillDebitNote["status"]; noted_on: string; created_by: string; decided_by: string | null; rejected_reason: string | null }
interface ServerBill {
  id: string;
  number: string;
  vendor: string;
  vendor_bill_no: string;
  bill_date: string;
  due_date: string;
  amount_paise: number;
  gst_paise?: number;
  itc_blocked?: boolean;
  tds_paise?: number;
  tds_section?: string | null;
  po_key: string | null;
  match: string;
  paid_paise: number;
  due_paise: number;
  created_by: string;
  payments: ServerPayment[];
  opening?: boolean;
  debit_notes?: ServerDebitNote[];
}

const TODAY = todayIso();

const toBill = (row: ServerBill): Bill => ({
  id: row.id,
  number: row.number,
  vendor: row.vendor,
  vendorBillNo: row.vendor_bill_no,
  date: row.bill_date,
  dueDate: row.due_date,
  amount: row.amount_paise / 100,
  gst: (row.gst_paise ?? 0) / 100,
  itcBlocked: row.itc_blocked ?? false,
  tds: (row.tds_paise ?? 0) / 100,
  tdsSection: row.tds_section ?? undefined,
  payments: row.payments.map((payment) => ({
    id: payment.id,
    amount: payment.amount_paise / 100,
    method: payment.method,
    reference: payment.reference,
    date: payment.paid_on,
  })),
  createdBy: row.created_by,
  poId: row.po_key ?? undefined,
  opening: row.opening ?? false,
  match: row.match,
  debitNotes: (row.debit_notes ?? []).map((note) => ({
    id: note.id,
    number: note.number,
    amount: note.amount_paise / 100,
    beforeGst: note.before_gst_paise / 100,
    reason: note.reason,
    status: note.status,
    date: note.noted_on,
    raisedBy: note.created_by,
    decidedBy: note.decided_by ?? undefined,
    rejectedReason: note.rejected_reason ?? undefined,
  })),
});

function keep(row: ServerBill) {
  const bill = toBill(row);
  useFinanceStore.setState((state) => ({
    bills: state.bills.some((item) => item.id === bill.id)
      ? state.bills.map((item) => (item.id === bill.id ? bill : item))
      : [bill, ...state.bills],
  }));
}

/** Loads the company's bills from the server. Each bill's match and what is still owed come from the server. */
export async function syncBills(): Promise<void> {
  const rows = await api<ServerBill[]>("/finance/bills");
  useFinanceStore.setState({ bills: rows.map(toBill) });
}

export async function addBill(
  input: { vendor: string; vendorBillNo: string; date: string; dueDate: string; amount: number; gst?: number; tds?: number; tdsSection?: string; poId?: string; itcBlocked?: boolean },
  by: string,
): Promise<string | null> {
  const locked = periodLockProblem(input.date);
  if (locked) return locked;
  try {
    await saveOnce<ServerBill>("/finance/bills", {
      vendor: input.vendor,
      vendor_bill_no: input.vendorBillNo,
      bill_date: input.date,
      due_date: input.dueDate,
      amount_paise: toPaise(input.amount),
      gst_paise: input.gst ? toPaise(input.gst) : 0,
      itc_blocked: Boolean(input.gst && input.itcBlocked),
      tds_paise: input.tds ? toPaise(input.tds) : 0,
      tds_section: input.tds ? input.tdsSection ?? null : null,
      po_key: input.poId ?? null,
    }, (row) => {
      keep(row);
      useFinanceStore.setState((state) => ({
        trail: withTrail(state.trail, trailEntry("finance", TODAY, by, `Recorded bill ${row.number} from ${row.vendor} · ${formatMoney(input.amount)}`)),
      }));
    });
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Marks whether a bill's GST is blocked credit (Section 17(5)), which changes GST to pay. */
export async function setBlockedCredit(billId: string, blocked: boolean): Promise<string | null> {
  try {
    keep(await api<ServerBill>(`/finance/bills/${encodeURIComponent(billId)}/blocked-credit`, { method: "PUT", body: JSON.stringify({ blocked }) }));
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

export async function recordBillPayment(billId: string, payment: Omit<Payment, "id">, by: string): Promise<string | null> {
  const locked = periodLockProblem(payment.date);
  if (locked) return locked;
  try {
    await saveOnce<ServerBill>(`/finance/bills/${encodeURIComponent(billId)}/payments`, {
      amount_paise: toPaise(payment.amount),
      method: payment.method,
      reference: payment.reference,
      paid_on: payment.date,
    }, (row) => {
      keep(row);
      useFinanceStore.setState((state) => ({
        trail: withTrail(state.trail, trailEntry("finance", payment.date, by, `Paid ${formatMoney(payment.amount)} on ${row.number} to ${row.vendor} (${payment.method})`)),
      }));
    });
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Raises a debit note against a bill, with GST. It changes nothing until someone else approves it. */
export async function raiseDebitNote(input: { billId: string; amount: number; reason: string }, by: string): Promise<string | null> {
  const locked = periodLockProblem(todayIso());
  if (locked) return locked;
  try {
    await saveOnce<ServerBill>(`/finance/bills/${encodeURIComponent(input.billId)}/debit-notes`, { amount_paise: toPaise(input.amount), reason: input.reason.trim() }, (row) => {
      keep(row);
      useFinanceStore.setState((state) => ({
        trail: withTrail(state.trail, trailEntry("finance", todayIso(), by, `Raised debit note ${row.debit_notes?.at(-1)?.number ?? ""}: ${formatMoney(input.amount)} against ${row.number}`)),
      }));
    });
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Approves a debit note, which takes it off what the bill owes, or rejects it with a reason. */
export async function decideDebitNote(note: { id: string; number: string }, decision: { approve: true } | { approve: false; reason: string }, by: string): Promise<string | null> {
  const verb = decision.approve ? "approve" : "reject";
  try {
    keep(await api<ServerBill>(`/finance/debit-notes/${encodeURIComponent(note.id)}/${verb}`, { method: "POST", ...(decision.approve ? {} : { body: JSON.stringify({ reason: decision.reason.trim() }) }) }));
    useFinanceStore.setState((state) => ({
      trail: withTrail(state.trail, trailEntry("finance", todayIso(), by, `${decision.approve ? "Approved" : "Rejected"} debit note ${note.number}`)),
    }));
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}
