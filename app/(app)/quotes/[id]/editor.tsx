"use client";

import { useState } from "react";
import { Plus, Trash2, Truck } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmProduct } from "@/lib/api/types";
import type { LinePrice, Quote, QuoteParty, SupplyType } from "@/lib/api/quotes-types";
import { CHECK_RATES, GST_RATES, SUPPLY_TYPES, UNITS, previewTotals, rupees } from "@/lib/api/quotes-types";
import { statesByName } from "@/lib/finance/gstin";
import { CatalogueLink } from "@/components/crm/catalogue-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

interface Line {
  key: string;
  kind: "item" | "charge";
  productId: string | null;
  description: string;
  details: string;
  hsn: string;
  unit: string;
  quantity: string;
  unitPrice: string;
  discountKind: "pct" | "amount";
  discountValue: string;
  gstRate: string;
  /** The price book's price for this product and quantity (the server checks it again on save). */
  listPrice: string | null;
  bookNote: string | null;
}

const PARTY_FIELDS: (keyof QuoteParty)[] = ["name", "company", "address", "city", "state", "pin", "gstin", "email", "phone"];
const blankParty = (): QuoteParty => ({ name: "", company: "", address: "", city: "", state: "", stateCode: null, pin: "", gstin: "", email: "", phone: "" });
const select = "h-8 w-full border border-input bg-surface-2 px-2 text-xs";
const rateLabel = (r: string) => `${r}%${CHECK_RATES.has(r) ? " (check rate)" : ""}`;
const key = () => `l${Math.random().toString(36).slice(2, 10)}`;

function trimNumber(v: string) {
  const n = Number(v);
  return Number.isFinite(n) ? String(n) : v;
}

function fromQuote(q: Quote): Line[] {
  return q.items.map((i) => ({
    key: key(),
    kind: i.kind,
    productId: i.productId,
    description: i.description,
    details: i.details,
    hsn: i.hsn ?? "",
    unit: i.unit ?? "",
    quantity: i.quantity,
    unitPrice: i.unitPrice,
    discountKind: i.discountKind,
    discountValue: trimNumber(i.discountValue),
    gstRate: trimNumber(i.gstRate),
    listPrice: i.listPrice ?? null,
    bookNote: null,
  }));
}

function PartyFields({ id, party, onChange }: { id: string; party: QuoteParty; onChange: (p: QuoteParty) => void }) {
  const field = (name: keyof QuoteParty, label: string, extra: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <div className="space-y-1">
      <Label htmlFor={`${id}-${name}`} className="text-xs">{label}</Label>
      <Input id={`${id}-${name}`} className="h-8 text-xs" value={String(party[name] ?? "")} onChange={(e) => onChange({ ...party, [name]: e.target.value })} {...extra} />
    </div>
  );
  return (
    <div className="grid grid-cols-2 gap-2">
      {field("company", "Company")}
      {field("name", "Contact person")}
      <div className="col-span-2">{field("address", "Address", { maxLength: 400 })}</div>
      {field("city", "City")}
      {field("state", "State")}
      {field("pin", "PIN", { inputMode: "numeric", maxLength: 6 })}
      {field("gstin", "GSTIN", { maxLength: 15, onChange: (e) => onChange({ ...party, gstin: e.target.value.toUpperCase() }) })}
      {field("email", "Email")}
      {field("phone", "Phone")}
    </div>
  );
}

/** A draft quote's header and lines, saved in one go. Figures update as you type; the server's
 * answer replaces them on save. */
export function QuoteEditor({ quote, states, onSaved, sellerState }: { quote: Quote; states: Record<string, string>; onSaved: (q: Quote) => void; sellerState: string | null }) {
  const products = useApi<CrmProduct[]>("/products");
  const [lines, setLines] = useState<Line[]>(() => fromQuote(quote));
  const [title, setTitle] = useState(quote.title);
  const [validUntil, setValidUntil] = useState(quote.validUntil ?? "");
  const [supplyType, setSupplyType] = useState<SupplyType>(quote.supplyType);
  const [pos, setPos] = useState(quote.posStateCode ?? "");
  const [sameState, setSameState] = useState<boolean | null>(quote.sameState);
  const [billTo, setBillTo] = useState<QuoteParty>(quote.billTo);
  const [shipTo, setShipTo] = useState<QuoteParty | null>(quote.shipTo);
  const [quoteDiscount, setQuoteDiscount] = useState(trimNumber(quote.quoteDiscount));
  const [terms, setTerms] = useState(quote.terms);
  const [paymentTerms, setPaymentTerms] = useState(quote.paymentTerms);
  const [deliveryTerms, setDeliveryTerms] = useState(quote.deliveryTerms);
  const [notes, setNotes] = useState(quote.notes);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const sellerCode = Object.entries(states).find(([, name]) => name === sellerState)?.[0] ?? null;
  const zero = supplyType === "sez_lut" || supplyType === "export_lut";
  const forcedInter = supplyType === "sez_with_tax" || supplyType === "export_with_tax";
  const within = pos && sellerCode ? pos === sellerCode : sameState;
  const mode = zero ? "zero" : forcedInter ? "inter" : within ? "intra" : "inter";
  const preview = previewTotals(lines, quoteDiscount || "0", mode);
  const highest = lines.filter((l) => l.kind === "item").reduce((m, l) => Math.max(m, Number(l.gstRate) || 0), 0);

  const update = (i: number, patch: Partial<Line>) => setLines((ls) => ls.map((l, n) => (n === i ? { ...l, ...patch } : l)));
  /** The book price for a product line at its quantity: the deal's, the customer's or the default book. */
  async function bookPrice(i: number, productId: string, quantity: string) {
    if (!(Number(quantity) > 0)) return;
    try {
      const price = await api<LinePrice>(`/quotes/${quote.id}/price?productId=${productId}&quantity=${encodeURIComponent(quantity)}`);
      const where = price.priceBookName ? `${price.priceBookName}${price.minQty && Number(price.minQty) > 1 ? `, from ${price.minQty}` : ""}` : null;
      const note = [where && `Price book: ${where}`, price.note].filter(Boolean).join(". ") || null;
      setLines((ls) => ls.map((l, n) => (n === i && l.productId === productId ? { ...l, unitPrice: price.unitPrice ?? l.unitPrice, listPrice: price.listPrice ?? null, bookNote: note } : l)));
    } catch {
      // The catalogue price stays; the server measures the line against the book on save.
    }
  }
  function pick(i: number, productId: string) {
    const p = products.data?.find((x) => x.id === productId);
    if (!p) return update(i, { productId: null, listPrice: null, bookNote: null });
    void bookPrice(i, p.id, lines[i]?.quantity || "1");
    update(i, {
      productId: p.id,
      description: p.name,
      details: p.description?.slice(0, 2000) ?? "",
      hsn: p.hsn ?? "",
      unit: p.unit && p.unit !== "unit" ? p.unit.toUpperCase().slice(0, 10) : "",
      unitPrice: p.unitPrice,
      gstRate: trimNumber(p.taxPct),
    });
  }
  const add = (kind: "item" | "charge") =>
    setLines((ls) => [
      ...ls,
      {
        key: key(), kind, productId: null, description: kind === "charge" ? "Freight" : "", details: "",
        hsn: kind === "charge" ? (ls.find((l) => l.kind === "item" && Number(l.gstRate) === highest)?.hsn ?? "") : "",
        unit: "", quantity: "1", unitPrice: "0", discountKind: "pct", discountValue: "0", listPrice: null, bookNote: null,
        // A charge (freight, packing) takes the main supply's rate: composite supply.
        gstRate: kind === "charge" ? String(highest || 18) : "18",
      },
    ]);

  const badLine = lines.findIndex((l) => !l.description.trim() || !(Number(l.quantity) > 0) || (l.hsn && !/^\d{4,8}$/.test(l.hsn)));

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const party = (p: QuoteParty) => Object.fromEntries(PARTY_FIELDS.map((f) => [f, String(p[f] ?? "").trim()]));
      const saved = await api<Quote>(`/quotes/${quote.id}`, {
        method: "PUT",
        body: JSON.stringify({
          lockVersion: quote.lockVersion,
          title, validUntil: validUntil || null, notes, terms, paymentTerms, deliveryTerms, supplyType,
          posStateCode: pos || null,
          sameState,
          billTo: party(billTo),
          shipTo: shipTo ? party(shipTo) : null,
          quoteDiscount: quoteDiscount || "0",
          lines: lines.map((l) => ({
            kind: l.kind, productId: l.productId, description: l.description.trim(), details: l.details.trim(),
            hsn: l.hsn.trim() || null, unit: l.unit.trim() || null, quantity: l.quantity, unitPrice: l.unitPrice || "0",
            discountKind: l.discountKind, discountValue: l.discountValue || "0", gstRate: l.gstRate,
          })),
        }),
      });
      toast.success(`Saved: ${rupees(saved.total)} with GST`);
      onSaved(saved);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <div className="space-y-1 sm:col-span-2">
          <Label htmlFor="q-title" className="text-xs">Title (what this quote is for)</Label>
          <Input id="q-title" className="h-8 text-sm" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="space-y-1">
          <Label htmlFor="q-valid" className="text-xs">Valid until</Label>
          <Input id="q-valid" type="date" className="h-8 text-sm" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} />
        </div>
        <div className="space-y-1">
          <Label htmlFor="q-supply" className="text-xs">Supply</Label>
          <select id="q-supply" className={select} value={supplyType} onChange={(e) => setSupplyType(e.target.value as SupplyType)}>
            {Object.entries(SUPPLY_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="q-pos" className="text-xs">Place of supply</Label>
          <select id="q-pos" className={select} value={pos} onChange={(e) => setPos(e.target.value)}>
            <option value="">From the buyer&apos;s GSTIN or state</option>
            {statesByName(states).map(([code, name]) => <option key={code} value={code}>{name} ({code})</option>)}
          </select>
        </div>
        {!sellerCode && !zero && !forcedInter && (
          <fieldset className="space-y-1">
            <legend className="text-xs font-medium">Your company&apos;s state is not recorded. Which tax applies?</legend>
            <div className="flex flex-wrap gap-3 text-xs">
              <label className="flex items-center gap-1.5"><input type="radio" checked={sameState === true} onChange={() => setSameState(true)} /> Same state (CGST + SGST)</label>
              <label className="flex items-center gap-1.5"><input type="radio" checked={sameState === false} onChange={() => setSameState(false)} /> Other state (IGST)</label>
            </div>
          </fieldset>
        )}
      </section>

      <section className="grid gap-4 border border-border bg-surface p-4 xl:grid-cols-2">
        <div className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Bill to</h3>
          <PartyFields id="bill" party={billTo} onChange={setBillTo} />
        </div>
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Ship to</h3>
            <Button size="sm" variant="ghost" className="gap-1" onClick={() => setShipTo(shipTo ? null : { ...blankParty(), company: billTo.company, name: billTo.name })}>
              <Truck className="size-3.5" /> {shipTo ? "Same as bill to" : "Ship elsewhere"}
            </Button>
          </div>
          {shipTo ? <PartyFields id="ship" party={shipTo} onChange={setShipTo} /> : <p className="text-xs text-muted-foreground">Goods go to the bill-to address.</p>}
        </div>
      </section>

      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold">Lines</h3>
          <div className="flex flex-wrap items-center justify-end gap-2">
            {(products.data?.length ?? 0) > 0 && <CatalogueLink count={products.data?.length ?? 0} />}
            <Button size="sm" variant="secondary" className="gap-1" onClick={() => add("item")}><Plus className="size-3.5" /> Item</Button>
            <Button size="sm" variant="secondary" className="gap-1" onClick={() => add("charge")}><Plus className="size-3.5" /> Freight / charge</Button>
          </div>
        </div>
        {products.data?.length === 0 && <CatalogueLink count={0} />}
        {lines.length === 0 && <p className="border border-dashed border-border p-4 text-center text-sm text-muted-foreground">Add at least one line.</p>}
        <ol className="space-y-2">
          {lines.map((l, i) => (
            <li key={l.key} className="space-y-2 border border-border bg-surface p-3">
              <div className="flex items-start gap-2">
                <span className="mt-1.5 w-5 shrink-0 text-xs text-muted-foreground">{i + 1}</span>
                <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-[1fr_180px]">
                  <Input aria-label={`Line ${i + 1} description`} className="h-8 text-sm" placeholder={l.kind === "charge" ? "Freight, packing…" : "What you are selling"} maxLength={500} value={l.description} onChange={(e) => update(i, { description: e.target.value })} />
                  {l.kind === "item" ? (
                    <select aria-label={`Line ${i + 1} from catalogue`} className={select} value={l.productId ?? ""} onChange={(e) => pick(i, e.target.value)}>
                      <option value="">Typed in</option>
                      {(products.data ?? []).filter((p) => p.active || p.id === l.productId).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                  ) : (
                    <p className="self-center text-xs text-muted-foreground">Charge, taxed like the main supply</p>
                  )}
                </div>
                <Button size="icon" variant="ghost" aria-label={`Remove line ${i + 1}`} onClick={() => setLines(lines.filter((_, n) => n !== i))}><Trash2 className="size-3.5 text-muted-foreground" /></Button>
              </div>
              <Textarea aria-label={`Line ${i + 1} details`} rows={1} className="min-h-8 text-xs" placeholder="Details (optional)" maxLength={2000} value={l.details} onChange={(e) => update(i, { details: e.target.value })} />
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 2xl:grid-cols-7">
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">HSN/SAC</Label>
                  <Input aria-label={`Line ${i + 1} HSN or SAC`} inputMode="numeric" className={`h-8 text-xs ${!l.hsn ? "border-warning" : ""}`} placeholder="9403" value={l.hsn} onChange={(e) => update(i, { hsn: e.target.value.replace(/\D/g, "").slice(0, 8) })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Qty</Label>
                  <Input aria-label={`Line ${i + 1} quantity`} type="number" min="0.001" step="any" className="h-8 text-xs" value={l.quantity} onChange={(e) => update(i, { quantity: e.target.value })}
                    onBlur={() => { if (l.productId && (l.listPrice === null || Number(l.unitPrice) === Number(l.listPrice))) void bookPrice(i, l.productId, l.quantity); }} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Unit</Label>
                  <Input aria-label={`Line ${i + 1} unit`} list="quote-units" className="h-8 text-xs" maxLength={10} value={l.unit} onChange={(e) => update(i, { unit: e.target.value.toUpperCase() })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Rate (₹)</Label>
                  <Input aria-label={`Line ${i + 1} unit price`} type="number" min="0" step="0.01" className="h-8 text-xs" value={l.unitPrice} onChange={(e) => update(i, { unitPrice: e.target.value })} /></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">Discount</Label>
                  <div className="flex">
                    <Input aria-label={`Line ${i + 1} discount`} type="number" min="0" step="0.01" className="h-8 min-w-0 text-xs" value={l.discountValue} onChange={(e) => update(i, { discountValue: e.target.value })} />
                    <select aria-label={`Line ${i + 1} discount kind`} className="h-8 border border-l-0 border-input bg-surface-2 px-1 text-xs" value={l.discountKind} onChange={(e) => update(i, { discountKind: e.target.value as "pct" | "amount" })}>
                      <option value="pct">%</option><option value="amount">₹</option>
                    </select>
                  </div></div>
                <div className="space-y-0.5"><Label className="text-[10px] text-muted-foreground">GST</Label>
                  <select aria-label={`Line ${i + 1} GST rate`} className={select} value={l.gstRate} onChange={(e) => update(i, { gstRate: e.target.value })}>
                    {GST_RATES.map((r) => <option key={r} value={r}>{rateLabel(r)}</option>)}
                  </select></div>
                <div className="col-span-2 space-y-0.5 text-right sm:col-span-1"><Label className="text-[10px] text-muted-foreground">Taxable</Label>
                  <p className="h-8 pt-1.5 text-sm font-medium tabular-nums">{rupees(preview.perLine[i] / 100)}</p></div>
              </div>
              {!l.hsn && <p className="text-[11px] text-warning">Needs an HSN/SAC code before it can be sent.</p>}
              {(l.bookNote || l.listPrice) && (
                <p className="text-[11px] text-muted-foreground">
                  {l.bookNote ?? (l.listPrice ? `Book price ${rupees(l.listPrice)}` : "")}
                  {l.listPrice && Number(l.unitPrice) < Number(l.listPrice) && (
                    <span className="text-warning"> · {(100 - (Number(l.unitPrice) / Number(l.listPrice)) * 100).toFixed(1)}% below the book price ({rupees(l.listPrice)}): counts toward your discount limit.</span>
                  )}
                </p>
              )}
            </li>
          ))}
        </ol>
        <datalist id="quote-units">{UNITS.map((u) => <option key={u} value={u} />)}</datalist>
        <div className="flex flex-wrap items-end justify-end gap-3 border border-border bg-surface p-3">
          <div className="space-y-1">
            <Label htmlFor="q-disc" className="text-xs">Discount on the whole quote (₹, before tax)</Label>
            <Input id="q-disc" type="number" min="0" step="0.01" className="h-8 w-40 text-sm" value={quoteDiscount} onChange={(e) => setQuoteDiscount(e.target.value)} />
          </div>
          <dl className="grid grid-cols-[auto_auto] gap-x-4 text-sm tabular-nums">
            <dt className="text-muted-foreground">Taxable</dt><dd className="text-right">{rupees(preview.taxable / 100)}</dd>
            <dt className="text-muted-foreground">GST</dt><dd className="text-right">{rupees((preview.total - preview.taxable) / 100)}</dd>
            <dt className="font-semibold">Total</dt><dd className="text-right font-semibold">{rupees(preview.total / 100)}</dd>
          </dl>
        </div>
      </section>

      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <div className="space-y-1"><Label htmlFor="q-pay" className="text-xs">Payment terms</Label>
          <Textarea id="q-pay" rows={2} maxLength={5000} value={paymentTerms} onChange={(e) => setPaymentTerms(e.target.value)} placeholder="50% advance, balance on delivery" /></div>
        <div className="space-y-1"><Label htmlFor="q-del" className="text-xs">Delivery</Label>
          <Textarea id="q-del" rows={2} maxLength={5000} value={deliveryTerms} onChange={(e) => setDeliveryTerms(e.target.value)} placeholder="Within 7 working days of order" /></div>
        <div className="space-y-1 sm:col-span-2"><Label htmlFor="q-terms" className="text-xs">Terms and conditions</Label>
          <Textarea id="q-terms" rows={3} maxLength={5000} value={terms} onChange={(e) => setTerms(e.target.value)} /></div>
        <div className="space-y-1 sm:col-span-2"><Label htmlFor="q-notes" className="text-xs">Notes for the customer</Label>
          <Textarea id="q-notes" rows={2} maxLength={5000} value={notes} onChange={(e) => setNotes(e.target.value)} /></div>
      </section>

      {error && <p role="alert" className="border border-danger/40 bg-danger-muted px-3 py-2 text-sm text-danger">{error}</p>}
      {badLine >= 0 && <p className="text-xs text-danger">Line {badLine + 1}: give it a description, a quantity above 0 and a 4–8 digit HSN/SAC (or none).</p>}
      <div className="flex justify-end">
        <Button disabled={busy || lines.length === 0 || badLine >= 0} onClick={() => void save()}>{busy ? "Saving…" : "Save quote"}</Button>
      </div>
    </div>
  );
}
