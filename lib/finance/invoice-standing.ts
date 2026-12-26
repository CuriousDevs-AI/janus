/** The figures an invoice's standing is read from, in paise as the server sends them. */
export interface InvoiceStanding {
  total_paise: number;
  paid_paise: number;
  /** Every approved note, write-offs included. */
  credited_paise: number;
  due_paise: number;
  credit_notes: { kind: string; status: string; amount_paise: number }[];
}

/** Whether a note is an approved write-off: bad debt the business gave up on, not money received. */
export const isWrittenOff = (note: { kind?: string; status: string }) => note.kind === "write-off" && note.status === "approved";

/**
 * How an invoice stands, in words: "paid" when payments cover it, else what was paid, credited,
 * written off and is still due. An invoice with nothing due was not always paid: a written-off
 * one is money the business never got.
 */
export function invoiceStanding(invoice: InvoiceStanding, money: (paise: number) => string): string {
  if (invoice.paid_paise >= invoice.total_paise) return "paid";
  const writtenOff = invoice.credit_notes
    .filter(isWrittenOff)
    .reduce((sum, note) => sum + note.amount_paise, 0);
  const parts: [number, string][] = [
    [invoice.paid_paise, "paid"],
    [invoice.credited_paise - writtenOff, "credited"],
    [writtenOff, "written off"],
    [invoice.due_paise, "due"],
  ];
  return parts.filter(([paise]) => paise > 0).map(([paise, word]) => `${money(paise)} ${word}`).join(", ");
}
