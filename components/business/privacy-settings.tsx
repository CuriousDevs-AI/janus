"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Copy, Download, ExternalLink, Loader2, Plus, Search, ShieldAlert, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { FilterChips, StatTile } from "@/components/shared/stat-tile";
import { FieldRow, SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useSession } from "@/components/auth/session-provider";
import { api, APIError, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { formatDate, formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";

type Kind = "access" | "correction" | "erasure" | "grievance" | "nominee";
type Status = "awaiting_verification" | "open" | "in_progress" | "completed" | "rejected";
type View = "active" | "unverified" | "closed" | "all";
type Person = { id: string; name: string; email: string | null; phone: string | null; erased: boolean };
type ConsentEvent = { id: string; purpose: string; purposeLabel: string; action: "granted" | "withdrawn"; source: string; sourceLabel: string; noticeVersion: string; note: string; at: string };
type Note = { at: string; byName: string; kind: "note" | "event"; text: string };
type ErasureItem = { key: string; label: string; count: number; action: "anonymise" | "delete" | "retain"; reason: string | null };
type PrivacyRequest = {
  id: string; reference: string; kind: Kind; kindLabel: string; status: Status; statusLabel: string; channel: "public_form" | "manual";
  requesterName: string; requesterEmail: string; requesterPhone: string; details: string;
  verification: "unverified" | "email_verified" | "manually_verified"; verifiedAt: string | null; dueOn: string | null; overdue: boolean;
  assigneeId: string | null; assigneeName: string | null; person: Person | null; suggestion?: Person | null; notes: Note[]; resolution: string;
  erasure: { at: string; byName: string; items: ErasureItem[]; retainedInvoices: string[] } | null; createdAt: string; closedAt: string | null;
  consent?: Record<string, ConsentEvent>;
};
type Settings = { grievanceName: string; grievanceEmail: string; retentionNote: string; dueDays: number; noticeVersion: string; publicEnabled: boolean; publicUrl: string; ready: boolean };
type Summary = { open: number; overdue: number; awaitingVerification: number; dueThisWeek: number };
type Plan = { person: Person; alreadyErased: boolean; items: ErasureItem[]; retainedInvoices: string[]; afterwards: string };
type ConsentView = { person: Person; state: Record<string, ConsentEvent>; history: ConsentEvent[]; purposes: Record<string, string> };

const KINDS: { value: Kind; label: string; hint: string }[] = [
  { value: "access", label: "Access", hint: "A copy of everything you hold about them" },
  { value: "correction", label: "Correction", hint: "Fix wrong or incomplete details" },
  { value: "erasure", label: "Erasure", hint: "Delete their personal data" },
  { value: "grievance", label: "Grievance", hint: "A complaint about how their data was handled" },
  { value: "nominee", label: "Nominee", hint: "Someone to act for them if they die or cannot" },
];
const STATUS_TONE: Record<Status, "neutral" | "accent" | "success" | "warning" | "danger" | "info"> = {
  awaiting_verification: "neutral", open: "info", in_progress: "accent", completed: "success", rejected: "neutral",
};
const VERIFIED: Record<PrivacyRequest["verification"], string> = {
  unverified: "Not verified", email_verified: "Email confirmed", manually_verified: "Verified by the team",
};
const PURPOSES = [["marketing_email", "Marketing email"], ["whatsapp", "WhatsApp messages"], ["calls", "Phone calls"], ["sms", "SMS"], ["call_recording", "Call recording"]] as const;
const ACTION_WORD = { anonymise: "Replaced with blanks", delete: "Deleted", retain: "Kept" } as const;

/**
 * Business → Privacy & DPDP. Requests from the people in this company's CRM under India's Digital
 * Personal Data Protection Act 2023 (access, correction, erasure, grievance, nominee), the consent
 * each person gave or took back, and the public request form for the company's website.
 */
export function PrivacySettings() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  return <div className="mx-auto flex max-w-[1100px] flex-col">
    <PageHeader title="Privacy & DPDP" description="Requests from the people in your CRM to see, correct or erase their data under India's DPDP Act 2023, the consent each of them gave, and a request form for your website." />
    <div className="flex flex-col gap-4 px-4 pb-10 sm:px-6">
      {!allowed ? <SectionCard><p className="text-sm text-muted-foreground">Only the Owner and admins can handle privacy requests.</p></SectionCard> : <>
        <Requests />
        <ConsentLog />
        <FormSettings />
      </>}
    </div>
  </div>;
}

// ── Requests ────────────────────────────────────────────────────────────────────────────────

function Requests() {
  const [view, setView] = React.useState<View>("active");
  const list = useApi<PrivacyRequest[]>(`/privacy/requests?view=${view}`);
  const summary = useApi<Summary>("/privacy/summary");
  const [openId, setOpenId] = React.useState<string | null>(null);
  const [logging, setLogging] = React.useState(false);
  const reload = () => { list.reload(); summary.reload(); };
  const s = summary.data;

  return <SectionCard title="Requests" description="Each request is due within the days you set below (30 unless you change it). Requests from the website form count only once the person confirms their email." action={<Button size="sm" onClick={() => setLogging(true)}><Plus aria-hidden />Log a request</Button>}>
    <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <StatTile label="Open" value={String(s?.open ?? "–")} onSelect={() => setView("active")} active={view === "active"} />
      <StatTile label="Overdue" value={String(s?.overdue ?? "–")} tone={s?.overdue ? "warning" : undefined} detail={s?.overdue ? "Past their due date" : "None past due"} />
      <StatTile label="Due this week" value={String(s?.dueThisWeek ?? "–")} />
      <StatTile label="Waiting for email" value={String(s?.awaitingVerification ?? "–")} detail="Sent from the form, not confirmed" onSelect={() => setView("unverified")} active={view === "unverified"} />
    </div>
    <div className="mb-3"><FilterChips label="Show" value={view} onChange={setView} options={[{ value: "active", label: "Open" }, { value: "unverified", label: "Waiting for email" }, { value: "closed", label: "Closed" }, { value: "all", label: "All" }]} /></div>
    {list.loading ? <p className="text-sm text-muted-foreground">Loading…</p>
      : list.error ? <p className="text-sm text-danger">{list.error}</p>
      : !list.data?.length ? <p className="text-sm text-muted-foreground">{view === "active" ? "No open requests." : "Nothing here."}</p>
      : <ul className="flex flex-col divide-y divide-border border-y border-border">
        {list.data.map((r) => <li key={r.id}>
          <button type="button" onClick={() => setOpenId(r.id)} className="flex w-full flex-col gap-1 px-1 py-2.5 text-left transition-colors hover:bg-surface-2 sm:flex-row sm:items-center sm:justify-between">
            <span className="flex min-w-0 flex-col">
              <span className="flex flex-wrap items-center gap-2 text-sm font-medium">{r.reference} · {r.kindLabel}<Badge variant={STATUS_TONE[r.status]}>{r.statusLabel}</Badge>{r.overdue && <Badge variant="danger">Overdue</Badge>}</span>
              <span className="truncate text-xs text-muted-foreground">{r.requesterName}{r.requesterEmail ? ` · ${r.requesterEmail}` : ""}{r.person ? ` · customer: ${r.person.name}` : " · not linked to a customer"}</span>
            </span>
            <span className="shrink-0 text-xs text-muted-foreground">{r.dueOn ? `Due ${formatDate(r.dueOn)}` : "No due date yet"}{r.assigneeName ? ` · ${r.assigneeName}` : ""}</span>
          </button>
        </li>)}
      </ul>}
    {logging && <LogRequest onClose={() => setLogging(false)} onDone={(id) => { setLogging(false); reload(); setOpenId(id); }} />}
    {openId && <RequestDetail id={openId} onClose={() => setOpenId(null)} onChanged={reload} />}
  </SectionCard>;
}

function LogRequest({ onClose, onDone }: { onClose: () => void; onDone: (id: string) => void }) {
  const [kind, setKind] = React.useState<Kind>("access");
  const [name, setName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [phone, setPhone] = React.useState("");
  const [details, setDetails] = React.useState("");
  const [person, setPerson] = React.useState<Person | null>(null);
  const [verified, setVerified] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  // The server's warning when the customer picked is not the person asking, and the reason given.
  const [mismatch, setMismatch] = React.useState<string | null>(null);
  const [reason, setReason] = React.useState("");

  async function save() {
    setSaving(true);
    try {
      const made = await api<PrivacyRequest>("/privacy/requests", { method: "POST", body: JSON.stringify({ kind, requesterName: name.trim(), requesterEmail: email.trim() || null, requesterPhone: phone.trim(), details, contactId: person?.id ?? null, linkReason: mismatch ? reason.trim() : null, verified }) });
      toast.success(`${made.reference} logged. Due ${formatDate(made.dueOn)}.`);
      onDone(made.id);
    } catch (error) {
      if (isMismatch(error)) setMismatch(error.message);
      else toast.error(message(error));
    } finally { setSaving(false); }
  }

  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
      <DialogHeader><DialogTitle>Log a privacy request</DialogTitle><DialogDescription>For a request that came by phone, email or in person. The due date starts today.</DialogDescription></DialogHeader>
      <div className="flex flex-col gap-3">
        <FieldRow label="What they want">
          <Select value={kind} onValueChange={(value) => setKind(value as Kind)}>
            <SelectTrigger><SelectValue /></SelectTrigger>
            <SelectContent>{KINDS.map((k) => <SelectItem key={k.value} value={k.value}>{k.label}: {k.hint}</SelectItem>)}</SelectContent>
          </Select>
        </FieldRow>
        <FieldRow label="Their name"><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={160} /></FieldRow>
        <div className="grid gap-3 sm:grid-cols-2">
          <FieldRow label="Email"><Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={320} /></FieldRow>
          <FieldRow label="Phone"><Input value={phone} onChange={(e) => setPhone(e.target.value)} maxLength={20} /></FieldRow>
        </div>
        <FieldRow label="What they said"><Textarea value={details} onChange={(e) => setDetails(e.target.value)} maxLength={4000} rows={3} /></FieldRow>
        <FieldRow label="The customer it is about"><PersonPicker value={person} onChange={(p) => { setPerson(p); setMismatch(null); setReason(""); }} /></FieldRow>
        {mismatch && <MismatchWarning text={mismatch} reason={reason} onReason={setReason} />}
        <label className="flex items-start gap-2 text-sm"><Checkbox checked={verified} onCheckedChange={(checked) => setVerified(checked === true)} className="mt-0.5" /><span>I have checked this is really them<span className="block text-xs text-muted-foreground">For example, they called from the number on record or wrote from the email on record.</span></span></label>
      </div>
      <DialogFooter><Button variant="outline" onClick={onClose}>Cancel</Button><Button disabled={saving || !name.trim() || Boolean(mismatch && !reason.trim())} onClick={() => void save()}>{saving && <Loader2 className="animate-spin" aria-hidden />}{mismatch ? "Log and link anyway" : "Log request"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** The server refused a link because the customer is not the person asking (privacy/service.py _link). */
function isMismatch(error: unknown): error is APIError {
  return error instanceof APIError && error.code === "link_mismatch";
}

/** Says why the customer may not be the person asking, and takes how the team knows it is them. */
function MismatchWarning({ text, reason, onReason }: { text: string; reason: string; onReason: (value: string) => void }) {
  return <div role="alert" className="flex flex-col gap-2 rounded-md border border-warning-border bg-warning-muted p-3 text-sm">
    <p>{text}</p>
    <FieldRow label="How you know it is them"><Textarea rows={2} maxLength={500} value={reason} onChange={(e) => onReason(e.target.value)} placeholder="For example: they called from the number on record and confirmed their order." /></FieldRow>
  </div>;
}

function PersonPicker({ value, onChange }: { value: Person | null; onChange: (person: Person | null) => void }) {
  const [q, setQ] = React.useState("");
  const [debounced, setDebounced] = React.useState("");
  React.useEffect(() => { const t = setTimeout(() => setDebounced(q.trim()), 250); return () => clearTimeout(t); }, [q]);
  const found = useApi<Person[]>(debounced.length >= 2 ? `/privacy/people?q=${encodeURIComponent(debounced)}` : null);
  if (value) return <div className="flex items-center justify-between gap-2 border border-border px-3 py-2 text-sm"><span className="min-w-0 truncate">{value.name || "Unnamed"} <span className="text-muted-foreground">{[value.email, value.phone].filter(Boolean).join(" · ")}</span></span><Button size="sm" variant="ghost" onClick={() => onChange(null)}>Change</Button></div>;
  return <div className="flex flex-col gap-1">
    <div className="relative"><Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden /><Input className="pl-8" placeholder="Search by name, email or phone" value={q} onChange={(e) => setQ(e.target.value)} /></div>
    {debounced.length >= 2 && (found.loading ? <p className="text-xs text-muted-foreground">Searching…</p> : !found.data?.length ? <p className="text-xs text-muted-foreground">No customer matches.</p>
      : <ul className="max-h-48 overflow-y-auto border border-border">{found.data.map((p) => <li key={p.id}><button type="button" className="w-full px-3 py-1.5 text-left text-sm hover:bg-surface-2" onClick={() => { onChange(p); setQ(""); }}>{p.name || "Unnamed"} <span className="text-xs text-muted-foreground">{[p.email, p.phone].filter(Boolean).join(" · ")}{p.erased ? " · erased" : ""}</span></button></li>)}</ul>)}
  </div>;
}

function RequestDetail({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const live = useApi<PrivacyRequest>(`/privacy/requests/${id}`);
  const members = useApi<{ id: string; name: string }[]>("/privacy/members");
  const [note, setNote] = React.useState("");
  const [resolution, setResolution] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [linking, setLinking] = React.useState(false);
  const [mismatch, setMismatch] = React.useState<{ person: Person; text: string } | null>(null);
  const [reason, setReason] = React.useState("");
  const [erasing, setErasing] = React.useState(false);
  const r = live.data;

  async function link(person: Person, linkReason: string | null) {
    setSaving(true);
    try {
      await api(`/privacy/requests/${id}`, { method: "PATCH", body: JSON.stringify({ contactId: person.id, linkReason }) });
      setLinking(false); setMismatch(null); setReason("");
      live.reload(); onChanged();
      toast.success("Linked.");
    } catch (error) {
      if (isMismatch(error)) setMismatch({ person, text: error.message });
      else toast.error(message(error));
    } finally { setSaving(false); }
  }

  async function patch(body: Record<string, unknown>, done: string) {
    setSaving(true);
    try {
      await api(`/privacy/requests/${id}`, { method: "PATCH", body: JSON.stringify(body) });
      live.reload(); onChanged();
      toast.success(done);
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  async function download() {
    setSaving(true);
    try {
      const data = await api<{ reference: string }>(`/privacy/requests/${id}/export`);
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url; a.download = `${data.reference}-personal-data.json`; a.click();
      URL.revokeObjectURL(url);
      live.reload();
      toast.success("Export downloaded. Send it to them by a secure route.");
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-2xl">
      {!r ? <p className="text-sm text-muted-foreground">{live.error ?? "Loading…"}</p> : <>
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2">{r.reference} · {r.kindLabel}<Badge variant={STATUS_TONE[r.status]}>{r.statusLabel}</Badge>{r.overdue && <Badge variant="danger">Overdue</Badge>}</DialogTitle>
          <DialogDescription>{r.channel === "public_form" ? "From the website form" : "Logged by the team"} on {formatDateTime(r.createdAt)}{r.dueOn ? ` · due ${formatDate(r.dueOn)}` : ""}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4 text-sm">
          <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
            <p><span className="text-muted-foreground">From:</span> {r.requesterName}</p>
            <p className="truncate"><span className="text-muted-foreground">Email:</span> {r.requesterEmail || "–"}</p>
            <p><span className="text-muted-foreground">Phone:</span> {r.requesterPhone || "–"}</p>
            <p><span className="text-muted-foreground">Identity:</span> {VERIFIED[r.verification]}</p>
          </div>
          {r.details && <p className="whitespace-pre-wrap border-l-2 border-border pl-3 text-muted-foreground">{r.details}</p>}

          <div className="flex flex-col gap-2 border-t border-border pt-3">
            <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">The customer it is about</p>
            {r.person && !linking ? <div className="flex flex-wrap items-center justify-between gap-2">
              <span>{r.person.name} <span className="text-muted-foreground">{[r.person.email, r.person.phone].filter(Boolean).join(" · ")}</span>{r.person.erased && <Badge className="ml-2" variant="neutral">Erased</Badge>}</span>
              {r.status !== "completed" && <Button size="sm" variant="ghost" onClick={() => setLinking(true)}>Change</Button>}
            </div> : mismatch ? <>
              <MismatchWarning text={mismatch.text} reason={reason} onReason={setReason} />
              <div className="flex gap-2"><Button size="sm" disabled={saving || !reason.trim()} onClick={() => void link(mismatch.person, reason.trim())}>Link anyway</Button><Button size="sm" variant="ghost" onClick={() => { setMismatch(null); setReason(""); }}>Choose someone else</Button></div>
            </> : <>
              {r.suggestion && <div className="flex flex-wrap items-center justify-between gap-2 border border-border px-3 py-2"><span>Same phone as {r.suggestion.name || "a customer"} <span className="text-muted-foreground">{[r.suggestion.email, r.suggestion.phone].filter(Boolean).join(" · ")}</span><span className="block text-xs text-muted-foreground">Only the email was confirmed, and it is not theirs. Link them only if you know it is the same person.</span></span><Button size="sm" variant="secondary" disabled={saving} onClick={() => void link(r.suggestion as Person, null)}>Link…</Button></div>}
              <PersonPicker value={null} onChange={(p) => { if (p) void link(p, null); else setLinking(false); }} />
            </>}
            {!r.person && <p className="text-xs text-muted-foreground">{r.channel === "public_form" ? "No customer has the confirmed email, or more than one does. Find them by hand, or reply that you hold nothing about them." : "Link the customer to export or erase their data."}</p>}
          </div>

          {r.consent && Object.keys(r.consent).length > 0 && <div className="flex flex-wrap gap-1.5">{PURPOSES.map(([key, label]) => r.consent?.[key] ? <Badge key={key} variant={r.consent[key].action === "granted" ? "success" : "warning"}>{label}: {r.consent[key].action}</Badge> : null)}</div>}

          {r.status !== "completed" && r.status !== "rejected" && <div className="flex flex-wrap gap-2 border-t border-border pt-3">
            {r.verification === "unverified" && <Button size="sm" variant="secondary" disabled={saving} onClick={() => { if (window.confirm("Mark as verified? Do this only after checking it is really them, for example a call from the number on record.")) void patch({ verified: true }, "Marked as verified."); }}>Mark identity verified</Button>}
            {r.kind === "access" && <Button size="sm" disabled={saving || r.verification === "unverified" || !r.person} onClick={() => void download()}><Download aria-hidden />Download their data</Button>}
            {r.kind === "correction" && r.person && <Button size="sm" variant="secondary" asChild><Link href={`/customers/${r.person.id}?workspace=crm-sales`}><ExternalLink aria-hidden />Open the customer to correct</Link></Button>}
            {r.kind === "erasure" && <Button size="sm" variant="destructive" disabled={saving || r.verification === "unverified" || !r.person || r.person.erased} onClick={() => setErasing(true)}><Trash2 aria-hidden />Preview erasure</Button>}
          </div>}
          {r.verification === "unverified" && r.status !== "rejected" && <p className="text-xs text-muted-foreground">Data is shared or changed only after you know it is them.</p>}

          {r.erasure && <div className="border border-border p-3">
            <p className="font-medium">Erased on {formatDateTime(r.erasure.at)} by {r.erasure.byName}</p>
            <ul className="mt-1 text-xs text-muted-foreground">{r.erasure.items.map((item) => <li key={item.key}>{ACTION_WORD[item.action]}: {item.label} ({item.count})</li>)}</ul>
            {r.erasure.retainedInvoices.length > 0 && <p className="mt-1 text-xs">Kept by law: invoices {r.erasure.retainedInvoices.join(", ")}.</p>}
          </div>}

          <div className="grid gap-3 border-t border-border pt-3 sm:grid-cols-3">
            <FieldRow label="Status">
              <Select value={r.status} disabled={saving}onValueChange={(value) => void patch({ status: value }, "Status saved.")}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {r.status === "awaiting_verification" && <SelectItem value="awaiting_verification" disabled>Waiting for email</SelectItem>}
                  <SelectItem value="open" disabled={r.status === "awaiting_verification"}>Open</SelectItem>
                  <SelectItem value="in_progress" disabled={r.status === "awaiting_verification"}>In progress</SelectItem>
                  <SelectItem value="completed" disabled={r.status === "awaiting_verification"}>Completed</SelectItem>
                  <SelectItem value="rejected">Rejected</SelectItem>
                </SelectContent>
              </Select>
            </FieldRow>
            <FieldRow label="Handled by">
              <Select value={r.assigneeId ?? "none"} disabled={saving} onValueChange={(value) => void patch({ assigneeId: value }, "Assigned.")}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent><SelectItem value="none">Nobody yet</SelectItem>{(members.data ?? []).map((m) => <SelectItem key={m.id} value={m.id}>{m.name}</SelectItem>)}</SelectContent>
              </Select>
            </FieldRow>
            <FieldRow label="Due on"><Input type="date" value={r.dueOn ?? ""} disabled={saving || !r.dueOn} onChange={(e) => e.target.value && void patch({ dueOn: e.target.value }, "Due date saved.")} /></FieldRow>
          </div>
          <FieldRow label="What you did (shown in the record)">
            <Textarea rows={2} maxLength={2000} value={resolution ?? r.resolution} onChange={(e) => setResolution(e.target.value)} onBlur={() => { if (resolution !== null && resolution !== r.resolution) void patch({ resolution }, "Saved."); }} />
          </FieldRow>

          <div className="flex flex-col gap-2 border-t border-border pt-3">
            <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Notes and history</p>
            <div className="flex gap-2"><Input placeholder="Add a note" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} /><Button size="sm" variant="secondary" disabled={saving || !note.trim()} onClick={() => { void patch({ note }, "Note added."); setNote(""); }}>Add</Button></div>
            <ul className="flex flex-col gap-1.5">{[...r.notes].reverse().map((n, i) => <li key={i} className={n.kind === "event" ? "text-xs text-muted-foreground" : "text-sm"}><span className="text-xs text-muted-foreground">{formatDateTime(n.at)} · </span>{n.kind === "note" && <span className="font-medium">{n.byName}: </span>}{n.text}</li>)}</ul>
          </div>
        </div>
        {erasing && r.person && <EraseDialog id={id} onClose={() => setErasing(false)} onDone={() => { setErasing(false); live.reload(); onChanged(); }} />}
      </>}
    </DialogContent>
  </Dialog>;
}

function EraseDialog({ id, onClose, onDone }: { id: string; onClose: () => void; onDone: () => void }) {
  const plan = useApi<Plan>(`/privacy/requests/${id}/erasure-preview`);
  const [typed, setTyped] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  async function erase() {
    setSaving(true);
    try {
      await api(`/privacy/requests/${id}/erase`, { method: "POST", body: JSON.stringify({ confirm: typed }) });
      toast.success("Their personal data was erased. The request is completed.");
      onDone();
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }
  const p = plan.data;
  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
      <DialogHeader><DialogTitle className="flex items-center gap-2"><ShieldAlert className="size-4 text-danger" aria-hidden />Erase {p?.person.name ?? "this person"}?</DialogTitle><DialogDescription>Nothing has changed yet. This is what erasing would do. It cannot be undone.</DialogDescription></DialogHeader>
      {!p ? <p className="text-sm text-muted-foreground">{plan.error ?? "Working it out…"}</p> : <div className="flex flex-col gap-3 text-sm">
        <table className="w-full text-left text-[13px]"><thead><tr className="border-b border-border text-xs text-muted-foreground"><th className="py-1 font-medium">What</th><th className="py-1 text-right font-medium">Rows</th><th className="py-1 pl-3 font-medium">Change</th></tr></thead>
          <tbody>{p.items.map((item) => <tr key={item.key} className="border-b border-border/60 align-top"><td className="py-1.5">{item.label}{item.reason && <span className="block text-xs text-muted-foreground">{item.reason}</span>}</td><td className="py-1.5 text-right tabular-nums">{item.count}</td><td className="py-1.5 pl-3">{item.action === "retain" ? <Badge variant="info">Kept by law</Badge> : ACTION_WORD[item.action]}</td></tr>)}</tbody>
        </table>
        <p className="text-xs text-muted-foreground">{p.afterwards}</p>
        <FieldRow label="Type ERASE to confirm"><Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" /></FieldRow>
      </div>}
      <DialogFooter><Button variant="outline" onClick={onClose}>Cancel</Button><Button variant="destructive" disabled={saving || typed.trim() !== "ERASE" || !p} onClick={() => void erase()}>{saving && <Loader2 className="animate-spin" aria-hidden />}Erase personal data</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}

// ── Consent log ─────────────────────────────────────────────────────────────────────────────

function ConsentLog() {
  const [person, setPerson] = React.useState<Person | null>(null);
  return <SectionCard title="Consent log" description="What each person agreed to, where and when, and what they took back. Website forms, imports, the booking page, WhatsApp STOP and START, and unsubscribe links add to it on their own. A withdrawal stops sequences, workflow messages and WhatsApp templates to that person.">
    <PersonPicker value={person} onChange={setPerson} />
    {person && <ConsentFor key={person.id} person={person} />}
  </SectionCard>;
}

function ConsentFor({ person }: { person: Person }) {
  const live = useApi<ConsentView>(`/privacy/people/${person.id}/consent`);
  const [purpose, setPurpose] = React.useState<string>("marketing_email");
  const [note, setNote] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  async function save(action: "granted" | "withdrawn") {
    setSaving(true);
    try {
      await api(`/privacy/people/${person.id}/consent`, { method: "POST", body: JSON.stringify({ purpose, action, note: note.trim() }) });
      setNote(""); live.reload();
      toast.success(action === "granted" ? "Consent recorded." : "Withdrawal recorded. Sends that need it will stop.");
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }
  const v = live.data;
  if (!v) return <p className="mt-3 text-sm text-muted-foreground">{live.error ?? "Loading…"}</p>;
  return <div className="mt-4 flex flex-col gap-3">
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">{PURPOSES.map(([key, label]) => { const e = v.state[key]; return <div key={key} className="border border-border p-2.5"><p className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</p><p className={`text-sm font-medium ${e?.action === "withdrawn" ? "text-danger" : e ? "text-success" : ""}`}>{e ? (e.action === "granted" ? "Agreed" : "Withdrawn") : "Not recorded"}</p>{e && <p className="text-xs text-muted-foreground">{e.sourceLabel} · {formatDate(e.at)}</p>}</div>; })}</div>
    {!person.erased && <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
      <FieldRow label="Purpose"><Select value={purpose} onValueChange={setPurpose}><SelectTrigger className="sm:w-48"><SelectValue /></SelectTrigger><SelectContent>{PURPOSES.map(([key, label]) => <SelectItem key={key} value={key}>{label}</SelectItem>)}</SelectContent></Select></FieldRow>
      <div className="flex-1"><FieldRow label="How you know"><Input placeholder="For example: asked on a call on 2 Dec" value={note} maxLength={300} onChange={(e) => setNote(e.target.value)} /></FieldRow></div>
      <div className="flex gap-2"><Button size="sm" variant="secondary" disabled={saving} onClick={() => void save("granted")}>Record consent</Button><Button size="sm" variant="destructive" disabled={saving} onClick={() => void save("withdrawn")}>Record withdrawal</Button></div>
    </div>}
    {v.history.length === 0 ? <p className="text-sm text-muted-foreground">Nothing recorded for {person.name || "this person"} yet. Sends follow the customer&apos;s opt-in settings until something is.</p>
      : <ul className="flex flex-col divide-y divide-border border-y border-border text-sm">{v.history.map((e) => <li key={e.id} className="flex flex-col gap-0.5 py-2 sm:flex-row sm:justify-between"><span><span className={e.action === "withdrawn" ? "text-danger" : "text-success"}>{e.action === "granted" ? "Agreed to" : "Withdrew"}</span> {e.purposeLabel.toLowerCase()} · {e.sourceLabel}{e.note ? ` · ${e.note}` : ""}</span><span className="shrink-0 text-xs text-muted-foreground">{formatDateTime(e.at)} · notice {e.noticeVersion}</span></li>)}</ul>}
  </div>;
}

// ── Settings and the public form ────────────────────────────────────────────────────────────

function FormSettings() {
  const live = useApi<Settings>("/privacy/settings");
  const [draft, setDraft] = React.useState<Partial<Settings>>({});
  const [saving, setSaving] = React.useState(false);
  const s = live.data;
  async function save(body: Record<string, unknown>, done: string) {
    setSaving(true);
    try {
      await api<Settings>("/privacy/settings", { method: "PUT", body: JSON.stringify(body) });
      setDraft({}); live.reload();
      toast.success(done);
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }
  if (live.loading) return <SectionCard title="Grievance Officer and request form"><p className="text-sm text-muted-foreground">Loading…</p></SectionCard>;
  if (!s) return <SectionCard title="Grievance Officer and request form"><p className="text-sm text-danger">{live.error ?? "Could not load the privacy settings."}</p></SectionCard>;
  const value = <K extends keyof Settings>(key: K) => (draft[key] ?? s[key]) as Settings[K];
  const dirty = Object.keys(draft).some((key) => draft[key as keyof Settings] !== s[key as keyof Settings]);
  return <SectionCard title="Grievance Officer and request form" description="The DPDP Act asks you to name someone people can complain to. Their name and email appear on the public form.">
    <div className="grid gap-3 sm:grid-cols-2">
      <FieldRow label="Grievance Officer's name"><Input value={value("grievanceName")} maxLength={160} onChange={(e) => setDraft({ ...draft, grievanceName: e.target.value })} /></FieldRow>
      <FieldRow label="Grievance Officer's email"><Input type="email" value={value("grievanceEmail")} maxLength={320} onChange={(e) => setDraft({ ...draft, grievanceEmail: e.target.value })} /></FieldRow>
      <FieldRow label="Days to answer a request"><Input type="number" min={1} max={90} value={String(value("dueDays"))} onChange={(e) => setDraft({ ...draft, dueDays: Number(e.target.value) })} /></FieldRow>
      <FieldRow label="Privacy notice version"><Input value={value("noticeVersion")} maxLength={40} onChange={(e) => setDraft({ ...draft, noticeVersion: e.target.value })} /></FieldRow>
    </div>
    <p className="mt-1 text-xs text-muted-foreground">Change the notice version whenever you change your privacy notice; each consent records the version in force.</p>
    <div className="mt-3"><FieldRow label="How long you keep data (shown on the form)"><Textarea rows={2} maxLength={2000} placeholder="For example: we keep enquiries for 2 years after the last contact, and invoices for 8 years as GST law requires." value={value("retentionNote")} onChange={(e) => setDraft({ ...draft, retentionNote: e.target.value })} /></FieldRow></div>
    <div className="mt-3 flex justify-end"><Button size="sm" disabled={!dirty || saving} onClick={() => void save({ grievanceName: value("grievanceName"), grievanceEmail: value("grievanceEmail") || null, dueDays: value("dueDays"), noticeVersion: value("noticeVersion"), retentionNote: value("retentionNote") }, "Saved.")}>Save</Button></div>
    <div className="mt-4 border-t border-border pt-2">
      <SettingRow label="Public request form" description={s.ready ? "A page anyone can use to send you a request. They confirm their email before it counts. Limited to 5 an hour from one address." : "Add the Grievance Officer's name and email and save first."}>
        <Switch checked={s.publicEnabled} disabled={saving || (!s.ready && !s.publicEnabled)} onCheckedChange={(checked) => void save({ publicEnabled: checked }, checked ? "The form is live." : "The form is switched off.")} />
      </SettingRow>
      {s.publicEnabled && <div className="flex flex-col gap-2 py-2 sm:flex-row sm:items-center">
        <Input readOnly value={s.publicUrl} className="font-mono text-xs" onFocus={(e) => e.target.select()} />
        <div className="flex shrink-0 gap-2">
          <Button size="sm" variant="secondary" onClick={() => { void navigator.clipboard.writeText(s.publicUrl).then(() => toast.success("Link copied. Put it on your website's privacy page.")); }}><Copy aria-hidden />Copy</Button>
          <Button size="sm" variant="outline" asChild><a href={s.publicUrl} target="_blank" rel="noreferrer"><ExternalLink aria-hidden />Open</a></Button>
          <Button size="sm" variant="ghost" disabled={saving} onClick={() => { if (window.confirm("Make a new link? The old one stops working.")) void save({ newLink: true }, "New link made."); }}>New link</Button>
        </div>
      </div>}
    </div>
  </SectionCard>;
}
