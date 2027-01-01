"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Laptop, Loader2, LogOut, Plus, ShieldCheck, Smartphone, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { LiveAccessReview } from "@/components/business/company-settings";
import { SsoCards } from "@/components/business/sso-settings";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { formatDateTime } from "@/lib/format";
import { deviceLabel, isPhone, timeAgo } from "@/lib/stores/session-store";

type Policy = {
  requireTwoStep: boolean;
  idleTimeoutMinutes: number | null;
  withoutTwoStepCount: number;
  withoutTwoStep: { name: string; email: string }[];
  canRequireTwoStep: boolean;
};
type NetworkEntry = { cidr: string; label: string };
type NetworkRules = { enabled: boolean; entries: NetworkEntry[]; currentIp: string; currentIpAllowed: boolean; addressSeenByServer: boolean; canEdit: boolean; maxEntries: number };
type CompanySession = { id: string; userId: string; name: string; email: string; twoStep: boolean; device: string; ip: string; createdAt: string; lastUsedAt: string; current: boolean };
type SessionsPage = { items: CompanySession[]; nextBefore: string | null };

const IDLE = [
  ["never", "Never"],
  ["30", "30 minutes"],
  ["120", "2 hours"],
  ["480", "8 hours"],
  ["1440", "24 hours"],
  ["10080", "7 days"],
] as const;

const has = (permissions: string[], permission: string) => permissions.includes("*") || permissions.includes(permission);

/**
 * The company's sign-in rules and who is signed in: two-step sign-in for everyone (the Owner
 * decides), signing devices out after a time unused (admins), and every device signed in to this
 * company, which those who manage members can sign out.
 */
export function SecuritySettings() {
  const session = useSession();
  const canPolicy = has(session.permissions, "settings:manage");
  const canPeople = has(session.permissions, "members:manage");
  return <div className="mx-auto flex max-w-[1100px] flex-col">
    <PageHeader title="Sign-in & security" description="How people sign in to this company, and every device signed in to it right now." />
    <div className="flex flex-col gap-4 px-4 pb-10 sm:px-6">
      {!canPolicy && !canPeople ? <SectionCard><p className="text-sm text-muted-foreground">Only the Owner and admins can see this company&apos;s sign-in rules.</p></SectionCard> : <>
        <PolicyCard canEdit={canPolicy} />
        <NetworksCard />
        {canPolicy ? <SsoCards /> : null}
        {canPeople ? <CompanySessions /> : <SectionCard title="Signed-in devices"><p className="text-sm text-muted-foreground">Only people who manage members can see and sign out others&apos; devices.</p></SectionCard>}
        {canPeople ? <SectionCard title="Who can get in" description="Everyone with access to this business, from its member list. Check it whenever someone leaves."><LiveAccessReview /></SectionCard> : null}
        <p className="text-xs text-muted-foreground">Your own password, two-step sign-in and devices are in <Link href="/account?tab=security&workspace=business" className="text-accent hover:underline">My account → Security &amp; sessions</Link>.</p>
      </>}
    </div>
  </div>;
}

function PolicyCard({ canEdit }: { canEdit: boolean }) {
  const session = useSession();
  const live = useApi<Policy>("/security/policy");
  const [saving, setSaving] = React.useState(false);
  const policy = live.data;

  async function save(patch: Partial<Pick<Policy, "requireTwoStep" | "idleTimeoutMinutes">>, done: string) {
    setSaving(true);
    try {
      await api<Policy>("/security/policy", { method: "PATCH", body: JSON.stringify(patch) });
      live.reload();
      toast.success(done);
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }

  if (live.loading) return <SectionCard title="Sign-in rules"><p className="text-sm text-muted-foreground">Loading…</p></SectionCard>;
  if (live.error || !policy) return <SectionCard title="Sign-in rules"><p className="text-sm text-danger">{live.error ?? "Could not load the sign-in rules."}</p></SectionCard>;
  const youHaveIt = session.twoStep?.enabled ?? false;

  return <SectionCard title="Sign-in rules" description="They apply to everyone in this company, the Owner included.">
    <SettingRow label="Require two-step sign-in for everyone" description={policy.canRequireTwoStep ? (youHaveIt ? "Anyone without it is asked to set it up the next time they open Janus, and can do nothing else until they have." : "Switch it on for yourself first, in My account → Security & Sessions.") : "Only the Owner can change this."}>
      <Switch checked={policy.requireTwoStep} disabled={!policy.canRequireTwoStep || saving || (!policy.requireTwoStep && !youHaveIt)} onCheckedChange={(checked) => {
        if (checked && !window.confirm(`Require two-step sign-in? ${policy.withoutTwoStepCount} ${policy.withoutTwoStepCount === 1 ? "person has" : "people have"} not set it up and will have to before they can carry on.`)) return;
        void save({ requireTwoStep: checked }, checked ? "Two-step sign-in is now required." : "Two-step sign-in is no longer required.");
      }} />
    </SettingRow>
    <SettingRow label="Sign out devices not used for" description="A browser or phone that has not used Janus for this long must sign in again. Janus left open in a tab keeps itself signed in. Even with Never, a sign-in lasts 30 days at most.">
      <Select value={policy.idleTimeoutMinutes == null ? "never" : String(policy.idleTimeoutMinutes)} disabled={!canEdit || saving} onValueChange={(value) => void save({ idleTimeoutMinutes: value === "never" ? null : Number(value) }, "Saved.")}>
        <SelectTrigger className="w-44 shrink-0"><SelectValue /></SelectTrigger>
        <SelectContent>{IDLE.map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}</SelectContent>
      </Select>
    </SettingRow>
    <div className="mt-3 border-t border-border pt-3">
      {policy.withoutTwoStepCount === 0 ? <p className="flex items-center gap-1.5 text-sm text-muted-foreground"><ShieldCheck className="size-4 text-success" aria-hidden />Everyone in this company uses two-step sign-in.</p> : <>
        <p className="text-sm font-medium">{policy.withoutTwoStepCount} {policy.withoutTwoStepCount === 1 ? "person does" : "people do"} not use two-step sign-in yet</p>
        <ul className="mt-1 grid gap-x-4 text-sm text-muted-foreground sm:grid-cols-2">{policy.withoutTwoStep.map((item) => <li key={item.email} className="truncate">{item.name} · {item.email}</li>)}</ul>
        {policy.withoutTwoStepCount > policy.withoutTwoStep.length && <p className="mt-1 text-xs text-muted-foreground">and {policy.withoutTwoStepCount - policy.withoutTwoStep.length} more.</p>}
      </>}
    </div>
  </SectionCard>;
}

// Loopback and private ranges: what the API sees when the web app in front of it does not pass on
// the browser's address.
const PRIVATE_IP = /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|::1$|f[cd][0-9a-f]{2}:)/i;

/**
 * Approved networks: the Owner may allow sign-in to this company only from listed addresses and
 * ranges. The API refuses switching it on (or an edit while on) that would leave the Owner's own
 * address outside, so the page offers to add it.
 */
function NetworksCard() {
  const live = useApi<NetworkRules>("/security/networks");
  const rules = live.data;
  const [draft, setDraft] = React.useState<NetworkEntry[] | null>(null);
  const [saving, setSaving] = React.useState(false);
  const entries = draft ?? rules?.entries ?? [];
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(rules?.entries ?? []);

  async function save(body: { enabled?: boolean; entries?: NetworkEntry[] }, done: string) {
    setSaving(true);
    try {
      await api<NetworkRules>("/security/networks", { method: "PUT", body: JSON.stringify(body) });
      setDraft(null);
      live.reload();
      toast.success(done);
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  }
  const edit = (index: number, patch: Partial<NetworkEntry>) => setDraft(entries.map((item, at) => at === index ? { ...item, ...patch } : item));
  const cleaned = () => entries.filter((item) => item.cidr.trim()).map((item) => ({ cidr: item.cidr.trim(), label: item.label.trim() }));

  if (live.loading) return <SectionCard title="Approved networks"><p className="text-sm text-muted-foreground">Loading…</p></SectionCard>;
  if (live.error || !rules) return <SectionCard title="Approved networks"><p className="text-sm text-danger">{live.error ?? "Could not load the approved networks."}</p></SectionCard>;
  const listed = entries.some((item) => item.cidr.trim() === rules.currentIp || item.cidr.trim() === `${rules.currentIp}/${rules.currentIp.includes(":") ? 128 : 32}`);
  const full = entries.length >= rules.maxEntries;

  return <SectionCard title="Approved networks" description="Allow sign-in to this company only from your office, VPN or other listed addresses. It applies to everyone, the Owner included, and to API keys. Webhooks, form links and lead sources keep working from anywhere.">
    <SettingRow label="Only allow sign-in from these networks" description={rules.canEdit ? "Someone elsewhere is stopped at sign-in and on their next click, and told the address they are on. Your own address must be in the list first." : "Only the Owner can change this."}>
      <Switch checked={rules.enabled} disabled={!rules.canEdit || saving} onCheckedChange={(checked) => {
        if (checked && !window.confirm(`Allow sign-in only from the ${cleaned().length} listed ${cleaned().length === 1 ? "network" : "networks"}? Anyone signed in from elsewhere is stopped straight away.`)) return;
        void save(checked ? { enabled: true, entries: cleaned() } : { enabled: false }, checked ? "Sign-in is now limited to the approved networks." : "Sign-in is allowed from any network again.");
      }} />
    </SettingRow>
    <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-3 text-sm">
      <span>You are on <span className="font-mono">{rules.currentIp}</span></span>
      {rules.currentIpAllowed ? <Badge variant="success">In the saved list</Badge> : <Badge variant="neutral">Not in the saved list</Badge>}
      {rules.canEdit && !listed && <Button size="sm" variant="secondary" disabled={saving || full} onClick={() => setDraft([...entries, { cidr: rules.currentIp, label: "Added from this device" }])}><Plus className="size-3.5" />Add my current IP</Button>}
    </div>
    {rules.addressSeenByServer && PRIVATE_IP.test(rules.currentIp) && <div className="mt-2 text-xs"><p className="text-warning">Janus cannot see your real network address on this server yet, so this list cannot tell offices apart. Ask whoever hosts Janus for your company to pass on visitors&apos; real addresses.</p>
      <details className="mt-1 text-muted-foreground"><summary className="cursor-pointer">For your IT person</summary><p className="mt-1">Set JANUS_TRUSTED_PROXIES to the proxy&apos;s address and JANUS_CLIENT_IP_FROM to the header it fills (for example X-Forwarded-For) on the Janus server.</p></details></div>}
    <div className="mt-3 flex flex-col gap-2">
      {entries.length === 0 ? <p className="text-sm text-muted-foreground">No networks listed yet. Add an address like 203.0.113.7, a range like 203.0.113.0/24, or an IPv6 range like 2001:db8::/48.</p> : entries.map((item, index) => <div key={index} className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
        <Input aria-label="Address or range" placeholder="203.0.113.0/24" className="font-mono sm:w-64" value={item.cidr} disabled={!rules.canEdit || saving} maxLength={64} onChange={(event) => edit(index, { cidr: event.target.value })} />
        <Input aria-label="Label" placeholder="Head office, VPN…" className="min-w-0 flex-1" value={item.label} disabled={!rules.canEdit || saving} maxLength={60} onChange={(event) => edit(index, { label: event.target.value })} />
        {rules.canEdit && <Button size="sm" variant="ghost" aria-label={`Remove ${item.cidr || "this row"}`} disabled={saving} onClick={() => setDraft(entries.filter((_, at) => at !== index))}><Trash2 className="size-3.5" /></Button>}
      </div>)}
    </div>
    {rules.canEdit && <div className="mt-3 flex flex-wrap items-center gap-2">
      <Button size="sm" variant="ghost" disabled={saving || full} onClick={() => setDraft([...entries, { cidr: "", label: "" }])}><Plus className="size-3.5" />Add an address</Button>
      <span className="text-xs text-muted-foreground">{entries.length} of {rules.maxEntries}</span>
      {dirty && <>
        <Button size="sm" disabled={saving} onClick={() => void save({ entries: cleaned() }, "The approved networks are saved.")}>{saving ? <Loader2 className="size-3.5 animate-spin" /> : null}Save list</Button>
        <Button size="sm" variant="ghost" disabled={saving} onClick={() => setDraft(null)}>Cancel</Button>
      </>}
    </div>}
  </SectionCard>;
}

function CompanySessions() {
  const [pages, setPages] = React.useState<CompanySession[]>([]);
  const [next, setNext] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);

  const fetchPage = (before: string | null) => api<SessionsPage>(`/security/sessions?limit=100${before ? `&before=${before}` : ""}`);
  React.useEffect(() => {
    let alive = true;
    fetchPage(null)
      .then((page) => { if (alive) { setPages(page.items); setNext(page.nextBefore); } })
      .catch((problem) => { if (alive) setError(message(problem)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, []);
  async function loadMore(before: string) {
    setLoading(true);
    try {
      const page = await fetchPage(before);
      setPages((items) => [...items, ...page.items]);
      setNext(page.nextBefore);
    } catch (problem) { toast.error(message(problem)); } finally { setLoading(false); }
  }

  async function endOne(item: CompanySession) {
    if (!window.confirm(`Sign ${item.name} out of ${deviceLabel(item.device)}?`)) return;
    setBusy(item.id);
    try {
      await api(`/security/sessions/${item.id}`, { method: "DELETE" });
      setPages((items) => items.filter((row) => row.id !== item.id));
      toast.success("That device is signed out.");
    } catch (problem) { toast.error(message(problem)); } finally { setBusy(null); }
  }

  async function endAll(item: CompanySession) {
    if (!window.confirm(`Sign ${item.name} out of every device in this company? They can sign in again with their password.`)) return;
    setBusy(`all-${item.userId}`);
    try {
      const result = await api<{ message: string }>(`/security/members/${item.userId}/sign-out`, { method: "POST" });
      setPages((items) => items.filter((row) => row.userId !== item.userId || row.current));
      toast.success(result.message);
    } catch (problem) { toast.error(message(problem)); } finally { setBusy(null); }
  }

  const people = React.useMemo(() => {
    const groups = new Map<string, CompanySession[]>();
    for (const item of pages) groups.set(item.userId, [...(groups.get(item.userId) ?? []), item]);
    return [...groups.values()];
  }, [pages]);

  return <SectionCard title="Signed-in devices" description="Every browser and phone signed in to this company, by person. Sign out any device that is lost or belongs to someone who has left; switching the person off in People & Access stops them signing in again.">
    {error ? <p className="text-sm text-danger">{error}</p> : loading && pages.length === 0 ? <p className="text-sm text-muted-foreground">Loading devices…</p> : people.length === 0 ? <p className="text-sm text-muted-foreground">Nobody is signed in.</p> : <ul className="divide-y divide-border">
      {people.map((devices) => {
        const person = devices[0];
        const own = devices.some((item) => item.current);
        return <li key={person.userId} className="py-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="min-w-0 text-sm"><span className="font-medium">{person.name}</span> <span className="text-muted-foreground">· {person.email}</span> {person.twoStep ? <Badge variant="success">Two-step on</Badge> : <Badge variant="neutral">Password only</Badge>}</p>
            {devices.some((item) => !item.current) && <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void endAll(person)}>{busy === `all-${person.userId}` ? <Loader2 className="size-3.5 animate-spin" /> : <LogOut className="size-3.5" />}{own ? "Sign out my other devices" : "Sign out everywhere"}</Button>}
          </div>
          <ul className="mt-2 flex flex-col gap-1.5">{devices.map((item) => {
            const Icon = isPhone(item.device) ? Smartphone : Laptop;
            return <li key={item.id} className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <Icon className="size-3.5 shrink-0" aria-hidden />
              <span className="text-foreground">{deviceLabel(item.device)}</span>
              {item.current ? <Badge variant="success">You, now</Badge> : <span>last used {timeAgo(item.lastUsedAt)}</span>}
              {/* Several browsers of one kind are told apart by when each signed in. */}
              <span>· signed in {formatDateTime(item.createdAt, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}</span>
              <span>· IP {item.ip}</span>
              {!item.current && <Button size="sm" variant="ghost" className="h-7 px-2" disabled={busy !== null} onClick={() => void endOne(item)}>{busy === item.id ? <Loader2 className="size-3 animate-spin" /> : null}Sign out</Button>}
            </li>;
          })}</ul>
        </li>;
      })}
    </ul>}
    {next && <Button size="sm" variant="ghost" className="mt-2" disabled={loading} onClick={() => void loadMore(next)}>{loading ? "Loading…" : "Show more devices"}</Button>}
  </SectionCard>;
}
