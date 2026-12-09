"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { AlertTriangle, BookOpen, Check, Copy, KeyRound, Loader2, Plus, RotateCcw, Send, Trash2, Webhook } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { SectionCard } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { timeAgo } from "@/lib/stores/session-store";

export type Choice = { id: string; label: string };
export type DevelopersOverview = { baseUrl: string; docsUrl: string; openapiUrl: string; scopes: Choice[]; events: Choice[]; ratePerMinute: number; https: boolean };
type ApiKey = { id: string; name: string; prefix: string; scopes: string[]; status: "active" | "expired" | "revoked"; actsFor: string; expiresAt: string | null; revokedAt: string | null; lastUsedAt: string | null; createdAt: string };
type Endpoint = { id: string; url: string; description: string; events: string[]; status: "active" | "disabled"; failureStreak: number; disabledReason: string | null; disabledAt: string | null; createdAt: string; last: { at: string; event: string; status: string; responseCode: number | null } | null; waiting: number };
type Delivery = { id: string; eventId: string; event: string; test: boolean; status: "pending" | "delivered" | "failed"; attempts: number; responseCode: number | null; error: string | null; createdAt: string; lastAttemptAt: string | null; nextAttemptAt: string | null; deliveredAt: string | null; payload: unknown };
type DeliveryPage = { items: Delivery[]; nextBefore: string | null };

const has = (permissions: string[], permission: string) => permissions.includes("*") || permissions.includes(permission);
const AREAS = [["leads", "Leads"], ["deals", "Deals"], ["customers", "Customers"], ["tasks", "Tasks and activities"], ["quotes", "Quotes"]] as const;
const EXPIRY = [["never", "Never"], ["30", "In 30 days"], ["90", "In 90 days"], ["365", "In 1 year"]] as const;
const when = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

/**
 * Business → Developers / API: keys for the public REST API and webhooks that call the
 * company's own systems. Admins only (settings:manage), as the server requires.
 */
export function DeveloperSettings() {
  const session = useSession();
  const allowed = has(session.permissions, "settings:manage");
  const overview = useApi<DevelopersOverview>(allowed ? "/developers/overview" : null);
  return <div className="mx-auto flex max-w-[1100px] flex-col">
    <PageHeader
      title="Developers / API"
      description="Connect your own software to Janus: API keys let it read and change CRM records, and webhooks tell it the moment something happens."
      actions={allowed ? <Button size="sm" variant="secondary" asChild><Link href="/business/api-docs?workspace=business"><BookOpen />API docs</Link></Button> : null}
    />
    <div className="flex flex-col gap-4 px-4 pb-10 sm:px-6">
      {!allowed ? <SectionCard><p className="text-sm text-muted-foreground">Only the Owner and admins can manage API keys and webhooks.</p></SectionCard> : <>
        <KeysCard overview={overview.data} />
        <WebhooksCard overview={overview.data} />
      </>}
    </div>
  </div>;
}

export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [done, setDone] = React.useState(false);
  return <Button size="sm" variant="secondary" onClick={() => {
    void navigator.clipboard?.writeText(value).then(() => { setDone(true); setTimeout(() => setDone(false), 1500); }, () => toast.error("Could not copy. Select the text and copy it."));
  }}>{done ? <Check /> : <Copy />}{done ? "Copied" : label}</Button>;
}

function SecretOnce({ title, value, onDone }: { title: string; value: string; onDone: () => void }) {
  return <div className="mb-4 border border-warning/40 bg-warning-muted p-3">
    <p className="flex items-center gap-1.5 text-sm font-medium"><AlertTriangle className="size-4 text-warning" aria-hidden />{title}</p>
    <p className="mt-1 text-xs text-muted-foreground">Copy it now and keep it somewhere safe, such as your server&apos;s secret settings. Janus does not show it again.</p>
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <code className="min-w-0 flex-1 break-all border border-border bg-surface-2 px-2 py-1.5 font-mono text-xs">{value}</code>
      <CopyButton value={value} />
      <Button size="sm" variant="ghost" onClick={onDone}>I have saved it</Button>
    </div>
  </div>;
}

function statusBadge(status: ApiKey["status"]) {
  if (status === "active") return <Badge variant="success">Active</Badge>;
  if (status === "expired") return <Badge variant="neutral">Expired</Badge>;
  return <Badge variant="danger">Revoked</Badge>;
}

function KeysCard({ overview }: { overview?: DevelopersOverview }) {
  const live = useApi<ApiKey[]>("/developers/keys");
  const [adding, setAdding] = React.useState(false);
  const [name, setName] = React.useState("");
  const [scopes, setScopes] = React.useState<string[]>(["leads:read"]);
  const [expiry, setExpiry] = React.useState<string>("never");
  const [busy, setBusy] = React.useState<string | null>(null);
  const [secret, setSecret] = React.useState<string | null>(null);
  const labels = new Map((overview?.scopes ?? []).map((item) => [item.id, item.label]));
  // The server lists only the scopes this person's role allows; a key never does more than they may.
  const offered = (scope: string) => !overview || labels.has(scope);
  const chosen = scopes.filter(offered);

  const toggle = (scope: string, on: boolean) => setScopes((current) => {
    let next = on ? [...new Set([...current, scope])] : current.filter((item) => item !== scope);
    // Changing records needs reading them too.
    const [area, kind] = scope.split(":");
    if (on && kind === "write") next = [...new Set([...next, `${area}:read`])];
    if (!on && kind === "read") next = next.filter((item) => item !== `${area}:write`);
    return next;
  });

  async function create() {
    setBusy("create");
    try {
      const expiresAt = expiry === "never" ? null : new Date(Date.now() + Number(expiry) * 86400000).toISOString();
      const made = await api<ApiKey & { key: string }>("/developers/keys", { method: "POST", body: JSON.stringify({ name: name.trim(), scopes: chosen, expiresAt }) });
      setSecret(made.key);
      setAdding(false);
      setName("");
      setScopes(["leads:read"]);
      setExpiry("never");
      live.reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }

  async function revoke(key: ApiKey) {
    if (!window.confirm(`Revoke "${key.name}"? Anything using it stops working straight away. This cannot be undone.`)) return;
    setBusy(key.id);
    try {
      await api(`/developers/keys/${key.id}/revoke`, { method: "POST" });
      live.reload();
      toast.success("The key is revoked.");
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }

  const keys = live.data ?? [];
  return <SectionCard
    title="API keys"
    description={`Each key can read or change only the areas you tick, with no more reach than the person who made it: fields their role hides stay hidden from the key too. It stops working if that person leaves. Up to ${overview?.ratePerMinute ?? 120} requests a minute per key.`}
    action={!adding ? <Button size="sm" onClick={() => setAdding(true)}><Plus />New key</Button> : null}
  >
    {secret && <SecretOnce title="Your new API key" value={secret} onDone={() => setSecret(null)} />}
    {adding && <div className="mb-4 flex flex-col gap-3 border border-border p-3">
      <label className="flex flex-col gap-1 text-sm"><span className="font-medium">Name</span>
        <Input value={name} maxLength={120} placeholder="Tally sync, website, ERP…" onChange={(event) => setName(event.target.value)} />
      </label>
      <div className="text-sm">
        <p className="font-medium">What it may do</p>
        {overview && labels.size === 0 ? <p className="mt-1 text-xs text-muted-foreground">Your role has no access to CRM &amp; Sales records, so a key you make could not read or change any. Ask an admin.</p> : null}
        <div className="mt-1 grid gap-2 sm:grid-cols-3">
          {AREAS.filter(([area]) => offered(`${area}:read`) || offered(`${area}:write`)).map(([area, title]) => <div key={area} className="border border-border p-2">
            <p className="text-xs font-semibold">{title}</p>
            {(["read", "write"] as const).filter((kind) => offered(`${area}:${kind}`)).map((kind) => {
              const scope = `${area}:${kind}`;
              return <label key={scope} className="mt-1.5 flex items-center gap-2 text-xs">
                <Checkbox checked={scopes.includes(scope)} onCheckedChange={(checked) => toggle(scope, checked === true)} />
                {labels.get(scope) ?? scope}
              </label>;
            })}
          </div>)}
        </div>
      </div>
      <label className="flex flex-col gap-1 text-sm sm:w-56"><span className="font-medium">Expires</span>
        <Select value={expiry} onValueChange={setExpiry}>
          <SelectTrigger><SelectValue /></SelectTrigger>
          <SelectContent>{EXPIRY.map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}</SelectContent>
        </Select>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={busy !== null || !name.trim() || chosen.length === 0} onClick={() => void create()}>{busy === "create" ? <Loader2 className="animate-spin" /> : <KeyRound />}Make key</Button>
        <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => setAdding(false)}>Cancel</Button>
      </div>
    </div>}
    {live.loading ? <p className="text-sm text-muted-foreground">Loading keys…</p> : live.error ? <p className="text-sm text-danger">{live.error}</p> : keys.length === 0 ? <p className="text-sm text-muted-foreground">No API keys yet. Make one for each system that connects, so you can revoke one without stopping the others.</p> : <ul className="divide-y divide-border">
      {keys.map((key) => <li key={key.id} className="flex flex-wrap items-start justify-between gap-2 py-3">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 text-sm"><span className="font-medium">{key.name}</span><code className="font-mono text-xs text-muted-foreground">{key.prefix}…</code>{statusBadge(key.status)}</p>
          <div className="mt-1 flex flex-wrap gap-1">{key.scopes.map((scope) => <Badge key={scope} variant="outline">{labels.get(scope) ?? scope}</Badge>)}</div>
          <p className="mt-1 text-xs text-muted-foreground">
            Made {when(key.createdAt)} by {key.actsFor} · {key.lastUsedAt ? `last used ${timeAgo(key.lastUsedAt)}` : "never used"}
            {key.revokedAt ? ` · revoked ${when(key.revokedAt)}` : key.expiresAt ? ` · ${key.status === "expired" ? "expired" : "expires"} ${when(key.expiresAt)}` : " · does not expire"}
          </p>
        </div>
        {key.status === "active" && <Button size="sm" variant="destructive" disabled={busy !== null} onClick={() => void revoke(key)}>{busy === key.id ? <Loader2 className="animate-spin" /> : null}Revoke</Button>}
      </li>)}
    </ul>}
  </SectionCard>;
}

function deliveryBadge(item: { status: string; responseCode: number | null }) {
  const code = item.responseCode ? ` · ${item.responseCode}` : "";
  if (item.status === "delivered") return <Badge variant="success">Delivered{code}</Badge>;
  if (item.status === "pending") return <Badge variant="warning">Will retry{code}</Badge>;
  return <Badge variant="danger">Failed{code}</Badge>;
}

function WebhooksCard({ overview }: { overview?: DevelopersOverview }) {
  const live = useApi<Endpoint[]>("/developers/webhooks");
  const [adding, setAdding] = React.useState(false);
  const [url, setUrl] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [events, setEvents] = React.useState<string[]>(["lead.created"]);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [secret, setSecret] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState<string | null>(null);
  const choices = overview?.events ?? [];
  const labels = new Map(choices.map((item) => [item.id, item.label]));

  async function run<T>(id: string, work: () => Promise<T>, done?: string) {
    setBusy(id);
    try {
      const result = await work();
      live.reload();
      if (done) toast.success(done);
      return result;
    } catch (error) { toast.error(message(error)); return undefined; } finally { setBusy(null); }
  }

  async function create() {
    const made = await run("create", () => api<Endpoint & { secret: string }>("/developers/webhooks", { method: "POST", body: JSON.stringify({ url: url.trim(), description: description.trim(), events }) }));
    if (made) { setSecret(made.secret); setAdding(false); setUrl(""); setDescription(""); setEvents(["lead.created"]); }
  }

  async function test(endpoint: Endpoint) {
    const result = await run(endpoint.id, () => api<Delivery>(`/developers/webhooks/${endpoint.id}/test`, { method: "POST" }));
    if (!result) return;
    if (result.status === "delivered") toast.success(`The test was delivered (HTTP ${result.responseCode}).`);
    else toast.error(`The test was not delivered: ${result.error ?? "no answer"}`);
    setOpen(endpoint.id);
  }

  const endpoints = live.data ?? [];
  return <SectionCard
    title="Webhooks"
    description="Janus sends a signed POST to your https address when the events you choose happen. A busy or unreachable address is tried again for about 9 hours; after 20 failures in a row the webhook is switched off and you are told."
    action={!adding ? <Button size="sm" onClick={() => setAdding(true)}><Plus />Add webhook</Button> : null}
  >
    {secret && <SecretOnce title="The webhook's signing secret" value={secret} onDone={() => setSecret(null)} />}
    {adding && <div className="mb-4 flex flex-col gap-3 border border-border p-3">
      <label className="flex flex-col gap-1 text-sm"><span className="font-medium">Address (https)</span>
        <Input value={url} maxLength={2000} placeholder="https://erp.example.in/janus-events" className="font-mono" onChange={(event) => setUrl(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1 text-sm"><span className="font-medium">Note (optional)</span>
        <Input value={description} maxLength={200} placeholder="Sends new leads to our ERP" onChange={(event) => setDescription(event.target.value)} />
      </label>
      <div className="text-sm">
        <p className="font-medium">Events</p>
        <div className="mt-1 grid gap-1.5 sm:grid-cols-2">{choices.map((item) => <label key={item.id} className="flex items-center gap-2 text-xs">
          <Checkbox checked={events.includes(item.id)} onCheckedChange={(checked) => setEvents((current) => checked === true ? [...new Set([...current, item.id])] : current.filter((value) => value !== item.id))} />
          <code className="font-mono">{item.id}</code><span className="text-muted-foreground">{item.label}</span>
        </label>)}</div>
      </div>
      <p className="text-xs text-muted-foreground">Only addresses on the public internet: Janus never calls private, office or local network addresses.</p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={busy !== null || !url.trim() || events.length === 0} onClick={() => void create()}>{busy === "create" ? <Loader2 className="animate-spin" /> : <Webhook />}Add webhook</Button>
        <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => setAdding(false)}>Cancel</Button>
      </div>
    </div>}
    {live.loading ? <p className="text-sm text-muted-foreground">Loading webhooks…</p> : live.error ? <p className="text-sm text-danger">{live.error}</p> : endpoints.length === 0 ? <p className="text-sm text-muted-foreground">No webhooks yet.</p> : <ul className="divide-y divide-border">
      {endpoints.map((endpoint) => <li key={endpoint.id} className="py-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            <p className="flex flex-wrap items-center gap-2 text-sm"><code className="break-all font-mono text-xs">{endpoint.url}</code>{endpoint.status === "active" ? <Badge variant="success">On</Badge> : <Badge variant="danger">Off</Badge>}</p>
            {endpoint.description && <p className="mt-0.5 text-xs text-muted-foreground">{endpoint.description}</p>}
            <div className="mt-1 flex flex-wrap gap-1">{endpoint.events.map((ev) => <Badge key={ev} variant="outline" title={labels.get(ev)}>{ev}</Badge>)}</div>
            <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              {endpoint.last ? <>Last: {endpoint.last.event} {timeAgo(endpoint.last.at)} {deliveryBadge(endpoint.last)}</> : "Nothing sent yet."}
              {endpoint.waiting > 0 && <span>· {endpoint.waiting} waiting</span>}
              {endpoint.status === "active" && endpoint.failureStreak > 0 && <span className="text-warning">· {endpoint.failureStreak} failed in a row</span>}
            </p>
            {endpoint.status === "disabled" && endpoint.disabledReason && <p className="mt-1 flex items-start gap-1.5 text-xs text-danger"><AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />{endpoint.disabledReason}</p>}
          </div>
          <div className="flex flex-wrap gap-1.5">
            <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void test(endpoint)}>{busy === endpoint.id ? <Loader2 className="animate-spin" /> : <Send />}Send test</Button>
            <Button size="sm" variant="ghost" onClick={() => setOpen(open === endpoint.id ? null : endpoint.id)}>{open === endpoint.id ? "Hide log" : "Delivery log"}</Button>
            <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void run(endpoint.id, () => api(`/developers/webhooks/${endpoint.id}`, { method: "PATCH", body: JSON.stringify({ enabled: endpoint.status !== "active" }) }), endpoint.status === "active" ? "The webhook is switched off." : "The webhook is switched on.")}>{endpoint.status === "active" ? "Switch off" : "Switch on"}</Button>
            <Button size="sm" variant="ghost" disabled={busy !== null} onClick={async () => {
              if (!window.confirm("Make a new signing secret? The current one stops working at once, so update your receiver straight after.")) return;
              const made = await run(endpoint.id, () => api<{ secret: string }>(`/developers/webhooks/${endpoint.id}/rotate-secret`, { method: "POST" }));
              if (made) setSecret(made.secret);
            }}><RotateCcw />New secret</Button>
            <Button size="sm" variant="ghost" aria-label={`Delete ${endpoint.url}`} disabled={busy !== null} onClick={() => {
              if (!window.confirm(`Delete the webhook to ${endpoint.url}? Its delivery log is deleted too. This cannot be undone.`)) return;
              void run(endpoint.id, () => api(`/developers/webhooks/${endpoint.id}`, { method: "DELETE" }), "The webhook is deleted.");
            }}><Trash2 /></Button>
          </div>
        </div>
        {open === endpoint.id && <DeliveryLog endpoint={endpoint} />}
      </li>)}
    </ul>}
  </SectionCard>;
}

function DeliveryLog({ endpoint }: { endpoint: Endpoint }) {
  const [items, setItems] = React.useState<Delivery[]>([]);
  const [next, setNext] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [shown, setShown] = React.useState<string | null>(null);
  const [refresh, setRefresh] = React.useState(0);
  const path = (before: string | null) => `/developers/webhooks/${endpoint.id}/deliveries?limit=25${before ? `&before=${before}` : ""}`;
  // Reloads when the endpoint's latest delivery changes (a test was just sent) or after Send again.
  const lastKey = endpoint.last?.at ?? "";
  React.useEffect(() => {
    let alive = true;
    api<DeliveryPage>(`/developers/webhooks/${endpoint.id}/deliveries?limit=25`)
      .then((page) => { if (alive) { setItems(page.items); setNext(page.nextBefore); } })
      .catch((error) => { if (alive) toast.error(message(error)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [endpoint.id, lastKey, refresh]);

  async function older(before: string) {
    setLoading(true);
    try {
      const page = await api<DeliveryPage>(path(before));
      setItems((current) => [...current, ...page.items]);
      setNext(page.nextBefore);
    } catch (error) { toast.error(message(error)); } finally { setLoading(false); }
  }

  async function resend(item: Delivery) {
    try {
      await api(`/developers/webhooks/${endpoint.id}/deliveries/${item.id}/retry`, { method: "POST" });
      toast.success("It will be sent again shortly.");
      setRefresh((value) => value + 1);
    } catch (error) { toast.error(message(error)); }
  }

  return <div className="mt-3 border border-border">
    {loading && items.length === 0 ? <p className="p-3 text-xs text-muted-foreground">Loading the log…</p> : items.length === 0 ? <p className="p-3 text-xs text-muted-foreground">Nothing sent to this address yet. Use Send test to try it.</p> : <ul className="divide-y divide-border">
      {items.map((item) => <li key={item.id} className="p-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <code className="font-mono">{item.event}</code>{item.test && <Badge variant="info">Test</Badge>}{deliveryBadge(item)}
          <span className="text-muted-foreground">{timeAgo(item.lastAttemptAt ?? item.createdAt)} · {item.attempts} {item.attempts === 1 ? "try" : "tries"}</span>
          {item.status === "pending" && item.nextAttemptAt && <span className="text-muted-foreground">· next try {new Date(item.nextAttemptAt).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}</span>}
          <span className="ml-auto flex gap-1">
            <Button size="sm" variant="ghost" className="h-6 px-2" onClick={() => setShown(shown === item.id ? null : item.id)}>{shown === item.id ? "Hide body" : "Body"}</Button>
            {item.status === "failed" && !item.test && endpoint.status === "active" && <Button size="sm" variant="ghost" className="h-6 px-2" onClick={() => void resend(item)}>Send again</Button>}
          </span>
        </div>
        {item.error && <p className="mt-1 text-danger">{item.error}</p>}
        {shown === item.id && <pre className="mt-2 max-h-64 overflow-auto border border-border bg-surface-2 p-2 font-mono text-[11px]">{JSON.stringify(item.payload, null, 2)}</pre>}
      </li>)}
    </ul>}
    {next && <Button size="sm" variant="ghost" className="m-1" disabled={loading} onClick={() => void older(next)}>{loading ? "Loading…" : "Older deliveries"}</Button>}
  </div>;
}
