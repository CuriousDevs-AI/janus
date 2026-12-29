"use client";
import { useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { CheckCircle2, ExternalLink, XCircle } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { APIKey, CrmWorkspace, WhatsAppConnection } from "@/lib/api/types";
import type { Plugin, PluginConnection, PluginConnectionSecret, TestResult } from "@/lib/api/plugins-types";
import { ConnectNumber } from "@/components/chat/connect-number";
import { NumbersManager } from "@/components/chat/numbers-manager";
import { GuidedImport } from "@/components/crm/imports/guided-import";
import { SecretValue } from "@/components/lead-sources/secret-value";
import { WebFormsSection } from "@/components/crm/web-forms-section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { cn, formatDateTime } from "@/lib/utils";
import { FAMILY, FamilyConnect, FamilyConnection } from "./forms-family";
import { META_PURPOSE, MetaConnect, MetaPages } from "./meta-connect";
import { AVAILABILITY_LABEL, HEALTH_LABEL, HealthDot, IndiaBadge } from "./plugin-meta";
import { ALERTS, AlertConnect, AlertEvents } from "./alerts";
import { SigningKey } from "./signing-key";
import { MarketplaceConnect, MarketplaceDetailsPanel } from "./marketplace";
import { SyncLog } from "./sync-log";
import { CallSettingsPanel, MailStatusLine, WebhookDocs } from "./account-extras";
import { EmailConnect } from "./email-connect";

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";

const AUTH_WORDS: Record<string, string> = {
  header: "Send the token in the X-Janus-Token header.",
  url_token: "The token is part of the URL, because this provider cannot send headers. Janus never writes it to its logs.",
  hmac: "Sign each request with the signing secret (X-Janus-Signature).",
  signed: "Janus checks the signature on everything that arrives here.",
  google_key: "Paste the key as the Google Key in the lead form's webhook settings.",
  api_key: "Send Authorization: Bearer <key> with an Idempotency-Key header.",
  origin: "Only the website addresses below may send this form.",
};

/** One plugin: its connected accounts (health, sync log, test, rename, disconnect) and how to connect another. */
export function PluginPanel({
  plugin,
  connections,
  crms,
  onChanged,
}: {
  plugin: Plugin;
  connections: PluginConnection[];
  crms: CrmWorkspace[];
  onChanged: () => void;
}) {
  const chat = plugin.methods.some((m) => m.method === "number");
  const numbers = useApi<WhatsAppConnection[]>(chat ? "/whatsapp/numbers" : null);
  const live = connections.filter((c) => c.status !== "disconnected");
  const reload = () => { onChanged(); numbers.reload(); };
  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>{plugin.category}</span>
          {plugin.india && <IndiaBadge />}
          <span>· {plugin.plugAndPlay}</span>
          <span className={cn("ml-auto font-medium", plugin.availability === "available" ? "text-success" : "text-muted-foreground")}>
            {AVAILABILITY_LABEL[plugin.availability]}
          </span>
        </div>
        <p className="text-sm">{plugin.summary}</p>
      </div>

      {plugin.availability !== "available" && (
        <p className="border border-dashed border-border bg-surface-2 p-3 text-xs leading-relaxed text-muted-foreground">
          {plugin.availabilityNote || plugin.note || "Not connectable yet."}
        </p>
      )}

      {plugin.key === "website_form" && plugin.availability === "available" && (
        <section className="flex flex-col gap-2" aria-labelledby="janus-forms">
          <h3 id="janus-forms" className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Janus forms</h3>
          <p className="text-xs text-muted-foreground">
            A form Janus keeps for you: choose its fields and thank-you page, then paste its HTML on your site. It works without JavaScript.
            To use a form you already have instead, connect it under {connections.length ? "Connect another" : "Connect"} below.
          </p>
          <WebFormsSection canWrite onChanged={onChanged} />
        </section>
      )}

      {connections.length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Connected accounts ({live.length})
          </h3>
          {connections.map((connection) => (
            <ConnectionCard
              key={connection.id}
              connection={connection}
              number={numbers.data?.find((n) => n.id === connection.numberId)}
              onChanged={reload}
            />
          ))}
        </section>
      )}

      {plugin.availability === "available" && (
        <section className="flex flex-col gap-3">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            {connections.length ? "Connect another" : "Connect"}
          </h3>
          {plugin.steps.length > 0 && (
            <ol className="list-decimal space-y-1 pl-4 text-xs text-muted-foreground">
              {plugin.steps.map((step) => <li key={step}>{step}</li>)}
            </ol>
          )}
          {plugin.note && <p className="text-xs text-muted-foreground">{plugin.note}</p>}
          {plugin.docsUrl && (
            <a href={plugin.docsUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 self-start text-xs text-accent hover:underline">
              {plugin.name}&apos;s own setup guide <ExternalLink className="size-3" />
            </a>
          )}
          {plugin.page ? (
            <p className="text-xs text-muted-foreground">
              A calendar belongs to one person, so each person connects their own.{" "}
              <Link href={plugin.page} className="text-accent hover:underline">Open My account → Calendar</Link>
            </p>
          ) : ALERTS.has(plugin.key) ? (
            <AlertConnect plugin={plugin} onConnected={reload} />
          ) : plugin.key === "email_inbox" ? (
            <EmailConnect first={connections.length === 0} onConnected={reload} />
          ) : chat ? (
            <>
              {plugin.methods.filter((m) => !m.available && m.reason).map((m) => (
                <p key={m.method} className="text-xs text-muted-foreground">{m.reason}</p>
              ))}
              <ConnectNumber
                first={connections.length === 0}
                onConnected={reload}
                initialWay={plugin.methods.find((m) => m.method === "oauth")?.available ? "facebook" : "provider"}
                ways={["facebook", "provider", "meta"]}
              />
            </>
          ) : plugin.category === "Marketplaces" ? (
            <MarketplaceConnect plugin={plugin} crms={crms} onConnected={reload} />
          ) : FAMILY.has(plugin.key) ? (
            <FamilyConnect plugin={plugin} crms={crms} />
          ) : META_PURPOSE[plugin.key] ? (
            <MetaConnect purpose={META_PURPOSE[plugin.key]} again={connections.length > 0} />
          ) : plugin.methods.some((m) => m.method === "upload") ? (
            <UploadForm crms={crms} onDone={reload} />
          ) : (
            <ConnectForm plugin={plugin} crms={crms} onConnected={reload} automation={plugin.category === "Automation tools"} />
          )}
        </section>
      )}
    </div>
  );
}

function CrmSelect({ crms, value, onChange, id }: { crms: CrmWorkspace[]; value: string; onChange: (v: string) => void; id: string }) {
  const active = crms.filter((c) => c.active);
  return (
    <select id={id} className={selectClass} value={value} onChange={(e) => onChange(e.target.value)}>
      {active.map((crm) => <option key={crm.id} value={crm.id}>{crm.name}{crm.isDefault ? " (default)" : ""}</option>)}
    </select>
  );
}

function ConnectForm({ plugin, crms, onConnected, automation }: { plugin: Plugin; crms: CrmWorkspace[]; onConnected: () => void; automation: boolean }) {
  const [label, setLabel] = useState("");
  const [origins, setOrigins] = useState("");
  const [crmId, setCrmId] = useState(() => crms.find((c) => c.isDefault)?.id ?? crms[0]?.id ?? "");
  const [busy, setBusy] = useState(false);
  const [made, setMade] = useState<PluginConnectionSecret | null>(null);
  const labelField = plugin.fields.find((f) => f.key === "label");
  const originsField = plugin.fields.find((f) => f.kind === "origins");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await api<PluginConnectionSecret>("/plugins/connections", {
        method: "POST",
        body: JSON.stringify({
          plugin: plugin.key,
          label: label.trim() || plugin.name,
          origins: origins.split(/[\s,]+/).map((o) => o.trim()).filter(Boolean),
          crmId: crmId ? Number(crmId) : null,
        }),
      });
      setMade(result);
      setLabel("");
      setOrigins("");
      toast.success(result.endpoint?.keyFromProvider ? `Now paste the key from ${result.pluginName}.` : `${result.label} is connected.`);
      onConnected();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  if (made) return <ConnectedResult made={made} automation={automation} onAnother={() => setMade(null)} onChanged={onConnected} />;
  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-1.5">
        <Label htmlFor="plugin-label">{labelField?.label ?? "Name"}</Label>
        <Input id="plugin-label" value={label} maxLength={120} placeholder={labelField?.placeholder || plugin.name} onChange={(e) => setLabel(e.target.value)} />
      </div>
      {originsField && (
        <div className="grid gap-1.5">
          <Label htmlFor="plugin-origins">{originsField.label}</Label>
          <Textarea id="plugin-origins" rows={2} required value={origins} placeholder={originsField.placeholder} onChange={(e) => setOrigins(e.target.value)} />
          {originsField.help && <p className="text-[11px] text-muted-foreground">{originsField.help}</p>}
        </div>
      )}
      {crms.length > 0 && plugin.workspaces.length > 0 && (
        <div className="grid gap-1.5">
          <Label htmlFor="plugin-crm">Switch it on for</Label>
          <CrmSelect id="plugin-crm" crms={crms} value={crmId} onChange={setCrmId} />
          <p className="text-[11px] text-muted-foreground">More CRMs, the owner rule and the stage are set in CRM &amp; Sales → Lead Sources.</p>
        </div>
      )}
      <Button className="self-start" disabled={busy}>{busy ? "Connecting…" : `Connect ${plugin.name}`}</Button>
    </form>
  );
}

function ConnectedResult({ made, automation, onAnother, onChanged }: { made: PluginConnectionSecret; automation: boolean; onAnother: () => void; onChanged: () => void }) {
  const [keySaved, setKeySaved] = useState(false);
  const auth = made.endpoint?.auth ?? "";
  return (
    <div className="flex flex-col gap-3 border border-success/40 bg-success-muted/30 p-3">
      <p className="text-sm font-medium">{made.endpoint?.keyFromProvider && !keySaved ? `${made.label}: one step left.` : `${made.label} is connected.`}</p>
      {made.callbackUrl && <SecretValue title={auth === "url_token" ? "URL to paste (includes the token)" : "URL to paste"} value={made.callbackUrl} once={auth === "url_token"} />}
      {made.secret && (
        <SecretValue
          title={made.secretKind === "api_key" ? "API key" : made.secretKind === "signing_secret" ? "Signing secret" : auth === "google_key" ? "Google Key" : "Token (X-Janus-Token)"}
          value={made.secret}
          once
        />
      )}
      {made.endpoint?.keyFromProvider && <SigningKey connectionId={made.id} name={made.pluginName} saved={keySaved} onSaved={() => { setKeySaved(true); onChanged(); }} />}
      {AUTH_WORDS[auth] && <p className="text-xs text-muted-foreground">{AUTH_WORDS[auth]}</p>}
      {made.endpoint?.kind === "embed" && <EmbedSnippet sourceId={made.endpoint.sourceId} />}
      {automation && made.endpoint?.ingestUrl && <WebhookDocs url={made.endpoint.ingestUrl} auth={auth} secret={made.secret} />}
      {made.category === "Telephony" && <p className="text-xs text-muted-foreground">Open the account below to choose which calls make a lead{made.plugin === "exotel" || made.plugin === "tata_tele" ? " and add API keys for the call log" : ""}.</p>}
      <Button size="sm" variant="ghost" className="self-start" onClick={onAnother}>Connect another</Button>
    </div>
  );
}

function UploadForm({ crms, onDone }: { crms: CrmWorkspace[]; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [crmId, setCrmId] = useState(() => crms.find((c) => c.isDefault)?.id ?? crms[0]?.id ?? "");
  return (
    <div className="flex flex-col gap-3 border border-border p-3">
      {crms.length > 1 && (
        <div className="grid gap-1.5">
          <Label htmlFor="upload-crm">Import into</Label>
          <CrmSelect id="upload-crm" crms={crms} value={crmId} onChange={setCrmId} />
        </div>
      )}
      <Button className="self-start" onClick={() => setOpen(true)}>Import a file</Button>
      <GuidedImport open={open} onOpenChange={setOpen} object="leads" crmId={crmId || null} onDone={onDone} />
    </div>
  );
}

function EmbedSnippet({ sourceId }: { sourceId: string }) {
  const embed = useApi<{ html: string }>(`/sources/${sourceId}/embed`);
  if (embed.error) return <p role="alert" className="text-xs text-danger">{embed.error}</p>;
  if (!embed.data) return <p role="status" className="text-xs text-muted-foreground">Loading the snippet…</p>;
  return <SecretValue title="Snippet for your website" value={embed.data.html} />;
}

function ApiKeys({ sourceId }: { sourceId: string }) {
  const keys = useApi<APIKey[]>(`/sources/${sourceId}/keys`);
  const [name, setName] = useState("");
  const [fresh, setFresh] = useState("");
  async function run(action: () => Promise<void>) {
    try { await action(); keys.reload(); } catch (error) { toast.error(message(error)); }
  }
  return (
    <div className="flex flex-col gap-2">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            const made = await api<APIKey>(`/sources/${sourceId}/keys`, { method: "POST", body: JSON.stringify({ name: name.trim() || "Key", scopes: ["leads:ingest"] }) });
            setFresh(made.key ?? "");
            setName("");
          });
        }}
      >
        <div className="grid gap-1">
          <Label htmlFor={`key-${sourceId}`}>New key name</Label>
          <Input id={`key-${sourceId}`} value={name} maxLength={120} placeholder="Mobile app" onChange={(e) => setName(e.target.value)} />
        </div>
        <Button size="sm" variant="secondary">Create key</Button>
      </form>
      {fresh && <SecretValue title="API key" value={fresh} once />}
      {keys.data?.map((key) => (
        <div key={key.id} className="flex items-center justify-between gap-2 border-t border-border pt-2 text-xs">
          <span>{key.name} · {key.prefix}… · {key.revokedAt ? "Revoked" : "Active"}</span>
          {!key.revokedAt && (
            <Button size="sm" variant="ghost" onClick={() => { if (confirm(`Revoke ${key.name}? Anything using it stops at once.`)) void run(async () => { await api(`/sources/${sourceId}/keys/${key.id}`, { method: "DELETE" }); }); }}>
              Revoke
            </Button>
          )}
        </div>
      ))}
    </div>
  );
}

function ConnectionCard({ connection, number, onChanged }: { connection: PluginConnection; number?: WhatsAppConnection; onChanged: () => void }) {
  const family = FAMILY.has(connection.plugin);
  // Back from signing in with Google or Typeform: this account opens to finish its setup.
  const [open, setOpen] = useState(() => family && typeof window !== "undefined" && new URLSearchParams(window.location.search).get("setup") === connection.id);
  const [renaming, setRenaming] = useState(false);
  const [label, setLabel] = useState(connection.label);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState<TestResult | null>(null);
  const [rotated, setRotated] = useState<PluginConnectionSecret | null>(null);
  const [importing, setImporting] = useState(false);
  const base = `/plugins/connections/${connection.id}`;
  const endpoint = connection.endpoint;
  const chat = connection.numberId !== null;
  const alerts = ALERTS.has(connection.plugin);
  const payments = connection.category === "Finance";
  const feedsCrm = !alerts && !payments;
  const onIn = connection.routes.filter((r) => r.enabled).map((r) => r.crmName);

  async function run<T>(action: () => Promise<T>, done?: string) {
    setBusy(true);
    try {
      const result = await action();
      if (done) toast.success(done);
      onChanged();
      return result;
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="border border-border">
      <button type="button" onClick={() => setOpen((v) => !v)} className="flex w-full items-start gap-2 p-3 text-left hover:bg-surface-2">
        <HealthDot health={connection.health} className="mt-1.5" />
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium">{connection.label}</span>
          <span className="block text-xs text-muted-foreground">
            <span className="sr-only">{HEALTH_LABEL[connection.health]}: </span>{connection.healthReason}
          </span>
          <span className="block text-[11px] text-muted-foreground">
            {connection.lastEventAt && `Last received ${formatDateTime(connection.lastEventAt)} · `}
            {!alerts && <>{connection.received7d} in 7 days</>}
            {connection.failed7d > 0 && <span className="text-danger"> · {connection.failed7d} failed</span>}
            {feedsCrm && <>{" · "}{onIn.length ? `On in ${onIn.join(", ")}` : "Not on in any CRM"}</>}
          </span>
        </span>
        <span className="text-xs text-accent">{open ? "Close" : "Open"}</span>
      </button>
      {open && (
        <div className="flex flex-col gap-4 border-t border-border p-3">
          {connection.lastError && (
            <p className="text-xs text-danger">Last error{connection.lastErrorAt ? ` (${formatDateTime(connection.lastErrorAt)})` : ""}: {connection.lastError}</p>
          )}
          {connection.tokenExpiresAt && <p className="text-xs text-muted-foreground">Sign-in expires {formatDateTime(connection.tokenExpiresAt)}.</p>}

          {connection.plugin === "email_inbox" && <MailStatusLine connectionId={connection.id} />}
          {alerts && connection.status !== "disconnected" && <AlertEvents connectionId={connection.id} />}
          {chat && number && <NumbersManager numbers={[number]} onChanged={onChanged} />}
          {connection.category === "Marketplaces" && <MarketplaceDetailsPanel connection={connection} onChanged={onChanged} />}
          {family && <FamilyConnection connection={connection} onChanged={onChanged} />}
          {connection.category === "Telephony" && connection.status !== "disconnected" && <CallSettingsPanel connection={connection} />}
          {connection.plugin === "meta_lead_ads" && connection.status !== "disconnected" && (
            <MetaPages connectionId={connection.id} onChanged={onChanged} />
          )}
          {META_PURPOSE[connection.plugin] && (connection.status === "disconnected" || connection.health === "needs_attention") && (
            <MetaConnect purpose={META_PURPOSE[connection.plugin]} again />
          )}
          {endpoint?.kind === "webhook" && endpoint.ingestUrl && connection.category !== "Marketplaces" && (
            <div className="flex flex-col gap-2">
              <SecretValue title="URL to paste" value={endpoint.ingestUrl} />
              <p className="text-xs text-muted-foreground">
                {AUTH_WORDS[endpoint.auth]}{!endpoint.keyFromProvider && ` The ${endpoint.auth === "signed" ? "secret" : "token"} is shown only when connecting or when you make a new one.`}
              </p>
              {endpoint.keyFromProvider ? (
                <SigningKey connectionId={connection.id} name={connection.pluginName} saved={endpoint.keySaved} onSaved={onChanged} />
              ) : <Button size="sm" variant="secondary" className="self-start" disabled={busy}
                onClick={() => { if (confirm(`Make a new ${endpoint.auth === "signed" ? "secret" : "token"}? The old one stops working at once; paste the new one in the provider straight away.`)) void run(async () => setRotated(await api<PluginConnectionSecret>(`${base}/rotate-secret`, { method: "POST" })), endpoint.auth === "signed" ? "New secret made." : "New token made."); }}>
                Make a new {endpoint.auth === "signed" ? "secret" : "token"}
              </Button>}
              {rotated?.secret && <SecretValue title={rotated.secretKind === "signing_secret" ? "New signing secret" : "New token"} value={rotated.secret} once />}
              {rotated?.callbackUrl && endpoint.auth === "url_token" && <SecretValue title="New URL to paste" value={rotated.callbackUrl} once />}
              {connection.category === "Automation tools" && <WebhookDocs url={endpoint.ingestUrl} auth={endpoint.auth} secret={rotated?.secret} />}
            </div>
          )}
          {endpoint?.kind === "embed" && (endpoint.allowedOrigins.length > 0
            ? <><p className="text-xs text-muted-foreground">Allowed: {endpoint.allowedOrigins.join(", ")}</p><EmbedSnippet sourceId={endpoint.sourceId} /></>
            : <p className="text-xs text-muted-foreground">A Janus web form. Change its fields, thank-you page and HTML under Janus forms above.</p>)}
          {endpoint?.kind === "api_key" && endpoint.ingestUrl && (
            <><SecretValue title="URL to post to" value={endpoint.ingestUrl} /><p className="text-xs text-muted-foreground">{AUTH_WORDS.api_key}</p><ApiKeys sourceId={endpoint.sourceId} /></>
          )}
          {endpoint?.kind === "csv" && (
            <>
              <Button size="sm" variant="secondary" className="self-start" onClick={() => setImporting(true)}>Import another file</Button>
              <GuidedImport open={importing} onOpenChange={setImporting} object="leads" crmId={connection.routes[0]?.crmId ?? null} onDone={onChanged} />
            </>
          )}

          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(async () => setTest(await api<TestResult>(`${base}/test`, { method: "POST", body: "{}" })))}>{alerts ? "Send a test message" : "Test"}</Button>
            {!chat && feedsCrm && endpoint?.kind !== "csv" && connection.status !== "disconnected" && (
              <Button size="sm" variant="secondary" disabled={busy}
                onClick={() => void run(async () => setTest(await api<TestResult>(`${base}/test`, { method: "POST", body: JSON.stringify({ sendTestLead: true }) })), "Test lead sent. It shows below in a few seconds.")}>
                Send a test lead
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setRenaming((v) => !v)}>Rename</Button>
            {connection.status === "disconnected" ? (
              !chat && !family && !META_PURPOSE[connection.plugin] && <Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(() => api(`${base}/reconnect`, { method: "POST" }), "Reconnected.")}>Reconnect</Button>
            ) : (
              <Button size="sm" variant="destructive" onClick={() => setConfirming(true)}>Disconnect</Button>
            )}
          </div>
          {renaming && (
            <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void run(() => api(base, { method: "PATCH", body: JSON.stringify({ label }) }), "Renamed.").then(() => setRenaming(false)); }}>
              <Input aria-label="New name" value={label} maxLength={120} onChange={(e) => setLabel(e.target.value)} className="max-w-xs" />
              <Button size="sm">Save</Button>
            </form>
          )}
          {test && (
            <ul className="flex flex-col gap-1 border border-border p-2 text-xs">
              {test.checks.map((check) => (
                <li key={check.name} className="flex items-start gap-1.5">
                  {check.ok ? <CheckCircle2 className="mt-px size-3.5 text-success" /> : <XCircle className="mt-px size-3.5 text-danger" />}
                  <span><span className="font-medium">{check.name}:</span> {check.detail}</span>
                </li>
              ))}
            </ul>
          )}
          {feedsCrm && <p className="text-xs text-muted-foreground">
            Which CRMs it feeds, who gets the leads and the starting stage are set per CRM in{" "}
            <Link href="/lead-sources?workspace=crm-sales" className="text-accent hover:underline">Open Lead Sources in CRM &amp; Sales</Link>.
          </p>}
          {!alerts && <SyncLog connectionId={connection.id} onChanged={onChanged} what={payments ? "payment" : "lead"} />}
        </div>
      )}
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Disconnect {connection.label}?</DialogTitle>
            <DialogDescription>
              {alerts ? "No more alerts are sent to this channel. Reconnect it whenever you like." : payments ? "No more payments are recorded from it. Payments already on invoices and the sync log stay." : <>Nothing more is received from it{chat ? " and no replies can be sent" : ""}. Leads, chats and the sync log stay, and its CRM settings are kept for when you connect it again.</>}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirming(false)}>Keep it</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void run(() => api(`${base}/disconnect`, { method: "POST" }), "Disconnected.").then(() => setConfirming(false))}>Disconnect</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
