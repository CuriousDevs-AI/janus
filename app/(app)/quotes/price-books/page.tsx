"use client";

import Link from "next/link";
import { useState } from "react";
import { ArrowLeft, BookOpen, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmProduct } from "@/lib/api/types";
import type { PriceBook, PriceBookDetail, QuoteSettings } from "@/lib/api/quotes-types";
import { formatDay, rupees } from "@/lib/api/quotes-types";
import { PageHeader } from "@/components/shared/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED", "SGD"];
const select = "h-8 w-full border border-input bg-surface-2 px-2 text-xs";

interface Row { key: string; productId: string; minQty: string; unitPrice: string; validFrom: string; validTo: string; active: boolean }
interface Form { name: string; currency: string; description: string; isDefault: boolean; active: boolean; validFrom: string; validTo: string; rows: Row[] }

const key = () => `r${Math.random().toString(36).slice(2, 10)}`;
const blank = (): Form => ({ name: "", currency: "INR", description: "", isDefault: false, active: true, validFrom: "", validTo: "", rows: [] });

function toForm(b: PriceBookDetail): Form {
  return {
    name: b.name, currency: b.currency, description: b.description, isDefault: b.isDefault, active: b.active,
    validFrom: b.validFrom ?? "", validTo: b.validTo ?? "",
    rows: b.entries.map((e) => ({ key: key(), productId: e.productId, minQty: e.minQty, unitPrice: e.unitPrice, validFrom: e.validFrom ?? "", validTo: e.validTo ?? "", active: e.active })),
  };
}

function money(currency: string, value: string) {
  return currency === "INR" ? rupees(value) : `${currency} ${Number(value).toFixed(2)}`;
}

function BookEditor({ book, canEdit, products, onDone }: { book: PriceBookDetail | null; canEdit: boolean; products: CrmProduct[]; onDone: (id: string | null) => void }) {
  const [f, setF] = useState<Form>(() => (book ? toForm(book) : blank()));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const setRow = (i: number, patch: Partial<Row>) => setF((x) => ({ ...x, rows: x.rows.map((r, n) => (n === i ? { ...r, ...patch } : r)) }));
  const names = new Map(products.map((p) => [p.id, p]));
  const bad = f.rows.findIndex((r) => !r.productId || !(Number(r.minQty) > 0) || r.unitPrice === "" || Number(r.unitPrice) < 0);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const body = {
        name: f.name.trim(), currency: f.currency, description: f.description, isDefault: f.isDefault, active: f.active,
        validFrom: f.validFrom || null, validTo: f.validTo || null,
        entries: f.rows.map((r) => ({ productId: r.productId, minQty: r.minQty, unitPrice: r.unitPrice, validFrom: r.validFrom || null, validTo: r.validTo || null, active: r.active })),
      };
      const saved = await api<PriceBookDetail>(book ? `/price-books/${book.id}` : "/price-books", { method: book ? "PUT" : "POST", body: JSON.stringify(body) });
      toast.success(`${saved.name} saved`);
      onDone(saved.id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!book) return;
    setBusy(true);
    try {
      await api(`/price-books/${book.id}`, { method: "DELETE" });
      toast.success(`${book.name} deleted`);
      setConfirm(false);
      onDone(null);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <div className="space-y-1"><Label htmlFor="pb-name" className="text-xs">Name</Label>
          <Input id="pb-name" className="h-8 text-sm" maxLength={80} disabled={!canEdit} placeholder="Wholesale" value={f.name} onChange={(e) => set("name", e.target.value)} /></div>
        <div className="space-y-1"><Label htmlFor="pb-cur" className="text-xs">Currency</Label>
          <select id="pb-cur" className={select} disabled={!canEdit} value={f.currency} onChange={(e) => set("currency", e.target.value)}>
            {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          {f.currency !== "INR" && <p className="text-[11px] text-muted-foreground">Quotes are in rupees with GST, so a {f.currency} book is kept as a reference price list and never prices a quote.</p>}
        </div>
        <div className="space-y-1"><Label htmlFor="pb-from" className="text-xs">In use from (optional)</Label>
          <Input id="pb-from" type="date" className="h-8 text-sm" disabled={!canEdit} value={f.validFrom} onChange={(e) => set("validFrom", e.target.value)} /></div>
        <div className="space-y-1"><Label htmlFor="pb-to" className="text-xs">Until (optional)</Label>
          <Input id="pb-to" type="date" className="h-8 text-sm" disabled={!canEdit} value={f.validTo} onChange={(e) => set("validTo", e.target.value)} /></div>
        <div className="space-y-1 sm:col-span-2"><Label htmlFor="pb-desc" className="text-xs">Who it is for (optional)</Label>
          <Textarea id="pb-desc" rows={2} maxLength={1000} disabled={!canEdit} placeholder="Dealers buying 50+ units a month" value={f.description} onChange={(e) => set("description", e.target.value)} /></div>
        <div className="flex items-center gap-2"><Switch id="pb-default" disabled={!canEdit} checked={f.isDefault} onCheckedChange={(v) => set("isDefault", v)} /><Label htmlFor="pb-default" className="text-xs">Default for customers without a book</Label></div>
        <div className="flex items-center gap-2"><Switch id="pb-active" disabled={!canEdit} checked={f.active} onCheckedChange={(v) => set("active", v)} /><Label htmlFor="pb-active" className="text-xs">In use</Label></div>
      </section>

      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold">Prices</h3>
          {canEdit && <Button size="sm" variant="secondary" className="gap-1" disabled={products.length === 0} onClick={() => set("rows", [...f.rows, { key: key(), productId: "", minQty: "1", unitPrice: "", validFrom: "", validTo: "", active: true }])}><Plus className="size-3.5" /> Price</Button>}
        </div>
        <p className="text-xs text-muted-foreground">Add a product more than once for quantity tiers: the highest minimum quantity reached wins. Dates let a price start or end on its own.</p>
        {products.length === 0 && <p className="border border-dashed border-border p-4 text-center text-sm text-muted-foreground">Add products to the catalogue first.</p>}
        {f.rows.length === 0 && products.length > 0 && <p className="border border-dashed border-border p-4 text-center text-sm text-muted-foreground">No prices yet. Products not listed keep their catalogue price.</p>}
        <ol className="space-y-2">
          {f.rows.map((r, i) => {
            const p = names.get(r.productId);
            return (
              <li key={r.key} className="grid grid-cols-2 gap-2 border border-border bg-surface p-3 sm:grid-cols-[1fr_80px_110px_130px_130px_auto_auto]">
                <div className="col-span-2 space-y-0.5 sm:col-span-1"><Label className="text-[10px] text-muted-foreground">Product</Label>
                  <select aria-label={`Row ${i + 1} product`} className={select} disabled={!canEdit} value={r.productId} onChange={(e) => setRow(i, { productId: e.target.value })}>
                    <option value="">Choose…</option>
                    {products.filter((x) => x.active || x.id === r.productId).map((x) => <option key={x.id} value={x.id}>{x.name}{x.sku ? ` (${x.sku})` : ""}</option>)}
                  </select>
                  {p && <p className="text-[10px] text-muted-foreground">Catalogue {rupees(p.unitPrice)}</p>}
                </div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">From qty</Label>
                  <Input aria-label={`Row ${i + 1} minimum quantity`} type="number" min="0.001" step="any" className="h-8 text-xs" disabled={!canEdit} value={r.minQty} onChange={(e) => setRow(i, { minQty: e.target.value })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Price ({f.currency})</Label>
                  <Input aria-label={`Row ${i + 1} price`} type="number" min="0" step="0.01" className="h-8 text-xs" disabled={!canEdit} value={r.unitPrice} onChange={(e) => setRow(i, { unitPrice: e.target.value })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">From</Label>
                  <Input aria-label={`Row ${i + 1} from date`} type="date" className="h-8 text-xs" disabled={!canEdit} value={r.validFrom} onChange={(e) => setRow(i, { validFrom: e.target.value })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Until</Label>
                  <Input aria-label={`Row ${i + 1} until date`} type="date" className="h-8 text-xs" disabled={!canEdit} value={r.validTo} onChange={(e) => setRow(i, { validTo: e.target.value })} /></div>
                <label className="flex items-center gap-1.5 self-end pb-2 text-xs"><input type="checkbox" disabled={!canEdit} checked={r.active} onChange={(e) => setRow(i, { active: e.target.checked })} /> On</label>
                {canEdit && <Button size="icon" variant="ghost" className="self-end" aria-label={`Remove row ${i + 1}`} onClick={() => set("rows", f.rows.filter((_, n) => n !== i))}><Trash2 className="size-3.5 text-muted-foreground" /></Button>}
              </li>
            );
          })}
        </ol>
      </section>

      {book && book.links.length > 0 && (
        <section className="space-y-2 border border-border bg-surface p-4">
          <h3 className="text-sm font-semibold">Given to</h3>
          <ul className="space-y-1 text-xs">
            {book.links.map((l) => (
              <li key={`${l.kind}-${l.recordId}`}>
                {l.kind === "contact" ? "Customer" : "Deal"}:{" "}
                <Link className="text-accent hover:underline" href={l.kind === "contact" ? `/customers/${l.recordId}` : `/deals/${l.recordId}`}>{l.label}</Link>
              </li>
            ))}
          </ul>
          <p className="text-[11px] text-muted-foreground">Managers set a deal&apos;s or customer&apos;s book from the quote page.</p>
        </section>
      )}

      {error && <p role="alert" className="border border-danger/40 bg-danger-muted px-3 py-2 text-sm text-danger">{error}</p>}
      {bad >= 0 && <p className="text-xs text-danger">Row {bad + 1}: choose a product, a quantity above 0 and a price.</p>}
      {canEdit && (
        <div className="flex flex-wrap justify-between gap-2">
          {book ? <Button variant="ghost" className="text-danger" disabled={busy} onClick={() => setConfirm(true)}>Delete book</Button> : <span />}
          <Button disabled={busy || f.name.trim().length < 2 || bad >= 0} onClick={() => void save()}>{busy ? "Saving…" : "Save price book"}</Button>
        </div>
      )}

      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete {book?.name}?</DialogTitle>
            <DialogDescription>Its prices and every customer and deal given this book lose it. Quotes already made keep their prices.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setConfirm(false)}>Keep it</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void remove()}>Delete</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default function PriceBooksPage() {
  const books = useApi<PriceBook[]>("/price-books");
  const settings = useApi<QuoteSettings>("/quotes/settings");
  const products = useApi<CrmProduct[]>("/products?status=all");
  const [open, setOpen] = useState<string | "new" | null>(null);
  const detail = useApi<PriceBookDetail>(open && open !== "new" ? `/price-books/${open}` : null);
  const canEdit = settings.data?.canEdit ?? false;
  const list = books.data ?? [];

  const done = (id: string | null) => {
    books.reload();
    if (id) {
      setOpen(id);
      detail.reload();
    } else setOpen(null);
  };

  return (
    <div className="mx-auto w-full max-w-5xl pb-10">
      <div className="px-4 pt-4 sm:px-6"><Link href="/quotes/settings?workspace=crm-sales" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" /> Quote settings</Link></div>
      <PageHeader
        title="Price books"
        description="Named price lists, such as Retail, Wholesale or Distributor. Give one to a customer or a deal and new quote lines take its price; selling below it counts as a discount. GST is worked out as usual."
        className="px-4 sm:px-6"
      />
      <div className="grid gap-4 px-4 sm:px-6 lg:grid-cols-[280px_1fr]">
        <aside className="space-y-2">
          {canEdit && <Button size="sm" className="w-full gap-1" onClick={() => setOpen("new")}><Plus className="size-3.5" /> New price book</Button>}
          {books.error && <p role="alert" className="text-sm text-danger">{books.error}</p>}
          {!books.data && !books.error && <p className="text-sm text-muted-foreground" role="status">Loading…</p>}
          {books.data && list.length === 0 && (
            <p className="border border-dashed border-border p-4 text-sm text-muted-foreground">No price books yet. Every quote uses the catalogue price.</p>
          )}
          <ul className="space-y-1">
            {list.map((b) => (
              <li key={b.id}>
                <button type="button" onClick={() => setOpen(b.id)} className={`w-full border p-3 text-left text-sm ${open === b.id ? "border-accent-border bg-accent-muted" : "border-border bg-surface hover:bg-surface-2"}`}>
                  <span className="flex flex-wrap items-center gap-1.5 font-medium">
                    <BookOpen className="size-3.5" /> {b.name}
                    {b.isDefault && <Badge variant="info">Default</Badge>}
                    {b.currency !== "INR" && <Badge variant="neutral">{b.currency}</Badge>}
                    {!b.live && <Badge variant="warning">Not in use</Badge>}
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    {b.entryCount} price{b.entryCount === 1 ? "" : "s"} · {b.customerCount} customer{b.customerCount === 1 ? "" : "s"} · {b.dealCount} deal{b.dealCount === 1 ? "" : "s"}
                    {b.validTo ? ` · until ${formatDay(b.validTo)}` : ""}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </aside>
        <div className="min-w-0">
          {open === null && <p className="border border-dashed border-border p-6 text-center text-sm text-muted-foreground">Choose a price book{canEdit ? " or make a new one" : ""}.</p>}
          {open === "new" && <BookEditor key="new" book={null} canEdit={canEdit} products={products.data ?? []} onDone={done} />}
          {open && open !== "new" && !detail.data && !detail.error && <p className="text-sm text-muted-foreground" role="status">Loading…</p>}
          {open && open !== "new" && detail.error && <p role="alert" className="text-sm text-danger">{detail.error}</p>}
          {open && open !== "new" && detail.data && detail.data.id === open && (
            <>
              {detail.data.entries.length > 0 && (
                <p className="mb-2 text-xs text-muted-foreground">Lowest price: {money(detail.data.currency, detail.data.entries.reduce((m, e) => (Number(e.unitPrice) < Number(m) ? e.unitPrice : m), detail.data.entries[0].unitPrice))}</p>
              )}
              <BookEditor key={`${detail.data.id}-${detail.data.updatedAt}`} book={detail.data} canEdit={canEdit} products={products.data ?? []} onDone={done} />
            </>
          )}
        </div>
      </div>
    </div>
  );
}
