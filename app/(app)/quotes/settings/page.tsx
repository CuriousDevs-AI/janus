"use client";

import Link from "next/link";
import { useState } from "react";
import { ArrowLeft, ArrowRight, Package } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { QuoteSettings } from "@/lib/api/quotes-types";
import { PageHeader } from "@/components/shared/page-header";
import { PRODUCTS_HREF, useCanEditCatalogue } from "@/components/crm/catalogue-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";

type Form = Omit<QuoteSettings, "bankAccountMasked" | "nextNumber" | "canEdit" | "approvalAbovePct"> & { approvalAbovePct: string };

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <Label htmlFor={id} className="text-xs">{label}</Label>
      {children}
      {hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}
    </div>
  );
}

function SettingsForm({ initial, onSaved }: { initial: QuoteSettings; onSaved: (s: QuoteSettings) => void }) {
  const { canEdit, approvalAbovePct } = initial;
  const [f, setF] = useState<Form>(() => {
    const rest: Partial<QuoteSettings> = { ...initial };
    delete rest.bankAccountMasked;
    delete rest.nextNumber;
    delete rest.canEdit;
    return { ...(rest as Form), approvalAbovePct: approvalAbovePct ? String(Number(approvalAbovePct)) : "" };
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const text = (k: keyof Form, extra: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <Input id={`s-${k}`} className="h-8 text-sm" disabled={!canEdit} value={String(f[k] ?? "")} onChange={(e) => set(k, e.target.value as never)} {...extra} />
  );

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const saved = await api<QuoteSettings>("/quotes/settings", {
        method: "PUT",
        body: JSON.stringify({ ...f, approvalAbovePct: f.approvalAbovePct.trim() === "" ? null : f.approvalAbovePct, defaultValidityDays: Number(f.defaultValidityDays), remindDaysBefore: Number(f.remindDaysBefore) }),
      });
      toast.success("Quote settings saved");
      onSaved(saved);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      {!canEdit && <p className="border border-border bg-surface-2 px-3 py-2 text-sm">Only people who manage company settings can change these.</p>}
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-3">
        <h2 className="text-sm font-semibold sm:col-span-3">Numbering and validity</h2>
        <Field id="s-prefix" label="Prefix">{text("prefix", { maxLength: 10 })}</Field>
        <div className="flex items-center gap-2 pt-5"><Switch id="s-fy" disabled={!canEdit} checked={f.fySeries} onCheckedChange={(v) => set("fySeries", v)} /><Label htmlFor="s-fy" className="text-xs">New series each financial year</Label></div>
        <Field id="s-defaultValidityDays" label="Valid for (days)">{text("defaultValidityDays", { type: "number", min: 1, max: 365 })}</Field>
        <p className="text-xs text-muted-foreground sm:col-span-3">Next number: {initial.nextNumber}</p>
      </section>
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <h2 className="text-sm font-semibold sm:col-span-2">Discount approval</h2>
        <Field id="s-approvalAbovePct" label="Discounts above this need approval (%)" hint="Leave empty for no approval. Many teams use 10. Someone with quote approval rights, never the quote's owner, approves.">{text("approvalAbovePct", { type: "number", min: 0, max: 99.99, step: "0.01", placeholder: "No approval" })}</Field>
      </section>
      <section className="grid gap-3 border border-border bg-surface p-4">
        <h2 className="text-sm font-semibold">Default terms on new quotes</h2>
        <Field id="s-pay" label="Payment terms"><Textarea id="s-pay" rows={2} disabled={!canEdit} value={f.defaultPaymentTerms} onChange={(e) => set("defaultPaymentTerms", e.target.value)} /></Field>
        <Field id="s-del" label="Delivery"><Textarea id="s-del" rows={2} disabled={!canEdit} value={f.defaultDeliveryTerms} onChange={(e) => set("defaultDeliveryTerms", e.target.value)} /></Field>
        <Field id="s-terms" label="Terms and conditions"><Textarea id="s-terms" rows={4} disabled={!canEdit} value={f.defaultTerms} onChange={(e) => set("defaultTerms", e.target.value)} /></Field>
      </section>
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <h2 className="text-sm font-semibold sm:col-span-2">Bank and UPI for advances</h2>
        <p className="text-xs text-muted-foreground sm:col-span-2">Printed on the quote only when an account number or UPI ID is filled in. Nothing is filled in for you.</p>
        <Field id="s-bankName" label="Bank">{text("bankName")}</Field>
        <Field id="s-bankAccountName" label="Account name">{text("bankAccountName")}</Field>
        <Field id="s-bankAccountNumber" label="Account number" hint={canEdit ? undefined : initial.bankAccountMasked}>{text("bankAccountNumber", { inputMode: "numeric", maxLength: 18 })}</Field>
        <Field id="s-bankIfsc" label="IFSC">{text("bankIfsc", { maxLength: 11, onChange: (e) => set("bankIfsc", e.target.value.toUpperCase()) })}</Field>
        <Field id="s-bankBranch" label="Branch">{text("bankBranch")}</Field>
        <Field id="s-upiId" label="UPI ID">{text("upiId", { placeholder: "name@bank" })}</Field>
      </section>
      <section className="grid gap-3 border border-border bg-surface p-4 sm:grid-cols-2">
        <h2 className="text-sm font-semibold sm:col-span-2">Signatory and reminders</h2>
        <Field id="s-signatoryName" label="Authorised signatory">{text("signatoryName")}</Field>
        <Field id="s-signatoryTitle" label="Designation">{text("signatoryTitle")}</Field>
        <div className="flex items-center gap-2"><Switch id="s-rem" disabled={!canEdit} checked={f.remindersOn} onCheckedChange={(v) => set("remindersOn", v)} /><Label htmlFor="s-rem" className="text-xs">Remind customers before a quote expires</Label></div>
        <Field id="s-remindDaysBefore" label="Days before expiry">{text("remindDaysBefore", { type: "number", min: 1, max: 30 })}</Field>
      </section>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      {canEdit && <div className="flex justify-end"><Button disabled={busy} onClick={() => void save()}>{busy ? "Saving…" : "Save settings"}</Button></div>}
    </div>
  );
}

interface ProductSummary { total: number; active: number; missingHsn: number }

/** The product catalogue quotes and deals pick from: where to manage it, and how it stands. */
function ProductsAndPrices() {
  const summary = useApi<ProductSummary>("/products/summary");
  const canEdit = useCanEditCatalogue();
  const s = summary.data;
  return (
    <section className="mb-4 flex flex-col gap-3 border border-border bg-surface p-4 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0 space-y-1">
        <h2 className="flex items-center gap-1.5 text-sm font-semibold"><Package className="size-4" /> Products &amp; prices</h2>
        <p className="text-xs text-muted-foreground">
          The catalogue quotes and deals pick lines from: name, price, unit, HSN/SAC and GST rate.
          {s && (s.total === 0
            ? " No products yet, so every line is typed in."
            : ` ${s.active} active of ${s.total}${s.missingHsn > 0 ? `; ${s.missingHsn} without HSN/SAC` : ""}.`)}
        </p>
        {!canEdit && <p className="text-xs text-muted-foreground">Only people who run settings or approve discounts change products and prices.</p>}
      </div>
      <Button size="sm" variant={s?.total === 0 && canEdit ? "default" : "secondary"} asChild className="shrink-0">
        <Link href={PRODUCTS_HREF}>{canEdit ? (s?.total === 0 ? "Add products" : "Manage products") : "View products"} <ArrowRight className="size-3.5" /></Link>
      </Button>
    </section>
  );
}

export default function QuoteSettingsPage() {
  const settings = useApi<QuoteSettings>("/quotes/settings");
  const [saved, setSaved] = useState<QuoteSettings | null>(null);
  const data = saved ?? settings.data;
  return (
    <div className="mx-auto w-full max-w-3xl pb-10">
      <div className="px-4 pt-4 sm:px-6"><Link href="/quotes" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" /> Quotes</Link></div>
      <PageHeader title="Quote settings" description="Products and prices, numbering, approval, default terms, bank details and reminders for every quote." className="px-4 sm:px-6" />
      <div className="px-4 sm:px-6">
        <ProductsAndPrices />
        {settings.error && !data && <p role="alert" className="text-sm text-danger">{settings.error}</p>}
        {!data && !settings.error && <p className="text-sm text-muted-foreground" role="status">Loading…</p>}
        {data && <SettingsForm key={data.nextNumber + JSON.stringify(data)} initial={data} onSaved={setSaved} />}
      </div>
    </div>
  );
}
