"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { MarketplaceConnected, MarketplaceDetails, Plugin, PluginConnection, PluginConnectionSecret } from "@/lib/api/plugins-types";
import { ForwardingHelp } from "@/components/chat/connect-number";
import { SecretValue } from "@/components/lead-sources/secret-value";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatDateTime } from "@/lib/utils";

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";
/** What the backend writes in the guided email when it does not know the URL (it is shown once). */
const URL_PLACEHOLDER = "(make a new URL in Janus → Plugins and paste it here)";

const BACKFILL: Record<string, number[]> = { indiamart: [7, 30, 90, 365], tradeindia: [2, 7, 30, 90] };

interface Keys { crmKey: string; userId: string; profileId: string; key: string }
const noKeys: Keys = { crmKey: "", userId: "", profileId: "", key: "" };

function credentialsFor(plugin: string, keys: Keys) {
  if (plugin === "indiamart") return { crmKey: keys.crmKey.trim() || null };
  if (plugin === "tradeindia") return { userId: keys.userId.trim(), profileId: keys.profileId.trim(), key: keys.key.trim() };
  return null;
}

function KeyFields({ plugin, keys, onChange, required }: { plugin: string; keys: Keys; onChange: (k: Keys) => void; required: boolean }) {
  if (plugin === "indiamart") {
    return (
      <div className="grid gap-1.5">
        <Label htmlFor="im-key">Pull API key{required ? "" : " (optional, recommended)"}</Label>
        <Input id="im-key" type="password" autoComplete="off" value={keys.crmKey} maxLength={200} required={required} onChange={(e) => onChange({ ...keys, crmKey: e.target.value })} />
        <p className="text-[11px] text-muted-foreground">
          Lead Manager → ⋮ → Import/Export Leads → Pull API → Generate Key. IndiaMART emails it to your primary address. Making a new key in IndiaMART stops the old one.
        </p>
      </div>
    );
  }
  if (plugin !== "tradeindia") return null;
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      <div className="grid gap-1.5">
        <Label htmlFor="ti-user">User ID</Label>
        <Input id="ti-user" required value={keys.userId} maxLength={40} onChange={(e) => onChange({ ...keys, userId: e.target.value })} />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="ti-profile">Profile ID</Label>
        <Input id="ti-profile" required value={keys.profileId} maxLength={40} onChange={(e) => onChange({ ...keys, profileId: e.target.value })} />
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="ti-key">Key</Label>
        <Input id="ti-key" type="password" autoComplete="off" required value={keys.key} maxLength={200} onChange={(e) => onChange({ ...keys, key: e.target.value })} />
      </div>
      <p className="text-[11px] text-muted-foreground sm:col-span-3">TradeIndia → My profile → Inquiries &amp; Contacts → My Inquiry API.</p>
    </div>
  );
}

function BackfillSelect({ plugin, value, onChange, id }: { plugin: string; value: number; onChange: (n: number) => void; id: string }) {
  const options = BACKFILL[plugin];
  if (!options) return null;
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>Bring in past leads from the last</Label>
      <select id={id} className={selectClass} value={value} onChange={(e) => onChange(Number(e.target.value))}>
        {options.map((d) => <option key={d} value={d}>{d === 365 ? "year" : `${d} days`}</option>)}
      </select>
      <p className="text-[11px] text-muted-foreground">
        {plugin === "indiamart"
          ? "IndiaMART allows one call every 5 minutes, a week at a time, so a year takes about four and a half hours. New leads keep arriving by push meanwhile."
          : "One day per call, about a minute apart."}
      </p>
    </div>
  );
}

/** Connect a marketplace account: keys where the provider has them, else its own URL and email. */
export function MarketplaceConnect({ plugin, crms, onConnected }: { plugin: Plugin; crms: CrmWorkspace[]; onConnected: () => void }) {
  const [label, setLabel] = useState("");
  const [keys, setKeys] = useState<Keys>(noKeys);
  const [days, setDays] = useState(7);
  const [crmId, setCrmId] = useState(() => crms.find((c) => c.isDefault)?.id ?? crms[0]?.id ?? "");
  const [busy, setBusy] = useState(false);
  const [made, setMade] = useState<MarketplaceConnected | null>(null);
  const placeholder = plugin.fields.find((f) => f.key === "label")?.placeholder || plugin.name;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await api<MarketplaceConnected>("/plugins/marketplaces/connections", {
        method: "POST",
        body: JSON.stringify({
          plugin: plugin.key,
          label: label.trim() || plugin.name,
          crmId: crmId ? Number(crmId) : null,
          credentials: credentialsFor(plugin.key, keys),
          backfillDays: days,
        }),
      });
      setMade(result);
      setLabel("");
      setKeys(noKeys);
      toast.success(`${result.label} is connected.`);
      onConnected();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  if (made) {
    return (
      <div className="flex flex-col gap-3 border border-success/40 bg-success-muted/30 p-3">
        <p className="text-sm font-medium">{made.label} is connected.</p>
        <WaysIn details={made.marketplace} url={made.callbackUrl} />
        <Button size="sm" variant="ghost" className="self-start" onClick={() => setMade(null)}>Connect another</Button>
      </div>
    );
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-1.5">
        <Label htmlFor="mp-label">Name</Label>
        <Input id="mp-label" value={label} maxLength={120} placeholder={placeholder} onChange={(e) => setLabel(e.target.value)} />
        <p className="text-[11px] text-muted-foreground">One account per login, e.g. one per branch. Each gets its own URL and its own source label.</p>
      </div>
      <KeyFields plugin={plugin.key} keys={keys} onChange={setKeys} required={plugin.key === "tradeindia"} />
      {(plugin.key === "tradeindia" || (plugin.key === "indiamart" && keys.crmKey.trim())) && (
        <BackfillSelect plugin={plugin.key} value={days} onChange={setDays} id="mp-days" />
      )}
      {crms.length > 0 && (
        <div className="grid gap-1.5">
          <Label htmlFor="mp-crm">Switch it on for</Label>
          <select id="mp-crm" className={selectClass} value={crmId} onChange={(e) => setCrmId(e.target.value)}>
            {crms.filter((c) => c.active).map((crm) => <option key={crm.id} value={crm.id}>{crm.name}{crm.isDefault ? " (default)" : ""}</option>)}
          </select>
          <p className="text-[11px] text-muted-foreground">More CRMs, who gets the leads and the starting stage are set in CRM &amp; Sales → Lead Sources. A repeat enquiry from a known customer joins their open lead.</p>
        </div>
      )}
      <Button className="self-start" disabled={busy}>{busy ? "Connecting…" : `Connect ${plugin.name}`}</Button>
    </form>
  );
}

function GuidedEmailBox({ email, url }: { email: { subject: string; body: string }; url: string | null }) {
  const body = url ? email.body.replace(URL_PLACEHOLDER, url) : email.body;
  const mailto = `mailto:?subject=${encodeURIComponent(email.subject)}&body=${encodeURIComponent(body)}`;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs font-medium">Email for your account manager</p>
      <SecretValue title={email.subject} value={body} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" asChild><a href={mailto}>Open in your mail app</a></Button>
      </div>
      <p className="text-[11px] text-muted-foreground">
        Send it from the email address registered with the portal. Their staff finish the setup (usually a few working days, on a paid package); Janus cannot switch it on by itself. The account says Working once the first lead arrives.
      </p>
    </div>
  );
}

/** The URL, email and forwarding steps for a just-made (or just-renewed) account. */
function WaysIn({ details, url }: { details: MarketplaceDetails; url: string | null }) {
  return (
    <div className="flex flex-col gap-3">
      {details.plugin === "indiamart" && url && (
        <div className="flex flex-col gap-2">
          <SecretValue title="URL to paste in IndiaMART (keep it private)" value={url} once />
          <ol className="list-decimal space-y-1 pl-4 text-xs text-muted-foreground">
            <li>seller.indiamart.com → Lead Manager → ⋮ → Import/Export Leads → Push API.</li>
            <li>Choose Other, enter Janus as the platform and paste this URL.</li>
            <li>Confirm with the OTP sent to your primary mobile. Use IndiaMART&apos;s test button: a 200 reply means it works.</li>
          </ol>
        </div>
      )}
      {details.guided && details.guidedEmail && (
        <>
          {url && details.plugin === "justdial" && <SecretValue title="This account's URL (keep it private)" value={url} once />}
          <GuidedEmailBox email={details.guidedEmail} url={url} />
        </>
      )}
      {details.email && url && <ForwardingHelp address={url} />}
      {details.pull && details.pollEnabled && (
        <p className="text-xs text-muted-foreground">Janus is fetching past leads now, within the provider&apos;s limits. Each lead is added once, however it arrives.</p>
      )}
    </div>
  );
}

function when(iso: string | null) {
  return iso ? formatDateTime(iso) : "never";
}

/** A connected marketplace account: how leads are arriving, the pull key, fetch now, a new URL. */
export function MarketplaceDetailsPanel({ connection, onChanged }: { connection: PluginConnection; onChanged: () => void }) {
  const details = useApi<MarketplaceDetails>(`/plugins/marketplaces/${connection.id}`);
  const [keys, setKeys] = useState<Keys>(noKeys);
  const [editingKey, setEditingKey] = useState(false);
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const [fresh, setFresh] = useState<string | null>(null);
  const d = details.data;

  async function run<T>(action: () => Promise<T>, done?: string) {
    setBusy(true);
    try {
      const result = await action();
      if (done) toast.success(done);
      details.reload();
      onChanged();
      return result;
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  if (details.error) return <p role="alert" className="text-xs text-danger">{details.error}</p>;
  if (!d) return <p role="status" className="text-xs text-muted-foreground">Loading…</p>;
  const base = `/plugins/marketplaces/${connection.id}`;
  const live = connection.status !== "disconnected";
  return (
    <div className="flex flex-col gap-3">
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        {d.push && (<><dt className="text-muted-foreground">Push</dt><dd>{d.pushed} received · last {when(d.pushedAt)}</dd></>)}
        {d.email && (<><dt className="text-muted-foreground">Forwarded emails</dt><dd>{d.emails} read · last {when(d.emailedAt)}{d.unmapped > 0 && <span className="text-warning"> · {d.unmapped} marked “Check mapping”</span>}</dd></>)}
        {d.pull && (
          <>
            <dt className="text-muted-foreground">Pull key</dt>
            <dd>{d.pollEnabled ? (d.keyHint ?? "Saved") : "Not added"}</dd>
            {d.pollEnabled && (
              <>
                <dt className="text-muted-foreground">Fetched</dt>
                <dd>{d.pulled} new · last answer {when(d.lastOkAt)}{d.nextAt && ` · next ${formatDateTime(d.nextAt)}`}</dd>
                {d.backfillPercent !== null && d.backfillPercent < 100 && (
                  <><dt className="text-muted-foreground">Past leads</dt><dd>{d.backfillPercent}% fetched{d.reachedAt && `, up to ${formatDateTime(d.reachedAt)}`}</dd></>
                )}
                {d.blockedUntil && (<><dt className="text-muted-foreground">Paused</dt><dd className="text-warning">The provider asked Janus to wait until {formatDateTime(d.blockedUntil)}.</dd></>)}
                {d.keyAliveUntil && (<><dt className="text-muted-foreground">Key kept alive</dt><dd>IndiaMART expires a key unused for 7 days; used last {when(d.lastOkAt)}.</dd></>)}
              </>
            )}
          </>
        )}
        {d.intakeHint && (<><dt className="text-muted-foreground">URL</dt><dd className="break-all">{d.intakeHint}</dd></>)}
      </dl>
      {d.problem && <p className="text-xs text-danger">{d.problem}</p>}
      {d.plugin === "indiamart" && d.pull && !d.pollEnabled && (
        <p className="text-xs text-muted-foreground">Add your Pull API key to bring in past leads and fill any gap in the push.</p>
      )}
      {d.plugin === "tradeindia" && (
        <p className="text-xs text-muted-foreground">Beta: confirm with TradeIndia. If fetching stops working, forward TradeIndia&apos;s enquiry emails to an “Other portal (email)” account meanwhile.</p>
      )}

      {live && d.pull && (
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap gap-2">
            {d.pollEnabled && (
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(() => api(`${base}/fetch`, { method: "POST", body: "{}" }), "Janus will fetch as soon as the provider's limits allow.")}>
                Fetch now
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setEditingKey((v) => !v)}>{d.pollEnabled ? "Change the key" : "Add the key"}</Button>
            {d.plugin === "indiamart" && d.pollEnabled && (
              <Button size="sm" variant="ghost" disabled={busy}
                onClick={() => { if (confirm("Remove the pull key? Leads keep arriving by push, but gaps are no longer filled.")) void run(() => api(`${base}/credentials`, { method: "PUT", body: JSON.stringify({ credentials: { crmKey: null } }) }), "Key removed."); }}>
                Remove the key
              </Button>
            )}
          </div>
          {editingKey && (
            <form className="flex flex-col gap-2 border border-border p-2" onSubmit={(e) => {
              e.preventDefault();
              void run(() => api(`${base}/credentials`, { method: "PUT", body: JSON.stringify({ credentials: credentialsFor(d.plugin, keys), backfillDays: d.pollEnabled ? null : days }) }), "Key saved.").then(() => { setEditingKey(false); setKeys(noKeys); });
            }}>
              <KeyFields plugin={d.plugin} keys={keys} onChange={setKeys} required />
              {!d.pollEnabled && <BackfillSelect plugin={d.plugin} value={days} onChange={setDays} id={`days-${d.connectionId}`} />}
              <Button size="sm" className="self-start" disabled={busy}>Save the key</Button>
            </form>
          )}
          {d.pollEnabled && d.maxBackfillDays && (
            <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void run(() => api(`${base}/fetch`, { method: "POST", body: JSON.stringify({ backfillDays: days }) }), "Janus will fetch the older leads, a window at a time."); }}>
              <div className="min-w-40"><BackfillSelect plugin={d.plugin} value={days} onChange={setDays} id={`older-${d.connectionId}`} /></div>
              <Button size="sm" variant="secondary" disabled={busy}>Fetch older leads</Button>
            </form>
          )}
        </div>
      )}

      {live && (d.push || d.email) && (
        <div className="flex flex-col gap-2">
          <Button size="sm" variant="secondary" className="self-start" disabled={busy}
            onClick={() => { if (confirm("Make a new URL? The old one stops working at once; paste the new one where the old one was (IndiaMART, your forwarder, or send the email again).")) void run(async () => setFresh((await api<PluginConnectionSecret>(`/plugins/connections/${connection.id}/rotate-secret`, { method: "POST" })).callbackUrl), "New URL made."); }}>
            {d.guided ? "Make a new URL and email" : "Make a new URL"}
          </Button>
          {fresh && <WaysIn details={d} url={fresh} />}
          {!fresh && d.guided && d.guidedEmail && <GuidedEmailBox email={d.guidedEmail} url={null} />}
        </div>
      )}
    </div>
  );
}
