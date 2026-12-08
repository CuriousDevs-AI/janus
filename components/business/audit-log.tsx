"use client";

import * as React from "react";
import { ChevronDown, ChevronRight, Download, Loader2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { PageHeader } from "@/components/shared/page-header";
import { FilterChips } from "@/components/shared/stat-tile";
import { SectionCard } from "@/components/settings/section-ui";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { formatDateTime, formatNumber } from "@/lib/format";

export type Area = "sign-in" | "sales" | "chats" | "money" | "people" | "hr" | "workflows" | "settings" | "support" | "operations" | "projects" | "it" | "privacy" | "other";
type Detail = { label: string; value: string };
type AuditEvent = { id: string; at: string; area: Area; what: string; action: string; who: string | null; whoId: string | null; ip: string | null; details: Detail[] };
type AuditPage = { events: AuditEvent[]; next: string | null };
type AuditSettings = { retentionYears: number; canChange: boolean };
type Person = { user_id: string; name: string; status?: string };

const areas: { value: Area | "all"; label: string }[] = [
  { value: "all", label: "Everything" },
  { value: "sign-in", label: "Sign-ins" },
  { value: "people", label: "People & access" },
  { value: "settings", label: "Business settings" },
  { value: "workflows", label: "Workflows" },
  { value: "sales", label: "Sales" },
  { value: "chats", label: "Customer chats" },
  { value: "money", label: "Money" },
  { value: "hr", label: "HR" },
  { value: "operations", label: "Operations & stock" },
  { value: "projects", label: "Projects" },
  { value: "support", label: "Support" },
  { value: "it", label: "IT" },
  { value: "privacy", label: "Privacy (DPDP)" },
  { value: "other", label: "Other" },
];
const areaLabel = (area: Area) => areas.find((item) => item.value === area)?.label ?? "Other";
const when = (iso: string) => formatDateTime(iso, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
const KEEP = [
  { value: "1", label: "1 year" },
  { value: "2", label: "2 years" },
  { value: "7", label: "7 years (recommended)" },
];

/**
 * Who changed what in this company, from its own audit trail, newest first. Business Management →
 * Audit Logs shows all of it. With `only`, the same log is shown inside another page, held to
 * those areas (People & Access → Access history: people and sign-ins), without the page header
 * or the retention setting.
 */
export function LiveAuditLog({ only }: { only?: Area[] } = {}) {
  // A link may open it on one area (/audit?area=settings, as the Workspaces page does).
  const asked = useSearchParams().get("area");
  const choices = only ? only.flatMap((value) => areas.filter((item) => item.value === value)) : areas;
  const first = choices.find((item) => item.value === asked)?.value ?? (only ? only[0] : "all");
  const [area, setArea] = React.useState<Area | "all">(first);
  const [person, setPerson] = React.useState("all");
  const [from, setFrom] = React.useState("");
  const [to, setTo] = React.useState("");
  // The cursors of the pages already read, so "Newer" goes back the way it came.
  const [before, setBefore] = React.useState<string[]>([]);
  const [open, setOpen] = React.useState<Set<string>>(new Set());
  const [downloading, setDownloading] = React.useState(false);

  const filters = new URLSearchParams();
  if (area !== "all") filters.set("area", area);
  if (person !== "all") filters.set("person", person);
  if (from) filters.set("from", from);
  if (to) filters.set("to", to);
  const backwards = Boolean(from && to && from > to);
  const cursor = before.at(-1);
  const pagePath = new URLSearchParams(filters);
  pagePath.set("limit", "50");
  if (cursor) pagePath.set("before", cursor);
  const page = useApi<AuditPage>(backwards ? null : `/audit/events?${pagePath.toString()}`);
  const people = useApi<Person[]>("/members/directory");
  const rows = page.data?.events ?? [];
  const failed = rows.filter((row) => row.action === "auth.login_failed").length;
  const filtered = (only ? false : area !== "all") || person !== "all" || Boolean(from || to);

  function change<T>(set: (value: T) => void) {
    return (value: T) => { set(value); setBefore([]); setOpen(new Set()); };
  }
  function toggle(id: string) {
    setOpen((current) => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }

  async function download() {
    setDownloading(true);
    try {
      const file = await api<{ filename: string; rows: number; truncated: boolean; csv: string }>(`/audit/export?${filters.toString()}`);
      const url = URL.createObjectURL(new Blob([`﻿${file.csv}`], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url; link.download = file.filename; link.click();
      URL.revokeObjectURL(url);
      toast.success(file.truncated ? `Downloaded the newest ${formatNumber(file.rows)} events. Narrow the dates for older ones.` : `Downloaded ${formatNumber(file.rows)} ${file.rows === 1 ? "event" : "events"}.`);
    } catch (error) { toast.error(message(error)); } finally { setDownloading(false); }
  }

  const downloadButton = <Button size="sm" variant="secondary" disabled={downloading || backwards} onClick={() => void download()}>{downloading ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}Download CSV</Button>;
  return <div className={only ? "flex flex-col" : "mx-auto flex max-w-[1200px] flex-col pb-10"}>
    {!only && <PageHeader
      title="Audit Logs"
      description="Who changed what in this company, newest first: sign-ins, people and access, business settings, workflows and every workspace. Page views and session refreshes are left out."
      actions={downloadButton}
    />}
    <div className={only ? "flex flex-col gap-4" : "flex flex-col gap-4 px-4 sm:px-6"}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <FilterChips<Area | "all"> label="Area" value={area} options={choices} onChange={change(setArea)} />
        {only && downloadButton}
      </div>
      <div className="grid gap-3 sm:grid-cols-[minmax(0,240px)_minmax(0,180px)_minmax(0,180px)_auto] sm:items-end">
        <label className="flex flex-col gap-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Person
          <Select value={person} onValueChange={change(setPerson)}>
            <SelectTrigger aria-label="Person"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Everyone</SelectItem>
              {(people.data ?? []).map((item) => <SelectItem key={item.user_id} value={item.user_id}>{item.name}{item.status && item.status !== "active" ? " (switched off)" : ""}</SelectItem>)}
            </SelectContent>
          </Select>
        </label>
        <label className="flex flex-col gap-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">From
          <Input type="date" value={from} max={to || undefined} onChange={(event) => change(setFrom)(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">To
          <Input type="date" value={to} min={from || undefined} onChange={(event) => change(setTo)(event.target.value)} />
        </label>
        {filtered && <Button size="sm" variant="ghost" onClick={() => { if (!only) setArea("all"); setPerson("all"); setFrom(""); setTo(""); setBefore([]); setOpen(new Set()); }}>Clear filters</Button>}
      </div>
      {backwards && <p role="alert" className="text-sm text-danger">The start date is after the end date.</p>}
      {failed > 0 && <p className="border border-warning/40 bg-warning/10 px-4 py-2.5 text-sm">{failed} failed sign-in{failed === 1 ? "" : "s"} on this page. If you do not recognise them, change your password and sign out other devices in My account.</p>}

      {backwards ? null : page.loading ? <p className="text-sm text-muted-foreground">Reading the audit trail…</p>
        : page.error ? <p role="alert" className="text-sm text-danger">{page.error}</p>
        : !rows.length ? <p className="border border-border bg-surface px-4 py-6 text-sm text-muted-foreground">{filtered ? "Nothing recorded matches these filters." : "Nothing recorded yet."}</p>
        : <ul className="divide-y divide-border border border-border bg-surface">
          {rows.map((row) => {
            const expanded = open.has(row.id);
            const hasMore = row.details.length > 0 || Boolean(row.ip);
            return <li key={row.id}>
              <button type="button" disabled={!hasMore} aria-expanded={hasMore ? expanded : undefined} onClick={() => toggle(row.id)} className="grid w-full grid-cols-[16px_1fr] gap-x-2 px-3 py-2.5 text-left text-sm hover:bg-surface-2 disabled:cursor-default disabled:hover:bg-transparent sm:grid-cols-[16px_170px_minmax(0,1fr)_minmax(0,2fr)_150px] sm:items-center">
                <span className="text-muted-foreground">{hasMore ? (expanded ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />) : null}</span>
                <span className="text-xs text-muted-foreground sm:order-none">{when(row.at)}</span>
                <span className="col-start-2 truncate font-medium sm:col-start-auto">{row.who ?? <span className="font-normal text-muted-foreground">Janus</span>}</span>
                <span className={`col-start-2 sm:col-start-auto ${row.action === "auth.login_failed" ? "text-warning" : ""}`}>{row.what}</span>
                <span className="col-start-2 text-xs text-muted-foreground sm:col-start-auto">{areaLabel(row.area)}</span>
              </button>
              {expanded && <dl className="grid gap-x-6 gap-y-2 border-t border-border bg-surface-2 px-3 py-3 pl-9 text-xs sm:grid-cols-3">
                {row.details.map((item, index) => <div key={`${item.label}-${index}`} className="min-w-0"><dt className="text-muted-foreground">{item.label}</dt><dd className="mt-0.5 break-words text-foreground">{item.value}</dd></div>)}
                {row.ip && <div><dt className="text-muted-foreground">From address</dt><dd className="mt-0.5 font-mono text-foreground">{row.ip}</dd></div>}
                <div className="min-w-0"><dt className="text-muted-foreground">Recorded as</dt><dd className="mt-0.5 break-all font-mono text-muted-foreground">{row.action}</dd></div>
              </dl>}
            </li>;
          })}
        </ul>}

      <div className="flex gap-2">
        {before.length > 0 && <Button size="sm" variant="secondary" onClick={() => { setBefore((list) => list.slice(0, -1)); setOpen(new Set()); }}>Newer</Button>}
        {page.data?.next && <Button size="sm" variant="secondary" onClick={() => { const next = page.data?.next; if (next) setBefore((list) => [...list, next]); setOpen(new Set()); }}>Older</Button>}
      </div>

      {!only && <AuditRetention />}
    </div>
  </div>;
}

/** How long the company keeps its audit trail. The Owner chooses; everyone else sees the choice. */
function AuditRetention() {
  const settings = useApi<AuditSettings>("/audit/settings");
  const [pending, setPending] = React.useState<number | null>(null);
  const [saving, setSaving] = React.useState(false);
  const current = settings.data?.retentionYears;

  async function save(years: number) {
    setSaving(true);
    try {
      const saved = await api<AuditSettings & { removed: number }>("/audit/settings", { method: "PUT", body: JSON.stringify({ retentionYears: years }) });
      toast.success(saved.removed ? `Kept for ${years} ${years === 1 ? "year" : "years"}. ${formatNumber(saved.removed)} older ${saved.removed === 1 ? "event was" : "events were"} removed.` : `The audit log is now kept for ${years} ${years === 1 ? "year" : "years"}.`);
      setPending(null);
      settings.reload();
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  return <SectionCard title="How long the audit log is kept" description="Events older than this are removed every day and cannot be brought back. Seven years matches what Indian tax and company law expect a business to keep.">
    {settings.loading ? <p className="text-sm text-muted-foreground">Loading…</p>
      : settings.error || current === undefined ? <p className="text-sm text-muted-foreground">{settings.error ?? "The setting could not be read."}</p>
      : settings.data?.canChange ? <div className="flex flex-wrap items-center gap-3">
        <Select value={String(current)} onValueChange={(value) => { const years = Number(value); if (years < current) setPending(years); else void save(years); }}>
          <SelectTrigger className="w-56" aria-label="Keep the audit log for"><SelectValue /></SelectTrigger>
          <SelectContent>{KEEP.map((item) => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}</SelectContent>
        </Select>
        {saving && <Loader2 className="size-4 animate-spin text-muted-foreground" />}
      </div>
      : <p className="text-sm">Kept for <span className="font-medium">{current} {current === 1 ? "year" : "years"}</span>. Only the Owner can change this.</p>}

    <Dialog open={pending !== null} onOpenChange={(value) => !value && setPending(null)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Keep the audit log for {pending} {pending === 1 ? "year" : "years"}?</DialogTitle>
          <DialogDescription>Every event older than {pending} {pending === 1 ? "year" : "years"} is removed now, and each day from now on. Removed events cannot be brought back. Download a CSV first if you may need them.</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="secondary" onClick={() => setPending(null)}>Cancel</Button>
          <Button variant="destructive" disabled={saving} onClick={() => pending !== null && void save(pending)}>{saving ? "Removing…" : "Remove older events"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </SectionCard>;
}
