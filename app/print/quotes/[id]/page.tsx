"use client";

import { use } from "react";
import { Printer } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import type { CrmQuote } from "@/lib/api/types";
import { amountInWords } from "@/lib/amount-words";
import { formatDate } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { GstLines, QUOTE_STATUS, rupees } from "@/components/deals/deal-quotes";

interface Party {
  name: string | null;
  company: string | null;
  gstin: string | null;
  address: string | null;
  state: string | null;
  stateCode: string | null;
  email: string | null;
  phone: string | null;
}
interface QuoteDocument { quote: CrmQuote; seller: Party; buyer: Party }

function PartyBlock({ title, party }: { title: string; party: Party }) {
  return (
    <div className="space-y-0.5 text-sm">
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</p>
      <p className="font-semibold">{party.company || party.name || "Not recorded"}</p>
      {party.company && party.name && <p>{party.name}</p>}
      {party.address && <p>{party.address}</p>}
      <p>
        GSTIN: {party.gstin ?? <span className="text-muted-foreground">not recorded</span>}
      </p>
      {party.state && <p>State: {party.state}{party.stateCode ? ` (${party.stateCode})` : ""}</p>}
      {(party.phone || party.email) && <p>{[party.phone, party.email].filter(Boolean).join(" · ")}</p>}
    </div>
  );
}

/** A quotation as it goes to the customer: print it, or save it as PDF from the print dialog. */
export default function QuotePrint({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const doc = useApi<QuoteDocument>(`/quotes/${encodeURIComponent(id)}/document`);
  if (!doc.data) {
    return (
      <p className="p-8 text-sm" role={doc.error ? "alert" : "status"}>
        {doc.error ?? "Loading quote…"}
      </p>
    );
  }
  const { quote: q, seller, buyer } = doc.data;
  const status = QUOTE_STATUS[q.status];
  return (
    <div className="mx-auto max-w-[210mm] p-4 print:p-0">
      <div className="no-print mb-4 flex items-center justify-between gap-3">
        <p className="text-xs text-muted-foreground">
          Use Print, then &ldquo;Save as PDF&rdquo; to send it on WhatsApp or email.
        </p>
        <Button size="sm" className="gap-1.5" onClick={() => window.print()}>
          <Printer className="size-3.5" /> Print / Save PDF
        </Button>
      </div>
      <article className="space-y-6 border border-border bg-white p-8 text-black print:border-0">
        <header className="flex flex-wrap items-start justify-between gap-4 border-b border-black/20 pb-4">
          <div>
            <h1 className="text-2xl font-bold">Quotation</h1>
            <p className="text-sm">
              {q.number}{q.version > 1 ? ` (revision ${q.version})` : ""}
              {q.status !== "draft" && q.status !== "sent" ? ` · ${status.label}` : ""}
            </p>
          </div>
          <dl className="grid grid-cols-[auto_auto] gap-x-4 text-sm">
            <dt className="text-black/60">Date</dt>
            <dd>{formatDate(q.updatedAt ?? q.createdAt)}</dd>
            {q.validUntil && (
              <>
                <dt className="text-black/60">Valid until</dt>
                <dd>{formatDate(q.validUntil)}</dd>
              </>
            )}
            {buyer.state && (
              <>
                <dt className="text-black/60">Place of supply</dt>
                <dd>{buyer.state}</dd>
              </>
            )}
          </dl>
        </header>

        <div className="grid gap-6 sm:grid-cols-2">
          <PartyBlock title="From" party={seller} />
          <PartyBlock title="To" party={buyer} />
        </div>

        <table className="w-full border-collapse text-left text-sm">
          <thead>
            <tr className="border-y border-black/30">
              <th className="py-2 pr-2 font-semibold">#</th>
              <th className="py-2 pr-2 font-semibold">Description</th>
              <th className="py-2 pr-2 font-semibold">HSN/SAC</th>
              <th className="py-2 pr-2 text-right font-semibold">Qty</th>
              <th className="py-2 pr-2 text-right font-semibold">Rate</th>
              <th className="py-2 pr-2 text-right font-semibold">Disc</th>
              <th className="py-2 pr-2 text-right font-semibold">GST</th>
              <th className="py-2 text-right font-semibold">Taxable value</th>
            </tr>
          </thead>
          <tbody>
            {q.items.map((item, i) => (
              <tr key={item.id} className="border-b border-black/10">
                <td className="py-1.5 pr-2 align-top">{i + 1}</td>
                <td className="py-1.5 pr-2 align-top">{item.description}</td>
                <td className="py-1.5 pr-2 align-top">{item.hsn ?? "—"}</td>
                <td className="py-1.5 pr-2 text-right align-top tabular-nums">{Number(item.quantity)}</td>
                <td className="py-1.5 pr-2 text-right align-top tabular-nums">{rupees(item.unitPrice)}</td>
                <td className="py-1.5 pr-2 text-right align-top tabular-nums">{Number(item.discountPct) ? `${Number(item.discountPct)}%` : "—"}</td>
                <td className="py-1.5 pr-2 text-right align-top tabular-nums">{Number(item.taxPct)}%</td>
                <td className="py-1.5 text-right align-top tabular-nums">{rupees(item.lineTotal)}</td>
              </tr>
            ))}
          </tbody>
        </table>

        <div className="flex flex-wrap items-start justify-between gap-6">
          <p className="max-w-sm text-sm">
            <span className="text-black/60">Amount in words: </span>
            {amountInWords(Number(q.total))}
          </p>
          <div className="ml-auto w-full max-w-xs [&_dt]:text-black/60"><GstLines quote={q} /></div>
        </div>

        {q.notes && (
          <section className="border-t border-black/20 pt-4 text-sm">
            <h2 className="mb-1 font-semibold">Terms and notes</h2>
            <p className="whitespace-pre-wrap">{q.notes}</p>
          </section>
        )}
        <footer className="border-t border-black/20 pt-3 text-xs text-black/60">
          This is a quotation, not a tax invoice.{q.createdByName ? ` Prepared by ${q.createdByName}.` : ""}
        </footer>
      </article>
    </div>
  );
}
