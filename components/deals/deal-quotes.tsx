"use client";

import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { FileText, Printer, Receipt, RotateCcw, Send, Check, X, ChevronDown, ChevronRight } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmQuote, QuoteSetup } from "@/lib/api/types";
import { istDay } from "@/lib/today";
import { formatDate } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

/** Exact rupees with paise, as on a tax document. */
export const rupees = (value: string | number | undefined) =>
  new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 }).format(Number(value ?? 0));

export const QUOTE_STATUS: Record<CrmQuote["status"], { label: string; tone: "neutral" | "info" | "success" | "danger" | "warning" }> = {
  draft: { label: "Draft", tone: "neutral" },
  sent: { label: "Sent", tone: "info" },
  accepted: { label: "Accepted", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
  expired: { label: "Expired", tone: "warning" },
};

/** What can happen next to a quote; the server enforces the same rules. */
const NEXT: Record<CrmQuote["status"], CrmQuote["status"][]> = {
  draft: ["sent", "accepted", "rejected"],
  sent: ["accepted", "rejected", "expired"],
  accepted: [],
  rejected: [],
  expired: [],
};

export function GstLines({ quote }: { quote: CrmQuote }) {
  return (
    <dl className="grid grid-cols-[1fr_auto] gap-x-6 gap-y-1 text-sm tabular-nums">
      <dt className="text-muted-foreground">Taxable value</dt>
      <dd className="text-right">{rupees(quote.taxable ?? quote.total)}</dd>
      {quote.sameState === false ? (
        <>
          <dt className="text-muted-foreground">IGST</dt>
          <dd className="text-right">{rupees(quote.igst)}</dd>
        </>
      ) : quote.sameState === true ? (
        <>
          <dt className="text-muted-foreground">CGST</dt>
          <dd className="text-right">{rupees(quote.cgst)}</dd>
          <dt className="text-muted-foreground">SGST</dt>
          <dd className="text-right">{rupees(quote.sgst)}</dd>
        </>
      ) : (
        <>
          <dt className="text-muted-foreground">GST</dt>
          <dd className="text-right text-muted-foreground">Not worked out (older quote)</dd>
        </>
      )}
      <dt className="font-semibold">Total</dt>
      <dd className="text-right font-semibold">{rupees(quote.total)}</dd>
    </dl>
  );
}

/**
 * A deal's quotes: make one from the deal's items with GST, move it through sent / accepted /
 * rejected, revise it, print it, and (for finance) raise the invoice from the accepted one.
 */
export function DealQuotes({
  dealId,
  dealClosed,
  canWrite,
  canInvoice,
  onDealChanged,
}: {
  dealId: string;
  dealClosed: boolean;
  canWrite: boolean;
  canInvoice: boolean;
  onDealChanged: () => void;
}) {
  const quotes = useApi<CrmQuote[]>(`/quotes?deal_id=${dealId}`);
  const setup = useApi<QuoteSetup>(canWrite ? `/deals/${dealId}/quote-setup` : null);
  const [creating, setCreating] = useState(false);
  const [accepting, setAccepting] = useState<CrmQuote | null>(null);
  const [invoicing, setInvoicing] = useState<CrmQuote | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  async function move(quote: CrmQuote, status: CrmQuote["status"]) {
    setBusy(quote.id);
    try {
      await api(`/quotes/${quote.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
      toast.success(`${quote.number} marked ${QUOTE_STATUS[status].label.toLowerCase()}`);
      quotes.reload();
      if (status === "accepted") onDealChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
      setAccepting(null);
    }
  }

  async function revise(quote: CrmQuote) {
    setBusy(quote.id);
    try {
      const next = await api<CrmQuote>(`/quotes/${quote.id}/revise`, { method: "POST", body: JSON.stringify({}) });
      toast.success(`${quote.number} is now version ${next.version}, with the deal's current pricing`);
      quotes.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  const items = setup.data?.items ?? 0;
  return (
    <section className="rounded-lg border border-border bg-surface p-4">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold">Quotes</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">Priced offers with GST, made from the deal&apos;s pricing.</p>
        </div>
        {canWrite && !dealClosed && (
          <Button size="sm" className="gap-1.5" disabled={!setup.data || items === 0} onClick={() => setCreating(true)}>
            <FileText className="size-3.5" /> New quote
          </Button>
        )}
      </div>
      {canWrite && !dealClosed && setup.data && items === 0 && (
        <p className="mb-3 text-xs text-muted-foreground">Add what you are selling on the Pricing tab to quote it.</p>
      )}
      {quotes.error && <p role="alert" className="text-sm text-danger">{quotes.error}</p>}
      {!quotes.data && !quotes.error && <p className="text-sm text-muted-foreground">Loading…</p>}
      {quotes.data?.length === 0 && <p className="py-4 text-center text-sm text-muted-foreground">No quotes yet.</p>}
      <ul className="space-y-3">
        {quotes.data?.map((q) => {
          const meta = QUOTE_STATUS[q.status];
          const expanded = open === q.id;
          const overdue = q.status === "sent" && q.validUntil && q.validUntil < istDay();
          return (
            <li key={q.id} className="border border-border">
              <div className="flex flex-wrap items-start justify-between gap-3 p-3">
                <button
                  type="button"
                  onClick={() => setOpen(expanded ? null : q.id)}
                  className="flex min-w-0 items-start gap-2 text-left"
                  aria-expanded={expanded}
                >
                  {expanded ? <ChevronDown className="mt-0.5 size-4 shrink-0" /> : <ChevronRight className="mt-0.5 size-4 shrink-0" />}
                  <span>
                    <span className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                      {q.number}
                      {q.version > 1 && <span className="text-xs font-normal text-muted-foreground">v{q.version}</span>}
                      <Badge variant={meta.tone}>{meta.label}</Badge>
                      {overdue && <Badge variant="warning">Past validity</Badge>}
                    </span>
                    <span className="mt-0.5 block text-xs text-muted-foreground">
                      {formatDate(q.createdAt)}
                      {q.createdByName && ` · ${q.createdByName}`}
                      {q.validUntil && ` · valid till ${formatDate(q.validUntil)}`}
                    </span>
                  </span>
                </button>
                <div className="text-right">
                  <p className="text-sm font-semibold tabular-nums">{rupees(q.total)}</p>
                  <p className="text-xs text-muted-foreground">incl. GST {rupees(Number(q.total) - Number(q.taxable ?? q.total))}</p>
                </div>
              </div>

              {expanded && (
                <div className="space-y-3 border-t border-border p-3">
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="text-muted-foreground">
                        <tr>
                          <th className="py-1 pr-2 font-medium">Description</th>
                          <th className="py-1 pr-2 font-medium">HSN/SAC</th>
                          <th className="py-1 pr-2 text-right font-medium">Qty</th>
                          <th className="py-1 pr-2 text-right font-medium">Rate</th>
                          <th className="py-1 pr-2 text-right font-medium">Disc</th>
                          <th className="py-1 pr-2 text-right font-medium">GST</th>
                          <th className="py-1 text-right font-medium">Value</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border">
                        {q.items.map((i) => (
                          <tr key={i.id}>
                            <td className="py-1 pr-2">{i.description}</td>
                            <td className="py-1 pr-2">{i.hsn ?? <span className="text-warning">Missing</span>}</td>
                            <td className="py-1 pr-2 text-right tabular-nums">{Number(i.quantity)}</td>
                            <td className="py-1 pr-2 text-right tabular-nums">{rupees(i.unitPrice)}</td>
                            <td className="py-1 pr-2 text-right tabular-nums">{Number(i.discountPct)}%</td>
                            <td className="py-1 pr-2 text-right tabular-nums">{Number(i.taxPct)}%</td>
                            <td className="py-1 text-right tabular-nums">{rupees(i.lineTotal)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div className="ml-auto max-w-xs"><GstLines quote={q} /></div>
                  {q.notes && <p className="whitespace-pre-wrap text-xs text-muted-foreground">{q.notes}</p>}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 border-t border-border px-3 py-2">
                <Button size="sm" variant="ghost" className="gap-1.5" asChild>
                  <Link href={`/print/quotes/${q.id}`} target="_blank"><Printer className="size-3.5" /> Print / PDF</Link>
                </Button>
                {canWrite && NEXT[q.status].includes("sent") && (
                  <Button size="sm" variant="ghost" className="gap-1.5" disabled={busy === q.id} onClick={() => void move(q, "sent")}>
                    <Send className="size-3.5" /> Mark sent
                  </Button>
                )}
                {canWrite && NEXT[q.status].includes("accepted") && !dealClosed && (
                  <Button size="sm" variant="ghost" className="gap-1.5 text-success" disabled={busy === q.id} onClick={() => setAccepting(q)}>
                    <Check className="size-3.5" /> Accepted
                  </Button>
                )}
                {canWrite && NEXT[q.status].includes("rejected") && (
                  <Button size="sm" variant="ghost" className="gap-1.5" disabled={busy === q.id} onClick={() => void move(q, "rejected")}>
                    <X className="size-3.5" /> Rejected
                  </Button>
                )}
                {canWrite && NEXT[q.status].includes("expired") && (
                  <Button size="sm" variant="ghost" disabled={busy === q.id} onClick={() => void move(q, "expired")}>Expired</Button>
                )}
                {canWrite && q.status !== "accepted" && !dealClosed && (
                  <Button size="sm" variant="ghost" className="gap-1.5" disabled={busy === q.id} onClick={() => void revise(q)}>
                    <RotateCcw className="size-3.5" /> Revise
                  </Button>
                )}
                {q.status === "accepted" && q.invoiceNumber && (
                  <span className="ml-auto flex items-center gap-1 text-xs text-success">
                    <Receipt className="size-3.5" /> Invoiced as {q.invoiceNumber}
                  </span>
                )}
                {q.status === "accepted" && !q.invoiceNumber && canInvoice && (
                  <Button size="sm" className="ml-auto gap-1.5" onClick={() => setInvoicing(q)}>
                    <Receipt className="size-3.5" /> Raise invoice
                  </Button>
                )}
              </div>
            </li>
          );
        })}
      </ul>

      {creating && setup.data && (
        <NewQuote
          dealId={dealId}
          setup={setup.data}
          onClose={() => setCreating(false)}
          onMade={() => { setCreating(false); quotes.reload(); }}
        />
      )}

      <Dialog open={!!accepting} onOpenChange={(o) => !o && setAccepting(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Customer accepted {accepting?.number}?</DialogTitle>
            <DialogDescription>
              The deal is marked won at {rupees(accepting?.taxable ?? accepting?.total)} (before GST). An accepted quote is final.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setAccepting(null)}>Cancel</Button>
            <Button disabled={!!busy} onClick={() => accepting && void move(accepting, "accepted")}>Mark accepted and won</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {invoicing && (
        <InvoiceFromQuote
          quote={invoicing}
          onClose={() => setInvoicing(null)}
          onDone={() => { setInvoicing(null); quotes.reload(); }}
        />
      )}
    </section>
  );
}

function NewQuote({
  dealId,
  setup,
  onClose,
  onMade,
}: {
  dealId: string;
  setup: QuoteSetup;
  onClose: () => void;
  onMade: () => void;
}) {
  const [sameState, setSameState] = useState<boolean | null>(setup.sameState);
  const [validUntil, setValidUntil] = useState(istDay(new Date(), 15));
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const known = setup.sameState !== null;

  async function make() {
    setBusy(true);
    try {
      const made = await api<CrmQuote>(`/deals/${dealId}/quote`, {
        method: "POST",
        body: JSON.stringify({ sameState, validUntil: validUntil || null, notes }),
      });
      toast.success(`${made.number} made: ${rupees(made.total)} with GST`);
      onMade();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New quote</DialogTitle>
          <DialogDescription>From the deal&apos;s {setup.items} pricing line{setup.items === 1 ? "" : "s"}, with GST at each line&apos;s rate.</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">GST</legend>
            {known && (
              <p className="text-xs text-muted-foreground">
                {setup.sameState
                  ? `You and the customer are both in ${setup.sellerState}: CGST + SGST.`
                  : `You are in ${setup.sellerState}, the customer in ${setup.buyerState}: IGST.`}
              </p>
            )}
            {!known && (
              <p className="text-xs text-warning">
                {!setup.sellerGstin && !setup.sellerState
                  ? "Your company's GSTIN or state is not recorded (Portfolio → Compliance)."
                  : "The customer's GSTIN or state is not recorded."}{" "}
                Choose which applies.
              </p>
            )}
            <div className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2">
                <input type="radio" name="gst-kind" checked={sameState === true} onChange={() => setSameState(true)} />
                Same state (CGST + SGST)
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="gst-kind" checked={sameState === false} onChange={() => setSameState(false)} />
                Other state (IGST)
              </label>
            </div>
          </fieldset>
          <div className="space-y-1.5">
            <Label htmlFor="quote-valid">Valid until</Label>
            <Input id="quote-valid" type="date" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="quote-notes">Terms and notes</Label>
            <Textarea id="quote-notes" rows={3} maxLength={5000} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Delivery in 7 days. 50% advance." />
          </div>
          {setup.missingHsn > 0 && (
            <p className="text-xs text-warning">
              {setup.missingHsn} line{setup.missingHsn === 1 ? " has" : "s have"} no HSN/SAC code. Add {setup.missingHsn === 1 ? "it" : "them"} before invoicing.
            </p>
          )}
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || sameState === null} onClick={() => void make()}>{busy ? "Making…" : "Make quote"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function InvoiceFromQuote({ quote, onClose, onDone }: { quote: CrmQuote; onClose: () => void; onDone: () => void }) {
  const [invoiceDate, setInvoiceDate] = useState(istDay());
  const [dueDate, setDueDate] = useState(istDay(new Date(), 15));
  const [busy, setBusy] = useState(false);

  async function raise() {
    setBusy(true);
    try {
      const invoice = await api<{ number: string }>(`/finance/invoices/from-quote/${quote.id}`, {
        method: "POST",
        body: JSON.stringify({ invoice_date: invoiceDate, due_date: dueDate }),
      });
      toast.success(`Invoice ${invoice.number} raised`);
      onDone();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Invoice for {quote.number}</DialogTitle>
          <DialogDescription>
            A tax invoice with this quote&apos;s customer, lines, HSN codes and GST: {rupees(quote.total)}.
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="inv-date">Invoice date</Label>
            <Input id="inv-date" type="date" value={invoiceDate} onChange={(e) => setInvoiceDate(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="inv-due">Due date</Label>
            <Input id="inv-due" type="date" min={invoiceDate} value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
          </div>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !invoiceDate || dueDate < invoiceDate} onClick={() => void raise()}>
            {busy ? "Raising…" : "Raise invoice"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
