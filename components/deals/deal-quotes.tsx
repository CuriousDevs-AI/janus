"use client";

import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { Eye, FileText, Receipt } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Quote, QuotePage, QuoteSetup } from "@/lib/api/quotes-types";
import { DELIVERY_LABEL, QUOTE_STATUS, formatDay, istToday, rupees } from "@/lib/api/quotes-types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

/**
 * A deal's quotes: make one from the deal's pricing (then edit, send and track it on its own
 * page), and see where each stands: sent, opened, accepted, invoiced.
 */
export function DealQuotes({
  dealId,
  dealClosed,
  canWrite,
}: {
  dealId: string;
  dealClosed: boolean;
  canWrite: boolean;
  canInvoice?: boolean;
  onDealChanged?: () => void;
}) {
  const quotes = useApi<QuotePage>(`/quotes?deal_id=${dealId}&limit=100`);
  const setup = useApi<QuoteSetup>(canWrite ? `/deals/${dealId}/quote-setup` : null);
  const [creating, setCreating] = useState(false);
  const items = setup.data?.items ?? 0;
  const today = istToday();

  return (
    <section className="border border-border bg-surface p-4">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold">Quotes</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">Priced offers with GST, made from the deal&apos;s pricing and sent from Janus.</p>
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
      {quotes.error && (
        <p role="alert" className="text-sm text-danger">{quotes.error} <button type="button" className="underline" onClick={quotes.reload}>Retry</button></p>
      )}
      {!quotes.data && !quotes.error && <p className="text-sm text-muted-foreground" role="status">Loading quotes…</p>}
      {quotes.data?.items.length === 0 && <p className="py-4 text-center text-sm text-muted-foreground">No quotes yet.</p>}
      <ul className="space-y-2">
        {quotes.data?.items.map((q: Quote) => {
          const meta = QUOTE_STATUS[q.status];
          const past = (q.status === "sent" || q.status === "draft") && q.validUntil && q.validUntil < today;
          return (
            <li key={q.id}>
              <Link href={`/quotes/${q.id}`} className="flex flex-wrap items-start justify-between gap-3 border border-border p-3 hover:bg-surface-2">
                <span className="min-w-0">
                  <span className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                    {q.number}
                    {q.version > 1 && <span className="text-xs font-normal text-muted-foreground">Rev {q.version}</span>}
                    <Badge variant={meta.tone}>{meta.label}</Badge>
                    {q.approval.state === "pending" && <Badge variant="warning">Needs approval</Badge>}
                    {past && <Badge variant="warning">Past validity</Badge>}
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    {formatDay(q.createdAt)}{q.ownerName && ` · ${q.ownerName}`}{q.validUntil && ` · valid until ${formatDay(q.validUntil)}`}
                    {q.status === "sent" && q.delivery && ` · ${DELIVERY_LABEL[q.delivery] ?? q.delivery}`}
                  </span>
                  {q.status === "sent" && q.viewCount > 0 && <span className="mt-0.5 flex items-center gap-1 text-xs text-info"><Eye className="size-3" /> Opened {q.viewCount}×</span>}
                  {q.status === "accepted" && <span className="mt-0.5 block text-xs text-success">Accepted {q.acceptedVia === "link" ? `by ${q.acceptedByName} via link` : "(recorded by hand)"}</span>}
                  {q.invoiceNumber && <span className="mt-0.5 flex items-center gap-1 text-xs text-success"><Receipt className="size-3" /> Invoiced as {q.invoiceNumber}</span>}
                </span>
                <span className="text-right">
                  <span className="block text-sm font-semibold tabular-nums">{rupees(q.total)}</span>
                  <span className="block text-xs text-muted-foreground">taxable {rupees(q.taxable)}</span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
      {creating && setup.data && <NewQuote dealId={dealId} setup={setup.data} onClose={() => setCreating(false)} />}
    </section>
  );
}

function NewQuote({ dealId, setup, onClose }: { dealId: string; setup: QuoteSetup; onClose: () => void }) {
  const router = useRouter();
  const [sameState, setSameState] = useState<boolean | null>(setup.sameState);
  const [busy, setBusy] = useState(false);
  const known = setup.sameState !== null;

  async function make() {
    setBusy(true);
    try {
      const made = await api<Quote>(`/deals/${dealId}/quote`, { method: "POST", body: JSON.stringify({ sameState }) });
      toast.success(`${made.number} made: ${rupees(made.total)} with GST`);
      router.push(`/quotes/${made.id}`);
    } catch (e) {
      toast.error(message(e));
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New quote</DialogTitle>
          <DialogDescription>
            Starts from the deal&apos;s {setup.items} pricing line{setup.items === 1 ? "" : "s"}. You can change lines, discount, freight, terms and addresses on the quote before sending.
          </DialogDescription>
        </DialogHeader>
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">GST</legend>
          {known ? (
            <p className="text-xs text-muted-foreground">
              {setup.sameState ? `You and the customer are both in ${setup.sellerState}: CGST + SGST.` : `You are in ${setup.sellerState}, the customer in ${setup.buyerState}: IGST.`}
            </p>
          ) : (
            <>
              <p className="text-xs text-warning">
                {!setup.sellerGstin && !setup.sellerState ? "Your company's GSTIN or state is not recorded (Portfolio → Compliance)." : "The customer's GSTIN or state is not recorded."} Choose which applies.
              </p>
              <div className="flex flex-wrap gap-4 text-sm">
                <label className="flex items-center gap-2"><input type="radio" name="gst-kind" checked={sameState === true} onChange={() => setSameState(true)} /> Same state (CGST + SGST)</label>
                <label className="flex items-center gap-2"><input type="radio" name="gst-kind" checked={sameState === false} onChange={() => setSameState(false)} /> Other state (IGST)</label>
              </div>
            </>
          )}
        </fieldset>
        {setup.missingHsn > 0 && (
          <p className="text-xs text-warning">
            {setup.missingHsn} line{setup.missingHsn === 1 ? " has" : "s have"} no HSN/SAC code. Add {setup.missingHsn === 1 ? "it" : "them"} on the quote before sending.
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || sameState === null} onClick={() => void make()}>{busy ? "Making…" : "Make quote"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
