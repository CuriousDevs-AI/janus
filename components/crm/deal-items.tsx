"use client";

import { useState } from "react";
import { Plus, Trash2, Lock, BookOpen, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { CrmProduct, DealItem } from "@/lib/api/types";
import { CHECK_RATES, GST_RATES, UNITS, rupees, toPaise, type DealLinePrice } from "@/lib/api/quotes-types";
import { useApi } from "@/lib/api/use-api";
import { useFieldAccess } from "@/lib/field-access";
import { CatalogueLink } from "@/components/crm/catalogue-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const CUSTOM = "custom";

/** The line's value before GST in rupees, rounded the way the server rounds it (crm/gst.py). */
function lineTotal(qty: string, price: string, disc: string) {
  const gross = Math.round((parseFloat(qty) || 0) * toPaise(price || "0"));
  const off = Math.min(gross, Math.round((gross * (parseFloat(disc) || 0)) / 100));
  return (gross - off) / 100;
}
const formatCurrencyINR = (value: number) => rupees(value);

interface LineItem {
  id?: string;
  productId: string;
  description: string;
  quantity: string;
  unitPrice: string;
  discountPct: string;
  hsn: string;
  unit: string;
  gstRate: string;
  /** The price book's price for this product and quantity (the server works it out). */
  listPrice: string | null;
  priceBookName: string | null;
  /** The deal owner's discount limit, when one applies. */
  limitPct: string | null;
}

/** How far the line sells below its book price, in percent (its own discount without a book). */
function belowBook(l: LineItem) {
  if (!l.listPrice) return parseFloat(l.discountPct) || 0;
  const atList = Math.round((parseFloat(l.quantity) || 0) * toPaise(l.listPrice));
  if (atList <= 0) return 0;
  const taxable = Math.round(lineTotal(l.quantity, l.unitPrice, l.discountPct) * 100);
  return Math.max(0, Math.round(((atList - taxable) * 10000) / atList) / 100);
}

function fromItem(i: DealItem): LineItem {
  return {
    id: i.id,
    productId: i.productId || CUSTOM,
    description: i.description,
    quantity: i.quantity,
    unitPrice: i.unitPrice,
    discountPct: i.discountPct,
    hsn: i.hsn ?? "",
    unit: (i as DealItem & { unit?: string | null }).unit ?? "",
    gstRate: String(Number(i.gstRate ?? 18)),
    listPrice: i.listPrice ?? null,
    priceBookName: i.priceBookName ?? null,
    limitPct: i.limitPct ?? null,
  };
}

const same = (a: LineItem, b: LineItem) =>
  (["description", "quantity", "unitPrice", "discountPct", "hsn", "unit", "gstRate"] as const).every(
    (k) => String(a[k]) === String(b[k]),
  );

/**
 * The deal's products and services. Their total (before GST) is the deal's value; GST is added on
 * the quote. A won or lost deal's items are fixed: reopen it to change them.
 */
export function DealItemsEditor({
  dealId,
  items,
  onChanged,
  readOnly,
  closed,
}: {
  dealId: string;
  items: DealItem[];
  onChanged?: () => void;
  readOnly?: boolean;
  closed?: boolean;
}) {
  const products = useApi<CrmProduct[]>(readOnly || closed ? null : "/products");
  const [lines, setLines] = useState<LineItem[]>(items.map(fromItem));
  const [busy, setBusy] = useState(false);
  const locked = readOnly || closed;
  const fields = useFieldAccess();
  const discountSeen = !fields.hidden("discount");

  function addLine() {
    setLines([
      ...lines,
      { productId: CUSTOM, description: "", quantity: "1", unitPrice: "0", discountPct: "0", hsn: "", unit: "", gstRate: "18", listPrice: null, priceBookName: null, limitPct: null },
    ]);
  }

  /**
   * The price book price for a catalogue line at its quantity (deal's book, else the customer's,
   * else the default, else the catalogue). With `onlyIfAtBook`, a typed price is left alone.
   */
  async function bookPrice(idx: number, productId: string, quantity: string, onlyIfAtBook: boolean) {
    const qty = parseFloat(quantity);
    if (productId === CUSTOM || !(qty > 0)) return;
    try {
      const p = await api<DealLinePrice>(`/deals/${dealId}/line-price?productId=${encodeURIComponent(productId)}&quantity=${qty}`);
      setLines((current) => current.map((l, i) => {
        if (i !== idx || l.productId !== productId) return l;
        const atBook = l.listPrice !== null && toPaise(l.unitPrice || "0") === toPaise(l.listPrice);
        const keepTyped = onlyIfAtBook && !atBook;
        return {
          ...l,
          unitPrice: keepTyped || p.unitPrice === undefined ? l.unitPrice : p.unitPrice,
          listPrice: p.listPrice ?? null,
          priceBookName: p.priceBookName,
          limitPct: p.limitPct ?? l.limitPct,
        };
      }));
    } catch {
      // The catalogue price already filled in stands; the server prices the line again on save.
    }
  }

  function updateLine<K extends keyof LineItem>(idx: number, field: K, value: LineItem[K]) {
    const updated = [...lines];
    updated[idx] = { ...updated[idx], [field]: value };
    if (field === "productId" && value !== CUSTOM) {
      const product = (products.data ?? []).find((p) => p.id === value);
      if (product) {
        const rate = String(Number(product.taxPct));
        updated[idx] = {
          ...updated[idx],
          description: product.name,
          unitPrice: product.unitPrice,
          hsn: product.hsn ?? "",
          unit: product.unit && product.unit !== "unit" ? product.unit.toUpperCase().slice(0, 10) : "",
          gstRate: (GST_RATES as readonly string[]).includes(rate) ? rate : "18",
          listPrice: null,
          priceBookName: null,
        };
        void bookPrice(idx, product.id, updated[idx].quantity, false);
      }
    } else if (field === "productId") {
      updated[idx] = { ...updated[idx], listPrice: null, priceBookName: null };
    }
    setLines(updated);
  }

  async function applyBookPrices() {
    setBusy(true);
    try {
      await api(`/deals/${dealId}/items/book-prices`, { method: "POST" });
      toast.success("Catalogue lines now carry the price book's prices");
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
      onChanged?.();
    }
  }

  const limit = lines.find((l) => l.limitPct)?.limitPct ?? null;
  const overLimit = discountSeen && limit !== null ? lines.filter((l) => belowBook(l) > Number(limit)).length : 0;
  const dirty = lines.length !== items.length || lines.some((l, i) => !l.id || l.id !== items[i]?.id || !same(l, fromItem(items[i])));
  const savedBooked = items.some((i) => i.productId);

  const grandTotal = lines.reduce((sum, l) => sum + lineTotal(l.quantity, l.unitPrice, l.discountPct), 0);
  const badHsn = lines.some((l) => l.hsn && !/^\d{4,8}$/.test(l.hsn));
  const missingHsn = lines.filter((l) => !l.hsn).length;

  async function save() {
    setBusy(true);
    try {
      const before = new Map(items.map((i) => [i.id, fromItem(i)]));
      const kept = new Set(lines.filter((l) => l.id).map((l) => l.id));
      for (const item of items) {
        if (!kept.has(item.id)) await api(`/deals/${dealId}/items/${item.id}`, { method: "DELETE" });
      }
      for (const line of lines) {
        const fields = {
          description: line.description,
          quantity: line.quantity,
          unitPrice: line.unitPrice,
          discountPct: line.discountPct,
          hsn: line.hsn.trim() || null,
          unit: line.unit.trim() || null,
          gstRate: line.gstRate,
        };
        const old = line.id ? before.get(line.id) : undefined;
        if (old) {
          if (!same(old, line)) {
            await api(`/deals/${dealId}/items/${line.id}`, { method: "PUT", body: JSON.stringify(fields) });
          }
        } else {
          await api(`/deals/${dealId}/items`, {
            method: "POST",
            body: JSON.stringify({ ...fields, productId: line.productId === CUSTOM ? null : line.productId }),
          });
        }
      }
      toast.success("Pricing saved");
      onChanged?.();
    } catch (e) {
      toast.error(message(e));
      onChanged?.();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      {closed && !readOnly && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Lock className="size-3.5" /> This deal is closed, so its pricing is fixed. Reopen it to change it.
        </p>
      )}
      {lines.length === 0 && (
        <p className="py-4 text-sm text-muted-foreground">
          Nothing priced yet. Add each product, service, plan or fee to quote it with GST.
        </p>
      )}
      {!locked && products.data && <CatalogueLink count={products.data.filter((p) => p.active).length} />}
      {lines.length > 0 && (
      <div className="overflow-x-auto">
        <Table className={locked ? "min-w-[640px]" : "min-w-[900px]"}>
          <TableHeader>
            <TableRow>
              {!locked && <TableHead className="w-[180px]">From catalogue</TableHead>}
              <TableHead className="min-w-[160px]">Description</TableHead>
              <TableHead className="w-24">HSN/SAC</TableHead>
              <TableHead className="w-20">Qty</TableHead>
              <TableHead className="w-20">Unit</TableHead>
              <TableHead className="w-28">Unit price</TableHead>
              <TableHead className="w-20">Disc %</TableHead>
              <TableHead className="w-20">GST %</TableHead>
              <TableHead className="w-28 text-right">Value</TableHead>
              {!locked && <TableHead className="w-10" />}
            </TableRow>
          </TableHeader>
          <TableBody>
            {lines.map((line, idx) => (
              <TableRow key={line.id ?? `new-${idx}`}>
                {!locked && (
                  <TableCell>
                    <Select value={line.productId} onValueChange={(v) => updateLine(idx, "productId", v)}>
                      <SelectTrigger className="h-8 text-xs" aria-label="From catalogue"><SelectValue placeholder="Select" /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value={CUSTOM}>Typed in</SelectItem>
                        {(products.data ?? []).filter((p) => p.active).map((p) => (
                          <SelectItem key={p.id} value={p.id}>{p.name}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </TableCell>
                )}
                <TableCell>
                  {locked ? line.description : (
                    <Input aria-label="Description" className="h-8 min-w-[9rem] text-xs" value={line.description} onChange={(e) => updateLine(idx, "description", e.target.value)} />
                  )}
                  <BookNote line={line} discountSeen={discountSeen} />
                </TableCell>
                <TableCell>
                  {locked ? (line.hsn || <span className="text-warning">Missing</span>) : (
                    <Input
                      aria-label="HSN or SAC code"
                      className="h-8 min-w-[5.5rem] text-xs"
                      inputMode="numeric"
                      placeholder="9403"
                      value={line.hsn}
                      onChange={(e) => updateLine(idx, "hsn", e.target.value.replace(/\D/g, "").slice(0, 8))}
                    />
                  )}
                </TableCell>
                <TableCell>
                  {locked ? line.quantity : (
                    <Input aria-label="Quantity" className="h-8 min-w-[4rem] text-xs" type="number" min="0.01" step="any" value={line.quantity} onChange={(e) => updateLine(idx, "quantity", e.target.value)} onBlur={() => void bookPrice(idx, line.productId, line.quantity, true)} />
                  )}
                </TableCell>
                <TableCell>
                  {locked ? (line.unit || "—") : (
                    <Input aria-label="Unit" list="deal-units" className="h-8 min-w-[4rem] text-xs" maxLength={10} value={line.unit} onChange={(e) => updateLine(idx, "unit", e.target.value.toUpperCase())} />
                  )}
                </TableCell>
                <TableCell>
                  {locked ? formatCurrencyINR(parseFloat(line.unitPrice)) : (
                    <Input aria-label="Unit price" className="h-8 min-w-[6rem] text-xs" type="number" min="0" step="any" value={line.unitPrice} onChange={(e) => updateLine(idx, "unitPrice", e.target.value)} />
                  )}
                </TableCell>
                <TableCell>
                  {locked ? `${Number(line.discountPct)}%` : (
                    <Input aria-label="Discount percent" className="h-8 min-w-[3.5rem] text-xs" type="number" min="0" max="100" value={line.discountPct} onChange={(e) => updateLine(idx, "discountPct", e.target.value)} />
                  )}
                </TableCell>
                <TableCell>
                  {locked ? `${line.gstRate}%` : (
                    <select
                      aria-label="GST rate"
                      value={line.gstRate}
                      onChange={(e) => updateLine(idx, "gstRate", e.target.value)}
                      className="h-8 w-full min-w-[4rem] border border-input bg-surface-2 px-1 text-xs"
                    >
                      {GST_RATES.map((r) => <option key={r} value={r}>{r}%{CHECK_RATES.has(r) ? " (check)" : ""}</option>)}
                    </select>
                  )}
                </TableCell>
                <TableCell className="text-right font-medium tabular-nums">
                  {formatCurrencyINR(lineTotal(line.quantity, line.unitPrice, line.discountPct))}
                </TableCell>
                {!locked && (
                  <TableCell>
                    <Button variant="ghost" size="sm" className="size-7 p-0" aria-label="Remove line" onClick={() => setLines(lines.filter((_, i) => i !== idx))}>
                      <Trash2 className="size-3.5 text-muted-foreground" />
                    </Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
            {lines.length > 0 && (
              <TableRow>
                <TableCell colSpan={locked ? 7 : 8} className="text-right text-sm font-semibold">Deal value (before GST)</TableCell>
                <TableCell className="text-right font-bold tabular-nums">{formatCurrencyINR(grandTotal)}</TableCell>
                {!locked && <TableCell />}
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      )}
      <datalist id="deal-units">{UNITS.map((u) => <option key={u} value={u} />)}</datalist>
      {missingHsn > 0 && lines.length > 0 && (
        <p className="text-xs text-warning">
          {missingHsn} line{missingHsn === 1 ? " has" : "s have"} no HSN/SAC code. Add it before sending a quote (needed once your company is GST-registered) and for the invoice.
        </p>
      )}
      {badHsn && <p className="text-xs text-danger">An HSN/SAC code has 4 to 8 digits.</p>}
      {overLimit > 0 && (
        <p role="status" className="text-xs text-warning">
          {overLimit} line{overLimit === 1 ? " sells" : "s sell"} more than {Number(limit)}% below the price book, the deal owner&apos;s discount limit. A quote made from this deal will need a manager&apos;s approval before it is sent.
        </p>
      )}
      {!locked && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={addLine} className="gap-1">
            <Plus className="size-3.5" /> Add line
          </Button>
          <Button size="sm" onClick={() => void save()} disabled={busy || badHsn}>{busy ? "Saving…" : "Save pricing"}</Button>
          {savedBooked && (
            <Button
              variant="ghost"
              size="sm"
              className="gap-1"
              onClick={() => void applyBookPrices()}
              disabled={busy || dirty}
              title={dirty ? "Save or undo your changes first" : "Set every catalogue line to the price book's price for its quantity"}
            >
              <RefreshCw className="size-3.5" /> Use book prices
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** Under a line's description: which price book priced it and how far below the book it sells. */
function BookNote({ line, discountSeen }: { line: LineItem; discountSeen: boolean }) {
  if (line.productId === CUSTOM) return null;
  if (!line.listPrice) {
    return <p className="mt-1 text-[11px] text-muted-foreground">Catalogue price (no price book)</p>;
  }
  const off = belowBook(line);
  const over = line.limitPct !== null && off > Number(line.limitPct);
  return (
    <p className="mt-1 flex flex-wrap items-center gap-x-1.5 text-[11px] text-muted-foreground">
      <BookOpen className="size-3" aria-hidden />
      <span>{line.priceBookName ?? "Price book"}: {rupees(Number(line.listPrice))}</span>
      {discountSeen && off > 0 && (
        <span className={over ? "font-medium text-warning" : undefined}>
          · {off}% below book{over ? ", needs approval" : ""}
        </span>
      )}
    </p>
  );
}
