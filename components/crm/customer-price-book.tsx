"use client";

import Link from "next/link";
import { useState } from "react";
import { BookOpen } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CustomerPriceBook as Applies, PriceBook } from "@/lib/api/quotes-types";

/**
 * The customer's price book: the prices their deals and quotes start at, unless a deal has its
 * own. Everyone who can see the customer sees which book applies; a sales manager or admin
 * (quotes:approve or settings:manage, the same rule the server checks) chooses it.
 */
export function CustomerPriceBook({ contactId, className }: { contactId: string; className?: string }) {
  const applies = useApi<Applies>(`/contacts/${contactId}/price-book`);
  const books = useApi<PriceBook[]>(applies.data?.canAssign ? "/price-books" : null);
  const [busy, setBusy] = useState(false);
  const a = applies.data;
  if (!a) return null;
  const list = books.data ?? [];

  async function choose(priceBookId: string) {
    setBusy(true);
    try {
      await api("/price-books/assign", {
        method: "PUT",
        body: JSON.stringify({ kind: "contact", recordId: contactId, priceBookId: priceBookId || null }),
      });
      toast.success(priceBookId ? "Price book set. This customer's new deal lines and quotes take its prices." : "Price book taken off");
      applies.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  const summary = a.effectiveBookName
    ? a.source === "customer"
      ? <>Their deals are priced from <span className="font-medium text-foreground">{a.effectiveBookName}</span>.</>
      : <>No book of their own: their deals use the company&apos;s default, <span className="font-medium text-foreground">{a.effectiveBookName}</span>.</>
    : "No price book applies: their deals use catalogue prices.";

  return (
    <section className={className ?? "mt-5 space-y-2 border border-border bg-surface p-4 text-sm"} aria-labelledby={`pb-${contactId}`}>
      <h3 id={`pb-${contactId}`} className="flex items-center gap-1.5 text-sm font-semibold">
        <BookOpen className="size-4" /> Price book
      </h3>
      <p className="text-xs text-muted-foreground">
        {summary} A deal can still have its own book, and selling below the book counts as a discount.
      </p>
      {a.canAssign && list.length > 0 && (
        <div className="space-y-1">
          <label htmlFor={`pb-pick-${contactId}`} className="text-xs text-muted-foreground">This customer&apos;s book</label>
          <select
            id={`pb-pick-${contactId}`}
            disabled={busy}
            className="h-8 w-full max-w-sm border border-input bg-surface-2 px-2 text-xs"
            value={a.customerBook?.priceBookId ?? ""}
            onChange={(e) => void choose(e.target.value)}
          >
            <option value="">None{a.defaultBookName ? ` (use the default, ${a.defaultBookName})` : ""}</option>
            {list.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}{b.currency !== "INR" ? ` (${b.currency}, not used for rupee quotes)` : ""}{b.live ? "" : " (not in use)"}
              </option>
            ))}
          </select>
        </div>
      )}
      {a.canAssign && books.data && list.length === 0 && (
        <p className="text-xs text-muted-foreground">
          No price books yet. <Link className="text-accent hover:underline" href="/quotes/price-books">Make one</Link>.
        </p>
      )}
    </section>
  );
}
