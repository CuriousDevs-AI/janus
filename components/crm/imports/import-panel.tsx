"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Download, ExternalLink } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { Plugin } from "@/lib/api/plugins-types";
import { WORKING, type DataImport, type ImportCatalog, type ImportConnection, type ImportObject, type ImportSystem } from "@/lib/api/imports-types";
import { HealthDot, IndiaBadge } from "@/components/plugins/plugin-meta";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn, formatDateTime } from "@/lib/utils";
import { GuidedImport, downloadReport } from "./guided-import";
import { formatNumber } from "@/lib/format";

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";
const n = (value: number) => formatNumber(value);

const ZOHO_DCS: [string, string][] = [
  ["in", "India (zoho.in)"],
  ["us", "United States (zoho.com)"],
  ["eu", "Europe (zoho.eu)"],
  ["au", "Australia (zoho.com.au)"],
  ["jp", "Japan (zoho.jp)"],
  ["sa", "Saudi Arabia (zoho.sa)"],
  ["ca", "Canada (zohocloud.ca)"],
  ["cn", "China (zoho.com.cn)"],
];
const LSQ_HOSTS: [string, string][] = [
  ["api-in21.leadsquared.com", "India (Mumbai) · api-in21"],
  ["api.leadsquared.com", "Singapore · api"],
  ["api-us11.leadsquared.com", "United States · api-us11"],
];

/**
 * Plugins → Bring your data: one old system's way in (a file with its saved template, or a direct
 * pull for Zoho CRM, HubSpot and LeadSquared), its connected accounts and the import history.
 */
export function ImportPanel({ plugin, crms, onChanged }: { plugin: Plugin; crms: CrmWorkspace[]; onChanged: () => void }) {
  const catalog = useApi<ImportCatalog>("/imports/catalog");
  const system: ImportSystem | undefined = catalog.data?.systems.find((s) => s.plugin === plugin.key);
  const history = useApi<DataImport[]>(system ? `/imports${system.key === "generic" ? "" : `?system=${system.key}`}` : null);
  const accounts = useApi<ImportConnection[]>(system?.api ? `/imports/connections?plugin=${plugin.key}` : null);
  const [open, setOpen] = useState<{ importId: string | null } | null>(null);
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();

  // Back from "Sign in with Zoho / HubSpot": say how it went, once.
  useEffect(() => {
    const connected = params.get("import_connected");
    const failed = params.get("import_error");
    if (!connected && !failed) return;
    if (connected) toast.success(`${plugin.name} is connected. Choose what to import.`);
    if (failed) toast.error(failed);
    const next = new URLSearchParams(params.toString());
    next.delete("import_connected");
    next.delete("import_error");
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
    accounts.reload();
    onChanged();
  }, [params, pathname, router, plugin.name, accounts, onChanged]);

  // Keep the history fresh while something runs.
  const running = (history.data ?? []).some((i) => WORKING.includes(i.status));
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => history.reload(), 4000);
    return () => clearInterval(timer);
  }, [running, history]);

  const reload = () => { history.reload(); accounts.reload(); onChanged(); };
  if (catalog.error) return <p role="alert" className="text-sm text-danger">{catalog.error}</p>;
  if (!system) return <p role="status" className="text-sm text-muted-foreground">Loading…</p>;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>{plugin.category}</span>
          {plugin.india && <IndiaBadge />}
          <span>· {plugin.plugAndPlay}</span>
        </div>
        <p className="text-sm">{plugin.summary}</p>
        {plugin.note && <p className="text-xs text-muted-foreground">{plugin.note}</p>}
      </div>

      {system.api && (
        <section className="flex flex-col gap-3">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Connect and import</h3>
          {(accounts.data ?? []).map((account) => (
            <AccountCard key={account.id} account={account} system={system} crms={crms} onFetched={(id) => { setOpen({ importId: id }); reload(); }} onChanged={reload} />
          ))}
          {system.apiAvailable ? (
            system.api === "oauth" ? <SignIn plugin={plugin} /> : <LeadSquaredForm onConnected={reload} />
          ) : (
            <p className="border border-dashed border-border bg-surface-2 p-3 text-xs leading-relaxed text-muted-foreground">{system.apiNote}</p>
          )}
          {plugin.docsUrl && (
            <a href={plugin.docsUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 self-start text-xs text-accent hover:underline">
              {plugin.name}&apos;s API documentation <ExternalLink className="size-3" />
            </a>
          )}
        </section>
      )}

      <section className="flex flex-col gap-3">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Import from file</h3>
        {system.exportSteps.length > 0 && (
          <ol className="list-decimal space-y-1 pl-4 text-xs text-muted-foreground">
            {system.exportSteps.map((step) => <li key={step}>{step}</li>)}
          </ol>
        )}
        <Button className="self-start" variant={system.api ? "secondary" : "default"} onClick={() => setOpen({ importId: null })}>
          Import a {system.key === "generic" ? "" : `${system.name} `}file
        </Button>
      </section>

      <section className="flex flex-col gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Import history</h3>
        {history.loading && !history.data && <p role="status" className="text-xs text-muted-foreground">Loading…</p>}
        {history.data?.length === 0 && <p className="text-xs text-muted-foreground">Nothing imported{system.key === "generic" ? "" : ` from ${system.name}`} yet.</p>}
        {(history.data ?? []).map((item) => (
          <HistoryRow key={item.id} item={item} onOpen={() => setOpen({ importId: item.id })} />
        ))}
      </section>

      <GuidedImport
        open={open !== null}
        onOpenChange={(next) => { if (!next) { setOpen(null); reload(); } }}
        system={system.key}
        importId={open?.importId ?? null}
        onDone={reload}
      />
    </div>
  );
}

function HistoryRow({ item, onOpen }: { item: DataImport; onOpen: () => void }) {
  const totals = item.counts.reduce((s, c) => ({ made: s.made + c.created + c.merged, failed: s.failed + c.errors, skipped: s.skipped + c.skipped }), { made: 0, failed: 0, skipped: 0 });
  const tone = item.status === "failed" ? "text-danger" : item.status === "completed_with_errors" ? "text-warning" : WORKING.includes(item.status) ? "text-accent" : "text-muted-foreground";
  return (
    <div className="flex flex-wrap items-start gap-2 border border-border p-2.5 text-xs">
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium">{item.fileName || item.systemName} <span className="font-normal text-muted-foreground">· {item.systemName}</span></p>
        <p className="text-muted-foreground">
          {item.createdBy ?? "Someone"} · {formatDateTime(item.createdAt)}{item.crmName ? ` · ${item.crmName}` : ""}
        </p>
        <p className={tone}>
          {item.statusLabel}
          {item.status === "importing" && item.rowsTotal > 0 && ` · ${Math.round((item.rowsDone / item.rowsTotal) * 100)}%`}
          {(item.counts.length > 0 && item.status !== "importing") && ` · ${n(totals.made)} in, ${n(totals.skipped)} skipped, ${n(totals.failed)} failed`}
          {item.status === "undone" && item.undo && ` · ${n(item.undo.deleted)} removed${item.undo.kept ? `, ${n(item.undo.kept)} kept` : ""}`}
        </p>
        {item.error && <p className="text-danger">{item.error}</p>}
      </div>
      <div className="flex flex-wrap gap-1">
        {item.counts.length > 0 && (
          <Button size="sm" variant="ghost" aria-label="Download the report" onClick={() => void downloadReport(item.id).catch((e) => toast.error(message(e)))}>
            <Download className="size-3.5" />
          </Button>
        )}
        <Button size="sm" variant="secondary" onClick={onOpen}>{item.canUndo ? "Open · undo" : "Open"}</Button>
      </div>
    </div>
  );
}

function SignIn({ plugin }: { plugin: Plugin }) {
  const [dc, setDc] = useState("in");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const zoho = plugin.key === "zoho_crm";
  async function go() {
    setBusy(true);
    try {
      const { url } = await api<{ url: string }>(`/imports/oauth/${plugin.key}/start`, {
        method: "POST",
        body: JSON.stringify({ dc, label: label.trim() || null }),
      });
      window.location.assign(url);
    } catch (e) {
      toast.error(message(e));
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        {zoho && (
          <div className="grid gap-1.5">
            <Label htmlFor="zoho-dc">Where your Zoho account is</Label>
            <select id="zoho-dc" className={selectClass} value={dc} onChange={(e) => setDc(e.target.value)}>
              {ZOHO_DCS.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
            </select>
            <p className="text-[11px] text-muted-foreground">Your Zoho address ends in .in for India. Janus follows Zoho if you sign in to another one.</p>
          </div>
        )}
        <div className="grid gap-1.5">
          <Label htmlFor="oauth-label">Name (optional)</Label>
          <Input id="oauth-label" value={label} maxLength={120} placeholder={`${plugin.name} – head office`} onChange={(e) => setLabel(e.target.value)} />
        </div>
      </div>
      <p className="text-[11px] text-muted-foreground">Sign in as an admin of {plugin.name} so Janus can read every record. Janus only reads; it never changes anything in {plugin.name}.</p>
      <Button className="self-start" disabled={busy} onClick={() => void go()}>{busy ? "Opening…" : `Sign in with ${plugin.name.replace(" CRM", "")}`}</Button>
    </div>
  );
}

function LeadSquaredForm({ onConnected }: { onConnected: () => void }) {
  const [host, setHost] = useState(LSQ_HOSTS[0][0]);
  const [other, setOther] = useState("");
  const [accessKey, setAccessKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api("/imports/connections/leadsquared", {
        method: "POST",
        body: JSON.stringify({
          host: host === "other" ? other.trim() : host,
          accessKey: accessKey.trim(),
          secretKey: secretKey.trim(),
          opportunityEvent: code.trim() || null,
          label: label.trim() || null,
        }),
      });
      setAccessKey(""); setSecretKey(""); setCode("");
      toast.success("LeadSquared is connected. Choose what to import.");
      onConnected();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="lsq-host">API host (your region)</Label>
          <select id="lsq-host" className={selectClass} value={host} onChange={(e) => setHost(e.target.value)}>
            {LSQ_HOSTS.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
            <option value="other">Another host…</option>
          </select>
          {host === "other" && <Input aria-label="API host" value={other} placeholder="api-xx1.leadsquared.com" onChange={(e) => setOther(e.target.value)} required />}
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="lsq-label">Name (optional)</Label>
          <Input id="lsq-label" value={label} maxLength={120} placeholder="LeadSquared – admissions" onChange={(e) => setLabel(e.target.value)} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="lsq-access">Access Key</Label>
          <Input id="lsq-access" value={accessKey} autoComplete="off" required minLength={8} onChange={(e) => setAccessKey(e.target.value)} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="lsq-secret">Secret Key</Label>
          <Input id="lsq-secret" type="password" value={secretKey} autoComplete="off" required minLength={8} onChange={(e) => setSecretKey(e.target.value)} />
        </div>
        <div className="grid gap-1.5 sm:col-span-2">
          <Label htmlFor="lsq-code">Opportunity type code (optional, for opportunities)</Label>
          <Input id="lsq-code" value={code} inputMode="numeric" pattern="\d{1,8}" placeholder="12000" onChange={(e) => setCode(e.target.value)} />
          <p className="text-[11px] text-muted-foreground">LeadSquared → Settings → Opportunities → Opportunity Type, the Code column. Keys are in Settings → API and Webhooks; use an admin&apos;s keys. They are stored encrypted and sent only in headers.</p>
        </div>
      </div>
      <Button className="self-start" disabled={busy}>{busy ? "Checking the keys…" : "Connect LeadSquared"}</Button>
    </form>
  );
}

function AccountCard({ account, system, crms, onFetched, onChanged }: {
  account: ImportConnection;
  system: ImportSystem;
  crms: CrmWorkspace[];
  onFetched: (importId: string) => void;
  onChanged: () => void;
}) {
  const choices = system.objects;
  const [objects, setObjects] = useState<ImportObject[]>(choices.filter((o) => o !== "activities"));
  const active = crms.filter((c) => c.active);
  const [chosen, setCrmId] = useState<string | null>(null);
  const crmId = chosen ?? active.find((c) => c.isDefault)?.id ?? active[0]?.id ?? "";
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const labels: Record<ImportObject, string> = { companies: "Companies", customers: "Customers", leads: "Leads", deals: system.key === "leadsquared" ? "Opportunities" : "Deals", activities: "Activities and notes" };

  async function fetchNow() {
    setBusy(true);
    try {
      const made = await api<DataImport>(`/imports/connections/${account.id}/fetch`, {
        method: "POST",
        body: JSON.stringify({ objects, crmId: crmId ? Number(crmId) : null }),
      });
      onFetched(made.id);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function disconnect() {
    setBusy(true);
    try {
      await api(`/imports/connections/${account.id}/disconnect`, { method: "POST" });
      toast.success(`${account.label} is disconnected. What was imported stays.`);
      onChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }
  const off = account.status === "disconnected";
  return (
    <div className="flex flex-col gap-3 border border-border p-3">
      <div className="flex items-start gap-2">
        <HealthDot health={account.health} className="mt-1.5" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">{account.label}</p>
          <p className="text-xs text-muted-foreground">{account.detail} · {account.healthReason}</p>
          {account.lastEventAt && <p className="text-[11px] text-muted-foreground">Last import {formatDateTime(account.lastEventAt)}</p>}
        </div>
      </div>
      {!off && (
        <>
          <fieldset className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
            <legend className="mb-1 text-xs font-medium">What to import</legend>
            {choices.map((o) => (
              <label key={o} className="inline-flex items-center gap-1.5">
                <input type="checkbox" checked={objects.includes(o)} onChange={(e) => setObjects((cur) => (e.target.checked ? [...cur, o] : cur.filter((x) => x !== o)))} />
                {labels[o]}
              </label>
            ))}
          </fieldset>
          {active.length > 1 && (
            <div className="grid max-w-xs gap-1.5">
              <Label htmlFor={`fetch-crm-${account.id}`}>Into</Label>
              <select id={`fetch-crm-${account.id}`} className={selectClass} value={crmId} onChange={(e) => setCrmId(e.target.value)}>
                {active.map((c) => <option key={c.id} value={c.id}>{c.name}{c.isDefault ? " (default)" : ""}</option>)}
              </select>
            </div>
          )}
          <p className="text-[11px] text-muted-foreground">Janus fetches everything first; then you check the columns, owners and stages, and a dry run, before anything is written.</p>
        </>
      )}
      <div className={cn("flex flex-wrap gap-2", off && "opacity-80")}>
        {!off && <Button size="sm" disabled={busy || objects.length === 0} onClick={() => void fetchNow()}>{busy ? "Starting…" : "Import now"}</Button>}
        {!off && !confirming && <Button size="sm" variant="ghost" onClick={() => setConfirming(true)}>Disconnect</Button>}
        {confirming && (
          <>
            <span className="text-xs">Disconnect {account.label}? Janus forgets the sign-in{system.key === "leadsquared" ? " and keys" : " and asks the provider to revoke it"}; imported records stay.</span>
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>Keep it</Button>
            <Button size="sm" variant="destructive" disabled={busy} onClick={() => void disconnect()}>Disconnect</Button>
          </>
        )}
      </div>
    </div>
  );
}
