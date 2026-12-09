"use client";

import Link from "next/link";
import { use, useState } from "react";
import { ArrowLeft, Building2, Mail, Phone, Pencil } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { MetricCard } from "@/components/shared/metric-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { formatCurrencyINR, formatRelativeTime } from "@/lib/utils";
import { BillingFields, billingChanges, billingErrors, billingForm, type BillingForm } from "@/components/crm/billing-fields";
import { formatPhone } from "@/lib/phone";

interface Company {
  id: string;
  name: string;
  gstin: string | null;
  placeOfSupply: string | null;
  paymentTerms: string | null;
  creditLimit: number | null;
  industry: string;
  website: string;
  ownerName: string | null;
  contacts: number;
  openDeals: number;
  openValue: string;
  wonValue: string;
  lastActivityAt: string | null;
  people: { id: string; name: string; phone: string | null; email: string | null }[];
}

/** One company customer: who buys for it, what is open and won, and its billing details. */
export default function CompanyPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const session = useSession();
  const company = useApi<Company>(`/accounts/${encodeURIComponent(id)}`);
  const [editing, setEditing] = useState(false);
  const c = company.data;

  if (!c) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-sm">
        {company.error ? <p role="alert" className="text-danger">{company.error}</p> : <p className="text-muted-foreground">Loading company…</p>}
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-auto">
      <div className="border-b border-border px-4 py-4 md:px-6">
        <Link href="/customers/companies" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-3.5" /> Companies
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 text-xl font-semibold">
              <Building2 className="size-5 text-muted-foreground" /> {c.name}
            </h1>
            <p className="mt-1 text-xs text-muted-foreground">
              {[c.gstin && `GSTIN ${c.gstin}`, c.placeOfSupply, c.industry, c.ownerName && `Owner ${c.ownerName}`].filter(Boolean).join(" · ") || "No billing details yet"}
            </p>
          </div>
          {can(session, "leads:write") && (
            <Button size="sm" variant="secondary" className="gap-1.5" onClick={() => setEditing(true)}>
              <Pencil className="size-3.5" /> Edit details
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 px-4 py-4 md:grid-cols-4 md:px-6">
        <MetricCard label="People" value={String(c.contacts)} />
        <MetricCard label="Open deals" value={String(c.openDeals)} />
        <MetricCard label="Open value" value={formatCurrencyINR(Number(c.openValue))} />
        <MetricCard label="Won" value={formatCurrencyINR(Number(c.wonValue))} />
      </div>

      <section className="mx-4 mb-4 border border-border bg-surface md:mx-6">
        <h2 className="border-b border-border px-4 py-2.5 text-xs font-semibold">People at {c.name}</h2>
        <ul className="divide-y divide-border">
          {c.people.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-sm">
              <Link href={`/customers/${p.id}`} className="font-medium hover:underline">{p.name || "Unnamed"}</Link>
              <span className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                {p.phone && <a href={`tel:${p.phone}`} className="inline-flex items-center gap-1 hover:text-foreground"><Phone className="size-3" />{formatPhone(p.phone)}</a>}
                {p.email && <a href={`mailto:${p.email}`} className="inline-flex items-center gap-1 hover:text-foreground"><Mail className="size-3" />{p.email}</a>}
              </span>
            </li>
          ))}
        </ul>
      </section>

      <section className="mx-4 mb-6 grid gap-x-6 gap-y-2 border border-border bg-surface p-4 text-xs sm:grid-cols-2 md:mx-6">
        <Detail label="Payment terms" value={c.paymentTerms ?? "—"} />
        <Detail label="Credit limit" value={c.creditLimit != null ? formatCurrencyINR(c.creditLimit) : "—"} />
        <Detail label="GSTIN" value={c.gstin ?? "—"} />
        <Detail label="Place of supply" value={c.placeOfSupply ?? "—"} />
        <Detail label="Website" value={c.website || "—"} />
        <Detail label="Last activity" value={c.lastActivityAt ? formatRelativeTime(c.lastActivityAt) : "—"} />
      </section>

      {editing && <EditCompany company={c} onClose={() => setEditing(false)} onSaved={() => company.reload()} />}
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-right font-medium">{value}</span>
    </div>
  );
}

function EditCompany({ company, onClose, onSaved }: { company: Company; onClose: () => void; onSaved: () => void }) {
  const [form, setForm] = useState({
    name: company.name,
    industry: company.industry,
    website: company.website,
  });
  // The company's one GST profile, used by every person in it; only what changed is sent.
  const [billingBefore] = useState<BillingForm>(() => billingForm(company));
  const [billing, setBilling] = useState<BillingForm>(billingBefore);
  const changed = billingChanges(billingBefore, billing);
  const problems = billingErrors(billing);
  const blocked = Object.keys(changed).some((key) => problems[key as keyof BillingForm]);
  const [busy, setBusy] = useState(false);
  const field = (key: keyof typeof form, label: string, placeholder = "") => (
    <div className="space-y-1">
      <Label htmlFor={`co-${key}`}>{label}</Label>
      <Input id={`co-${key}`} value={form[key]} placeholder={placeholder} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </div>
  );

  async function save() {
    setBusy(true);
    try {
      await api(`/accounts/${company.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: form.name.trim(),
          ...changed,
          industry: form.industry,
          website: form.website,
        }),
      });
      toast.success("Company saved");
      onSaved();
      onClose();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader><DialogTitle>Company details</DialogTitle></DialogHeader>
        <div className="grid gap-3 sm:grid-cols-2">
          {field("name", "Name")}
          {field("industry", "Industry")}
          {field("website", "Website")}
        </div>
        <div className="border-t border-border pt-3">
          <p className="mb-3 text-xs text-muted-foreground">Billing and GST for everyone at this company. Quotes for any of its people use these.</p>
          <BillingFields idPrefix="co" value={billing} onChange={setBilling} errors={problems} />
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || blocked || !form.name.trim()} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
