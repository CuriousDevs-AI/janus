"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Download, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
  const [busy, setBusy] = React.useState(false);
  const [done, setDone] = React.useState<string | null>(null);
  async function download() {
    setBusy(true);
    try {
      const response = await fetch("/api/backend/business/export", { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) {
        const body = await response.json().catch(() => null) as { error?: { message?: string } } | null;
        throw new Error(body?.error?.message ?? "The export could not be made. Try again in a minute.");
      }
      const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "")?.[1] ?? "janus-export.zip";
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = name; link.click();
      URL.revokeObjectURL(url);
      setDone(name);
      toast.success("Your records are downloading.");
    } catch (error) { toast.error(error instanceof Error ? error.message : "The export could not be made."); } finally { setBusy(false); }
  }
  return <div className="flex flex-col gap-4">
    <ul className="grid gap-2 sm:grid-cols-2">{exported.map(([title, text]) => <li key={title} className="border border-border bg-surface-2 p-3"><p className="text-sm font-medium">{title}</p><p className="mt-0.5 text-xs text-muted-foreground">{text}</p></li>)}</ul>
    <p className="text-xs text-muted-foreground">One ZIP of spreadsheets (CSV) that open in Excel or Google Sheets, with a note explaining each folder. Left out on purpose: passwords, sign-in and API keys, encrypted bank account numbers, uploaded document files, and the team&apos;s chat messages.</p>
    <div className="flex flex-wrap items-center gap-3 border-t border-border pt-3">
      {owner ? <Button disabled={busy} onClick={() => void download()}>{busy ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}{busy ? "Preparing your records…" : "Download all records"}</Button>
        : <p className="text-sm text-muted-foreground">Only the business&apos;s Owner can export all of its records.</p>}
      {done && <span className="text-xs text-muted-foreground">Downloaded {done}.</span>}
    </div>
    <p className="text-[11px] text-muted-foreground">Every export is recorded in the audit log with who made it. Keep the file somewhere safe: it holds customer, salary and bank details.</p>
  </div>;
}
