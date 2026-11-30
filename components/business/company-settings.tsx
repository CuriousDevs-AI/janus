"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Download, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useAllRows } from "@/lib/api/use-all-rows";
import { useSession } from "@/components/auth/session-provider";
import { roleLabel } from "@/lib/access";
import { can } from "@/lib/permissions";
import { formatDate } from "@/lib/format";

type Member = { id: string; name: string; email: string; role: string; status: string; extra_permissions?: string[] };
type Invitation = { id: string; email: string; role: string; expires_at: string };
type RoleRow = { id: string; name: string; permissions: string[] };

/** Holding either of these lets someone change the company's people, access or settings. */
const POWERFUL = ["members:manage", "roles:manage", "settings:manage", "workspaces:manage"];

/**
 * Who can get into the business, from its real member list (every page of it): who can change
 * people, access or settings (read from each role's permissions, custom roles included),
 * invitations still open, and anyone switched off. The usual check after someone leaves.
 */
export function LiveAccessReview() {
  const session = useSession();
  // The member list needs members:manage on the server; this tab is also open to settings:manage.
  if (!can(session, "members:manage")) return <div className="flex flex-col gap-3">
    <p className="text-sm text-muted-foreground">Seeing who can get in needs the People &amp; Access permission, which your role does not include.</p>
    <SecurityLinks />
  </div>;
  return <AccessReview />;
}

function SecurityLinks() {
  return <div className="flex flex-wrap gap-2 border-t border-border pt-3">
    <Button size="sm" asChild><Link href="/settings?tab=team&workspace=business">Manage people &amp; access<ArrowRight className="size-3.5" /></Link></Button>
    <Button size="sm" variant="outline" asChild><Link href="/business/security?workspace=business">Two-step sign-in, idle sign-out and signed-in devices</Link></Button>
    <Button size="sm" variant="ghost" asChild><Link href="/account?tab=security&workspace=business">Your own password</Link></Button>
  </div>;
}

function AccessReview() {
  const members = useAllRows<Member>("/members");
  const invitations = useAllRows<Invitation>("/invitations");
  const roles = useApi<RoleRow[]>("/roles");
  if (members.loading) return <p className="text-sm text-muted-foreground">Loading who has access…</p>;
  if (members.error) return <p className="text-sm text-muted-foreground">{members.error}</p>;
  const powerOf = new Map((roles.data ?? []).map((role) => [role.name, role.permissions.some((permission) => POWERFUL.includes(permission))]));
  const powerful = (item: Member) => item.role === "owner" || powerOf.get(item.role) === true;
  const label = (role: string) => roleLabel(role);
  const active = (members.data ?? []).filter((item) => item.status === "active");
  const disabled = (members.data ?? []).filter((item) => item.status !== "active");
  const admins = active.filter(powerful);
  const extra = active.filter((item) => !powerful(item) && item.extra_permissions?.length);
  const open = invitations.data ?? [];
  const owners = admins.filter((item) => item.role === "owner").length;
  return <div className="flex flex-col gap-4">
    <div className="grid gap-3 sm:grid-cols-3">
      <div className="border border-border bg-surface-2 p-3"><p className="text-[11px] text-muted-foreground">People with access</p><p className="mt-1 text-xl font-semibold">{active.length}</p></div>
      <div className="border border-border bg-surface-2 p-3"><p className="text-[11px] text-muted-foreground">Can change people, access or settings</p><p className="mt-1 text-xl font-semibold">{roles.loading ? "—" : admins.length}</p></div>
      <div className="border border-border bg-surface-2 p-3"><p className="text-[11px] text-muted-foreground">Invitations not yet accepted</p><p className="mt-1 text-xl font-semibold">{invitations.error ? "—" : open.length}</p></div>
    </div>
    {owners === 1 && <p className="text-xs text-muted-foreground">There is one Owner. If they lose access to their email, nobody can change the plan or add another Owner. Consider making a trusted partner an Owner too.</p>}
    <div>
      <p className="text-sm font-medium">Who can change people, access or settings</p>
      <ul className="mt-1 divide-y divide-border">{admins.map((item) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm"><span className="min-w-0"><span className="font-medium">{item.name}</span> <span className="text-muted-foreground">· {item.email}</span></span><Badge variant={item.role === "owner" ? "accent" : "neutral"}>{label(item.role)}</Badge></li>)}</ul>
    </div>
    {extra.length > 0 && <p className="text-sm text-muted-foreground">{extra.length} {extra.length === 1 ? "person has" : "people have"} workspace access on top of their role: {extra.map((item) => item.name).join(", ")}.</p>}
    {open.length > 0 && <div>
      <p className="text-sm font-medium">Invitations still open</p>
      <ul className="mt-1 divide-y divide-border">{open.map((item) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm"><span>{item.email} <span className="text-muted-foreground">· {label(item.role)}</span></span><span className="text-xs text-muted-foreground">Expires {formatDate(item.expires_at, { day: "numeric", month: "short" })}</span></li>)}</ul>
      <p className="text-xs text-muted-foreground">Cancel any you no longer mean to send: whoever holds the link can join.</p>
    </div>}
    {disabled.length > 0 && <p className="text-sm text-muted-foreground">Switched off, cannot sign in: {disabled.map((item) => item.name).join(", ")}.</p>}
    <SecurityLinks />
  </div>;
}

const exported = [
  ["Sales", "Leads, customers, deals and calls"],
  ["Finance", "Invoices, payments, credit notes, bills, bank lines, budgets, payroll postings"],
  ["People", "Employees, leave, attendance and the rest of HR, and payslips"],
  ["Stock", "Items, batches, movements, purchase orders, dispatches, returns, transfers"],
  ["Projects", "Projects, milestones, tasks, timesheets, change requests"],
  ["Support", "Tickets and WhatsApp conversations"],
  ["Company", "Registration, filings, document details, rules, members and their roles"],
];

/**
 * The Owner's copy of everything the business keeps in Janus: one ZIP of spreadsheets, for an
 * accountant, an audit, a backup of their own, or moving to another system.
 */
export function LiveDataExport() {
  const session = useSession();
  // The server makes the whole-business export for the Owner alone (admins are refused).
  const owner = (session.tenant.role ?? "").toLowerCase() === "owner";
  return <div className="flex flex-col gap-4">
    <ul className="grid gap-2 sm:grid-cols-2">{exported.map(([title, text]) => <li key={title} className="border border-border bg-surface-2 p-3"><p className="text-sm font-medium">{title}</p><p className="mt-0.5 text-xs text-muted-foreground">{text}</p></li>)}</ul>
    <p className="text-xs text-muted-foreground">One ZIP of spreadsheets (CSV) that open in Excel or Google Sheets, with a note explaining each folder. Left out on purpose: passwords, sign-in and API keys, encrypted bank account numbers, uploaded document files, and the team&apos;s chat messages.</p>
    <div className="border-t border-border pt-3">
      {owner ? <ExportPanel /> : <p className="text-sm text-muted-foreground">Only the business&apos;s Owner can export all of its records.</p>}
    </div>
    <p className="text-[11px] text-muted-foreground">Asking for an export and every download are recorded in the audit log with who did it. The file is kept for 7 days, then deleted. Keep your copy somewhere safe: it holds customer, salary and bank details.</p>
  </div>;
}

type ExportRow = {
  id: string; status: "queued" | "running" | "ready" | "failed" | "expired"; file_name: string; file_bytes: number;
  rows_done: number; tables_done: number; tables_total: number; downloads: number; error: string | null;
  created_at: string; finished_at: string | null; expires_at: string | null;
};

function size(bytes: number) {
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

const when = (value: string) => new Date(value).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

/** Start an export, watch the worker make it, then download it (made in the background, so a big company never times out). */
function ExportPanel() {
  const exports = useApi<ExportRow[]>("/business/exports");
  const { reload } = exports;
  const [starting, setStarting] = React.useState(false);
  const latest = exports.data?.[0];
  const working = latest?.status === "queued" || latest?.status === "running";
  React.useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(reload, 3000);
    return () => window.clearInterval(timer);
  }, [working, reload]);
  async function start() {
    setStarting(true);
    try {
      await api("/business/exports", { method: "POST" });
      toast.success("Making your export. You can leave this page; it carries on.");
      reload();
    } catch (error) { toast.error(message(error)); reload(); } finally { setStarting(false); }
  }
  async function download(row: ExportRow) {
    try {
      // Checks the export is still there (and renews the sign-in if it lapsed) before the browser downloads it.
      const fresh = (await api<ExportRow[]>("/business/exports")).find((item) => item.id === row.id);
      if (fresh?.status !== "ready") { toast.error("This export is no longer available. Start a new one."); reload(); return; }
      const link = document.createElement("a");
      link.href = `/api/backend/business/exports/${row.id}/file`;
      link.download = row.file_name;
      link.click();
      toast.success("Your records are downloading.");
      window.setTimeout(reload, 1500);
    } catch (error) { toast.error(message(error)); }
  }
  if (exports.loading) return <p className="text-sm text-muted-foreground">Loading your exports…</p>;
  if (exports.error) return <p className="text-sm text-muted-foreground">{exports.error}</p>;
  const ready = (exports.data ?? []).filter((item) => item.status === "ready");
  const percent = latest && latest.tables_total > 0 ? Math.round((latest.tables_done / latest.tables_total) * 100) : 0;
  return <div className="flex flex-col gap-3">
    {working && latest ? <div className="flex flex-col gap-2 border border-border bg-surface-2 p-3">
      <p className="flex items-center gap-2 text-sm font-medium"><Loader2 className="size-3.5 animate-spin" />{latest.status === "queued" ? "Waiting to start…" : `Making your export: ${percent}%`}</p>
      <Progress value={percent} />
      <p className="text-xs text-muted-foreground">{latest.rows_done.toLocaleString("en-IN")} records so far. A large business can take several minutes; you can leave this page and come back.</p>
    </div> : <div className="flex flex-wrap items-center gap-3">
      <Button disabled={starting} onClick={() => void start()}>{starting ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}{starting ? "Starting…" : "Export all records"}</Button>
      {latest?.status === "failed" && <span className="text-xs text-destructive">The last export did not finish: {latest.error ?? "something went wrong"}. Start it again.</span>}
    </div>}
    {ready.length > 0 && <ul className="divide-y divide-border border border-border">{ready.map((item) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
      <span className="min-w-0"><span className="block truncate font-medium">{item.file_name}</span><span className="text-xs text-muted-foreground">{size(item.file_bytes)} · {item.rows_done.toLocaleString("en-IN")} records · made {when(item.finished_at ?? item.created_at)}{item.expires_at ? ` · deleted ${when(item.expires_at)}` : ""}{item.downloads ? ` · downloaded ${item.downloads}×` : ""}</span></span>
      <Button size="sm" variant="outline" onClick={() => void download(item)}><Download className="size-3.5" />Download</Button>
    </li>)}</ul>}
  </div>;
}
