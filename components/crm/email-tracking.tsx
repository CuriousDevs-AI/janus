"use client";

import * as React from "react";
import { ChevronDown, MailOpen, MousePointerClick } from "lucide-react";
import { toast } from "sonner";
import { useSession } from "@/components/auth/session-provider";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { formatDateTime, formatRelativeTime } from "@/lib/utils";

/**
 * Email open and click tracking (backend crm/email_tracking.py): what came back from the emails
 * Janus sent a customer. Opens are not proof of reading: Apple Mail Privacy Protection, Gmail's
 * image proxy and security scanners load emails on their own, so an email whose opens may all
 * have been a machine says "may be automatic", never "read".
 */

export type TrackedLink = { label: string; url: string; clicks: number; automaticClicks: number; lastClickedAt: string | null };
export type TrackedEmail = {
  id: string;
  subject: string;
  sentAt: string;
  source: string;
  sourceLabel: string;
  category: "sales" | "transactional";
  leadId: string | null;
  dealId: string | null;
  customerId: string | null;
  opens: number;
  automaticOpens: number;
  firstOpenedAt: string | null;
  lastOpenedAt: string | null;
  mayBeAutomatic: boolean;
  lastOpenBy: string | null;
  clicks: number;
  automaticClicks: number;
  lastClickedAt: string | null;
  summary: string;
  links: TrackedLink[];
  expiresAt: string;
};
export type TrackingStats = {
  tracked: number;
  opened: number;
  openedLikelyHuman: number;
  clicked: number;
  clickedLikelyHuman: number;
  openRate: number | null;
  clickRate: number | null;
};

const TIMES = (n: number) => (n === 1 ? "once" : `${n} times`);

/** "Email opened 3 times · last 2h ago · clicked Price list", in the words the timeline shows. */
export function trackingLine(email: TrackedEmail): string {
  const parts: string[] = [];
  if (email.opens > 0) {
    parts.push(`Email opened ${TIMES(email.opens)}${email.mayBeAutomatic ? " (may be automatic)" : ""}`);
    if (email.lastOpenedAt) parts.push(`last ${formatRelativeTime(email.lastOpenedAt)}`);
  } else if (email.clicks > 0) {
    parts.push("Email not seen opening (images may be off)");
  } else {
    parts.push("Email not opened yet");
  }
  const clicked = email.links.filter((link) => link.clicks > link.automaticClicks).map((link) => link.label);
  if (clicked.length) parts.push(`clicked ${clicked.slice(0, 2).join(", ")}${clicked.length > 2 ? ` and ${clicked.length - 2} more` : ""}`);
  else if (email.clicks > 0) parts.push("links checked by a scanner");
  return parts.join(" · ");
}

/** The detail under a tracked email: who opened it as far as can be told, and each link. */
export function trackingDetail(email: TrackedEmail): string {
  const lines = [`“${email.subject || "(no subject)"}” · ${email.sourceLabel} · sent ${formatDateTime(email.sentAt)}`];
  if (email.opens > 0) {
    const machine = email.automaticOpens;
    lines.push(machine ? `${machine} of ${email.opens} opens may have been automatic (a mail privacy proxy, an image proxy or a security scanner).` : "Every open came from a mail app or browser.");
    if (email.lastOpenBy) lines.push(`Last opened by: ${email.lastOpenBy}.`);
  }
  for (const link of email.links) {
    const person = link.clicks - link.automaticClicks;
    lines.push(`${link.label}: ${link.clicks ? `${link.clicks} click${link.clicks === 1 ? "" : "s"}${link.automaticClicks ? ` (${person} likely a person)` : ""}` : "not clicked"}`);
  }
  lines.push(`Tracking stops ${formatDateTime(email.expiresAt)}.`);
  return lines.join("\n");
}

export function lastActivity(email: TrackedEmail): string {
  return [email.lastClickedAt, email.lastOpenedAt, email.sentAt].filter(Boolean).sort().at(-1) as string;
}

export function useTrackedEmails(kind: "lead" | "deal" | "customer", id: string | null | undefined) {
  return useApi<TrackedEmail[]>(id ? `/email-tracking/records/${kind}/${encodeURIComponent(id)}` : null);
}

function TrackedRow({ email }: { email: TrackedEmail }) {
  const [open, setOpen] = React.useState(false);
  const engaged = email.opens > 0 || email.clicks > 0;
  const Icon = email.clicks > email.automaticClicks ? MousePointerClick : MailOpen;
  return (
    <li className="border-b border-border py-2.5 last:border-b-0">
      <div className="flex items-start gap-2.5">
        <Icon className={`mt-0.5 size-4 shrink-0 ${engaged && !email.mayBeAutomatic ? "text-success" : "text-muted-foreground"}`} />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[13px] font-medium text-foreground" title={email.subject}>{email.subject || "(no subject)"}</p>
          <p className="text-xs text-muted-foreground">{trackingLine(email)}</p>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <Badge variant="outline" className="text-[10px]">{email.sourceLabel}</Badge>
            {email.mayBeAutomatic && <Badge variant="warning" className="text-[10px]" title="Apple Mail Privacy Protection, Gmail's image proxy and security scanners load emails on their own.">May be automatic</Badge>}
            <span className="text-[11px] text-muted-foreground">Sent {formatRelativeTime(email.sentAt)}</span>
            <button type="button" onClick={() => setOpen(!open)} className="inline-flex items-center gap-0.5 text-[11px] text-muted-foreground hover:text-foreground" aria-expanded={open}>
              <ChevronDown className={`size-3 transition-transform ${open ? "rotate-180" : ""}`} />{open ? "Hide details" : "Details"}
            </button>
          </div>
          {open && <p className="mt-1.5 whitespace-pre-wrap border border-border bg-surface-2 px-3 py-2 text-xs leading-5 text-muted-foreground">{trackingDetail(email)}</p>}
        </div>
      </div>
    </li>
  );
}

/** The customer's own choice not to be tracked: their next emails go without the image and redirects. */
export function TrackingOptOut({ customerId }: { customerId: string }) {
  const session = useSession();
  const writable = can(session, "leads:write");
  const loaded = useApi<{ optOut: boolean }>(`/email-tracking/customers/${encodeURIComponent(customerId)}`);
  const [value, setValue] = React.useState<boolean | null>(null);
  const optOut = value ?? loaded.data?.optOut ?? false;

  async function change(track: boolean) {
    const before = optOut;
    setValue(!track);
    try {
      const saved = await api<{ optOut: boolean }>(`/email-tracking/customers/${encodeURIComponent(customerId)}`, { method: "PUT", body: JSON.stringify({ optOut: !track }) });
      setValue(saved.optOut);
      toast.success(saved.optOut ? "Their emails will no longer be tracked." : "Their emails will be tracked again.");
    } catch (error) {
      setValue(before);
      toast.error(message(error));
    }
  }

  if (!loaded.data) return null;
  return (
    <label className="flex items-center justify-between gap-3 text-xs text-muted-foreground">
      <span>Track email opens and clicks for this customer{optOut ? " (they asked not to be tracked)" : ""}</span>
      <Switch checked={!optOut} onCheckedChange={(on) => void change(on)} disabled={!writable} aria-label="Track email opens and clicks for this customer" />
    </label>
  );
}

/** The tracked emails on a lead, deal or customer, newest first. Hidden when there are none (a customer still shows their opt-out). */
export function TrackedEmails({ kind, id, className }: { kind: "lead" | "deal" | "customer"; id: string; className?: string }) {
  const emails = useTrackedEmails(kind, id);
  const rows = emails.data ?? [];
  if (!rows.length && kind !== "customer") return null;
  return (
    <section className={className ?? "border border-border bg-surface p-4"}>
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">Emails opened and clicked</h2>
        <span className="text-[11px] text-muted-foreground">Opens can be automatic; clicks from a person are the stronger sign.</span>
      </div>
      {kind === "customer" && <div className="mb-2"><TrackingOptOut customerId={id} /></div>}
      {emails.error && <p className="text-xs text-danger">{emails.error}</p>}
      {rows.length === 0 ? (
        <p className="text-xs text-muted-foreground">No tracked emails yet. Emails sent from Chats, sequences, workflows and quotes show here once they go out.</p>
      ) : (
        <ul>{rows.slice(0, 10).map((email) => <TrackedRow key={email.id} email={email} />)}</ul>
      )}
    </section>
  );
}

/** "Sent 24 · opened 50% · clicked 8%" for an email template. */
export function TemplateTrackingStats({ templateId }: { templateId: string }) {
  const stats = useApi<TrackingStats>(`/email-tracking/templates/${encodeURIComponent(templateId)}`);
  const s = stats.data;
  if (!s) return null;
  if (!s.tracked) return <span title="Opens and clicks show once this template goes out with tracking on.">No tracked sends yet</span>;
  const pct = (n: number) => `${Math.round((n / s.tracked) * 100)}%`;
  return (
    <span title={`${s.openedLikelyHuman} opened or clicked by a likely person (a mail app or browser); other opens may be automatic.`}>
      {s.tracked} tracked · opened {pct(s.opened)} · clicked {pct(s.clicked)}
    </span>
  );
}

type Settings = { sales: boolean; transactional: boolean; expiresDays: number; expiryChoices: number[] };

/** The company's switch (Business Settings → Notifications): sales emails on, transactional off by default. */
export function EmailTrackingSettings() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const loaded = useApi<Settings>("/email-tracking/settings");
  const [state, setState] = React.useState<Settings | null>(null);
  const shown = state ?? loaded.data ?? null;

  async function save(next: Settings) {
    const before = shown;
    setState(next);
    try {
      setState(await api<Settings>("/email-tracking/settings", { method: "PUT", body: JSON.stringify({ sales: next.sales, transactional: next.transactional, expiresDays: next.expiresDays }) }));
    } catch (error) {
      setState(before);
      toast.error(message(error));
    }
  }

  if (loaded.error) return <p className="text-sm text-danger">{loaded.error}</p>;
  if (!shown) return <p className="text-sm text-muted-foreground">Loading…</p>;
  return (
    <div className="flex flex-col gap-3 text-[13px]">
      <p className="text-xs text-muted-foreground">
        A tracked email carries a tiny image and sends its links through Janus, so you can see when it was opened and which links were clicked. Opens are a hint, not proof: some mail apps and scanners open emails on their own, and Janus labels those &ldquo;may be automatic&rdquo;. Emails to people in your company, and to customers who asked not to be tracked, are never tracked.
      </p>
      <label className="flex items-center justify-between gap-3">
        <span><span className="font-medium text-foreground">Sales emails</span><span className="block text-xs text-muted-foreground">Replies from Chats, sequence steps and quotes.</span></span>
        <Switch checked={shown.sales} disabled={!allowed} onCheckedChange={(on) => void save({ ...shown, sales: on })} aria-label="Track sales emails" />
      </label>
      <label className="flex items-center justify-between gap-3">
        <span><span className="font-medium text-foreground">Transactional emails</span><span className="block text-xs text-muted-foreground">Emails sent by workflows, such as a welcome or order email.</span></span>
        <Switch checked={shown.transactional} disabled={!allowed} onCheckedChange={(on) => void save({ ...shown, transactional: on })} aria-label="Track transactional emails" />
      </label>
      <label className="flex items-center justify-between gap-3">
        <span><span className="font-medium text-foreground">Stop tracking after</span><span className="block text-xs text-muted-foreground">Later opens and clicks are not recorded; links keep working.</span></span>
        <select
          className="h-8 border border-border bg-surface px-2 text-[13px]"
          value={shown.expiresDays}
          disabled={!allowed}
          onChange={(event) => void save({ ...shown, expiresDays: Number(event.target.value) })}
          aria-label="Stop tracking after"
        >
          {shown.expiryChoices.map((days) => <option key={days} value={days}>{days} days</option>)}
        </select>
      </label>
      {!allowed && <p className="text-xs text-muted-foreground">Only the Owner and admins change this.</p>}
    </div>
  );
}
