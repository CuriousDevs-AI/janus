"use client";

import * as React from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SectionCard, FieldRow } from "@/components/settings/section-ui";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";

interface OrgProfile {
  id: string;
  name: string;
  displayName: string;
  legalName: string;
  logoUrl: string;
  website: string;
  industry: string;
  companySize: string;
  country: string;
  address: string;
  timezone: string;
  defaultLanguage: string;
  dateFormat: string;
  currency: string;
  fiscalYearStart: string;
  contactEmail: string;
  contactPhone: string;
  businessModel: string;
  businessHours: { start: string; end: string };
  defaultChannel: string;
}

const timezones = [
  { value: "Asia/Kolkata", label: "Asia/Kolkata (IST)" },
  { value: "America/New_York", label: "America/New York (ET)" },
  { value: "Europe/London", label: "Europe/London (GMT)" },
  { value: "Asia/Singapore", label: "Asia/Singapore (SGT)" },
  { value: "Australia/Sydney", label: "Australia/Sydney (AEST)" },
  { value: "UTC", label: "UTC" },
];

const dateFormats = [
  { value: "DD/MM/YYYY", label: "DD/MM/YYYY" },
  { value: "MM/DD/YYYY", label: "MM/DD/YYYY" },
  { value: "YYYY-MM-DD", label: "YYYY-MM-DD" },
];

const currencies = [
  { value: "INR", label: "INR (₹)" },
  { value: "USD", label: "USD ($)" },
  { value: "EUR", label: "EUR (€)" },
  { value: "GBP", label: "GBP (£)" },
];

const fiscalStarts = [
  { value: "01-01", label: "January (Jan–Dec)" },
  { value: "04-01", label: "April (Apr–Mar)" },
  { value: "07-01", label: "July (Jul–Jun)" },
  { value: "10-01", label: "October (Oct–Sep)" },
];

const companySizes = [
  { value: "", label: "Not set" },
  { value: "1-10", label: "1–10" },
  { value: "11-50", label: "11–50" },
  { value: "51-200", label: "51–200" },
  { value: "201-500", label: "201–500" },
  { value: "501-1000", label: "501–1,000" },
  { value: "1001-5000", label: "1,001–5,000" },
  { value: "5001+", label: "5,001+" },
];

const defaultChannels = [
  { value: "whatsapp", label: "WhatsApp" },
  { value: "email", label: "Email" },
  { value: "call", label: "Phone call" },
  { value: "website_chat", label: "Website chat" },
];

export function OrgProfileSection() {
  const live = useApi<OrgProfile>("/organization/profile");
  if (live.loading) return <SectionCard><div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Loading organization profile…</div></SectionCard>;
  if (live.error || !live.data) return <SectionCard title="Organization profile"><p className="text-sm text-muted-foreground">{live.error ?? "Could not load the profile."}</p></SectionCard>;
  return <OrgProfileForm initial={live.data} onSaved={live.reload} />;
}

function OrgProfileForm({ initial, onSaved }: { initial: OrgProfile; onSaved: () => void }) {
  const [form, setForm] = React.useState({ ...initial });
  const [saving, setSaving] = React.useState(false);

  function set<K extends keyof OrgProfile>(key: K, value: OrgProfile[K]) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  const dirty = JSON.stringify(form) !== JSON.stringify(initial);

  async function save() {
    setSaving(true);
    try {
      const patch: Record<string, unknown> = {};
      for (const key of Object.keys(form) as (keyof OrgProfile)[]) {
        if (key === "id") continue;
        if (JSON.stringify(form[key]) !== JSON.stringify(initial[key])) {
          patch[key] = form[key];
        }
      }
      await api("/organization/profile", { method: "PATCH", body: JSON.stringify(patch) });
      toast.success("Organization profile saved");
      onSaved();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setSaving(false);
    }
  }

  const tzOptions = timezones.some((t) => t.value === form.timezone) ? timezones : [{ value: form.timezone, label: form.timezone }, ...timezones];

  return (
    <div className="flex flex-col gap-5">
      <SectionCard title="Organization identity" description="How the company appears to its team and on documents.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FieldRow label="Company name">
            <Input value={form.name} onChange={(e) => set("name", e.target.value)} />
          </FieldRow>
          <FieldRow label="Display name">
            <Input value={form.displayName} onChange={(e) => set("displayName", e.target.value)} placeholder="Short name for the sidebar" />
          </FieldRow>
          <FieldRow label="Legal name">
            <Input value={form.legalName} onChange={(e) => set("legalName", e.target.value)} placeholder="As on legal documents" />
          </FieldRow>
          <FieldRow label="Website">
            <Input value={form.website} onChange={(e) => set("website", e.target.value)} placeholder="https://example.com" />
          </FieldRow>
          <FieldRow label="Industry">
            <Input value={form.industry} onChange={(e) => set("industry", e.target.value)} placeholder="e.g. Technology, Manufacturing" />
          </FieldRow>
          <FieldRow label="Company size">
            <Select value={form.companySize} onValueChange={(v) => set("companySize", v)}>
              <SelectTrigger><SelectValue placeholder="Select size" /></SelectTrigger>
              <SelectContent>{companySizes.map((s) => <SelectItem key={s.value} value={s.value}>{s.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
        </div>
      </SectionCard>

      <SectionCard title="Contact & address" description="The company's own contact details.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FieldRow label="Contact email">
            <Input type="email" value={form.contactEmail} onChange={(e) => set("contactEmail", e.target.value)} placeholder="admin@company.com" />
          </FieldRow>
          <FieldRow label="Contact phone">
            <Input value={form.contactPhone} onChange={(e) => set("contactPhone", e.target.value)} placeholder="+91 98765 43210" />
          </FieldRow>
          <FieldRow label="Country">
            <Input value={form.country} onChange={(e) => set("country", e.target.value)} />
          </FieldRow>
          <div className="sm:col-span-2">
            <FieldRow label="Address">
              <Input value={form.address} onChange={(e) => set("address", e.target.value)} placeholder="Registered or office address" />
            </FieldRow>
          </div>
        </div>
      </SectionCard>

      <SectionCard title="Regional & preferences" description="Timezone, formats and defaults for the company.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FieldRow label="Timezone">
            <Select value={form.timezone} onValueChange={(v) => set("timezone", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{tzOptions.map((t) => <SelectItem key={t.value} value={t.value}>{t.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Date format">
            <Select value={form.dateFormat} onValueChange={(v) => set("dateFormat", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{dateFormats.map((f) => <SelectItem key={f.value} value={f.value}>{f.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Currency">
            <Select value={form.currency} onValueChange={(v) => set("currency", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{currencies.map((c) => <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Language">
            <Select value={form.defaultLanguage} onValueChange={(v) => set("defaultLanguage", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="en">English</SelectItem>
                <SelectItem value="hi">Hindi</SelectItem>
              </SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Financial year starts">
            <Select value={form.fiscalYearStart} onValueChange={(v) => set("fiscalYearStart", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{fiscalStarts.map((f) => <SelectItem key={f.value} value={f.value}>{f.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Default channel">
            <Select value={form.defaultChannel} onValueChange={(v) => set("defaultChannel", v)}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{defaultChannels.map((c) => <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>)}</SelectContent>
            </Select>
          </FieldRow>
        </div>
        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FieldRow label="Business hours — opens at">
            <Input type="time" value={form.businessHours.start} onChange={(e) => set("businessHours", { ...form.businessHours, start: e.target.value })} />
          </FieldRow>
          <FieldRow label="Business hours — closes at">
            <Input type="time" value={form.businessHours.end} onChange={(e) => set("businessHours", { ...form.businessHours, end: e.target.value })} />
          </FieldRow>
        </div>
      </SectionCard>

      <div className="flex justify-end gap-3">
        {dirty && <Button variant="secondary" onClick={() => setForm({ ...initial })}>Discard changes</Button>}
        <Button disabled={!dirty || saving} onClick={save}>
          {saving ? <><Loader2 className="size-3.5 animate-spin" />Saving…</> : "Save profile"}
        </Button>
      </div>
    </div>
  );
}
