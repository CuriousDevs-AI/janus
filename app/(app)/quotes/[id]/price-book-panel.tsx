"use client";

import Link from "next/link";
import { useState } from "react";
import { BookOpen } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { PriceBook, PriceBookApplies } from "@/lib/api/quotes-types";

const SOURCE: Record<PriceBookApplies["source"], string> = {
  deal: "this deal's book",
  customer: "the customer's book",
  default: "the company's default book",
  none: "no price book: catalogue prices",
};

/** Which price book prices this deal's quotes, and (for managers) choosing the deal's or the customer's book. */
export function PriceBookPanel({ dealId, onChanged }: { dealId: string; onChanged?: () => void }) {
  const applies = useApi<PriceBookApplies>(`/deals/${dealId}/price-book`);
  const books = useApi<PriceBook[]>("/price-books");
  const [busy, setBusy] = useState(false);
  const a = applies.data;
  if (!a) return null;
  const list = books.data ?? [];

  async function assign(kind: "deal" | "contact", recordId: string, priceBookId: string) {
    setBusy(true);
    try {
      await api("/price-books/assign", { method: "PUT", body: JSON.stringify({ kind, recordId, priceBookId: priceBookId || null }) });
      toast.success(priceBookId ? "Price book set. New lines and Take deal pricing use it." : "Price book taken off");
      applies.reload();
      onChanged?.();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  const picker = (id: string, label: string, value: string, onPick: (v: string) => void) => (
    <div className="space-y-1">
      <label htmlFor={id} className="text-xs text-muted-foreground">{label}</label>
      <select id={id} disabled={busy} className="h-8 w-full border border-input bg-surface-2 px-2 text-xs" value={value} onChange={(e) => onPick(e.target.value)}>
        <option value="">None</option>
        {list.map((b) => <option key={b.id} value={b.id}>{b.name}{b.currency !== "INR" ? ` (${b.currency})` : ""}{b.live ? "" : " (not in use)"}</option>)}
      </select>
    </div>
  );

  return (
    <section className="space-y-2 border border-border bg-surface p-4 text-sm">
      <h2 className="flex items-center gap-1.5 font-semibold"><BookOpen className="size-4" /> Price book</h2>
      <p className="text-xs text-muted-foreground">
        {a.effectiveBookName ? <>Prices come from <span className="font-medium text-foreground">{a.effectiveBookName}</span>, {SOURCE[a.source]}.</> : `Prices come from ${SOURCE.none}.`}
        {" "}Selling below the book price counts as a discount.
      </p>
      {a.canAssign && list.length > 0 && (
        <div className="grid gap-2">
          {picker("pb-deal", "This deal", a.dealBook?.priceBookId ?? "", (v) => void assign("deal", dealId, v))}
          {a.contactId && picker("pb-customer", "This customer, for all their deals", a.customerBook?.priceBookId ?? "", (v) => void assign("contact", a.contactId!, v))}
        </div>
      )}
      {a.canAssign && list.length === 0 && (
        <p className="text-xs text-muted-foreground">No price books yet. <Link className="text-accent hover:underline" href="/quotes/price-books">Make one</Link>.</p>
      )}
    </section>
  );
}
