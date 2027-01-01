"use client";

import { useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { CheckCircle2, FileQuestion, Receipt } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Quote, QuotePage } from "@/lib/api/quotes-types";
import { rupees } from "@/lib/api/quotes-types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

interface DealBilling { financeOn: boolean; invoiceNumber: string | null; waiting: boolean }

/**
 * What a won deal still needs: an answer for a quote left open when the deal was won, and whether
 * Finance has it. Winning does not say which offer the customer took, so the seller is asked.
 */
export function WonNextSteps({ dealId, canWrite, showQuotes, onChanged }: { dealId: string; canWrite: boolean; showQuotes: boolean; onChanged: () => void }) {
  const quotes = useApi<QuotePage>(showQuotes ? `/quotes?deal_id=${dealId}&limit=100` : null);
  const billing = useApi<DealBilling>(`/deals/${dealId}/billing`);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const items = quotes.data?.items ?? [];
  const open = items.some((q) => q.status === "accepted") ? [] : items.filter((q) => q.status === "sent" || q.status === "draft");

  async function answer(quote: Quote, status: "accepted" | "rejected") {
    setBusy(true);
    try {
      await api<Quote>(`/quotes/${quote.id}`, { method: "PATCH", body: JSON.stringify({ status, note: note.trim() }) });
      toast.success(status === "accepted" ? `${quote.number} accepted` : `${quote.number} marked not accepted`);
      setNote("");
      quotes.reload();
      billing.reload();
      onChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {canWrite && open.length > 0 && (
        <section className="border border-warning/40 bg-warning-muted p-4" aria-label="Quote still open">
          <h2 className="flex items-center gap-2 text-sm font-semibold"><FileQuestion className="size-4 text-warning" /> Did the customer accept {open.length === 1 ? `quote ${open[0].number}` : "one of these quotes"}?</h2>
          <p className="mt-1 text-xs text-muted-foreground">Accepting makes the deal&apos;s value the quote&apos;s, before GST, and closes its other quotes.</p>
          <Input aria-label="How the customer answered" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} placeholder="How they answered, for example: said yes on WhatsApp" className="mt-3 h-8 max-w-md bg-surface text-sm" />
          <ul className="mt-3 space-y-2">
            {open.map((q) => (
              <li key={q.id} className="flex flex-wrap items-center gap-2 text-sm">
                <Link href={`/quotes/${q.id}?workspace=crm-sales`} className="font-medium hover:underline">{q.number}</Link>
                <span className="tabular-nums text-muted-foreground">{rupees(q.taxable)} before GST</span>
                <Button size="sm" disabled={busy || note.trim().length < 3} onClick={() => void answer(q, "accepted")}>Accepted</Button>
                <Button size="sm" variant="secondary" disabled={busy || note.trim().length < 3} onClick={() => void answer(q, "rejected")}>Not accepted</Button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {billing.data?.invoiceNumber ? (
        <p className="flex items-center gap-1.5 text-sm text-success"><CheckCircle2 className="size-4" /> Invoiced as {billing.data.invoiceNumber}</p>
      ) : billing.data?.waiting ? (
        <p className="flex items-center gap-1.5 text-sm text-muted-foreground"><Receipt className="size-4" /> Passed to Finance: this deal is in their list of won deals to invoice.</p>
      ) : billing.data && !billing.data.financeOn ? (
        <p className="flex items-center gap-1.5 text-sm text-muted-foreground"><Receipt className="size-4" /> Not invoiced. Finance &amp; Accounting is switched off, so nobody has been told.</p>
      ) : null}
    </>
  );
}
