"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { AlertTriangle, ClipboardList, Clock, Plug, RefreshCw, Settings2 } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { WebFormsSection } from "@/components/crm/web-forms-section";
import { PageHeader } from "@/components/shared/page-header";
import { StatTile } from "@/components/shared/stat-tile";
import { HEALTH_LABEL, HealthDot, pluginIcon } from "@/components/plugins/plugin-meta";
import { RouteSettings } from "@/components/plugins/route-settings";
import { Button } from "@/components/ui/button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace, SourceMetrics } from "@/lib/api/types";
import type { PluginCategory, PluginConnection, PluginRoute } from "@/lib/api/plugins-types";
import { can } from "@/lib/permissions";
import { cn, formatDateTime } from "@/lib/utils";
import { formatNumber } from "@/lib/format";

type Tab = "sources" | "web-forms";

/** Lead sources most Indian sales teams look for first: shown when not connected yet. */
const WANTED = ["indiamart", "justdial", "meta_lead_ads", "google_ads", "whatsapp", "website_form", "exotel", "google_sheets"];

/**
 * CRM & Sales → Lead Sources: the switchboard. Accounts are connected once in Business Management
 * → Plugins; here each one is switched on for a CRM, with its pipeline, stage, owner rule, label,
 * mapping, filters and what a repeat enquiry does.
 */
export default function LeadSourcesPage() {
  const session = useSession();
  const manager = can(session, "sources:manage");
  const allowed = manager && Boolean(session.user.email_verified_at);
  const [tab, setTab] = useState<Tab>("sources");
  const catalog = useApi<PluginCategory[]>("/plugins/catalog");
  const connections = useApi<PluginConnection[]>(allowed ? "/plugins/connections" : null);
  const routes = useApi<PluginRoute[]>(allowed ? "/plugins/routes" : null);
  const crms = useApi<CrmWorkspace[]>("/crm-workspaces");
  const metrics = useApi<SourceMetrics>(allowed ? "/sources/metrics" : null);
  const activeCrms = useMemo(() => (crms.data ?? []).filter((c) => c.active), [crms.data]);
  const defaultCrm = activeCrms.find((c) => c.isDefault)?.id ?? activeCrms[0]?.id ?? "";
  const [picked, setPicked] = useState<string | null>(null);
  const crmId = picked ?? defaultCrm;
  const crmName = activeCrms.find((c) => c.id === crmId)?.name ?? "this CRM";
  const [editing, setEditing] = useState<PluginRoute | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const plugins = useMemo(() => (catalog.data ?? []).flatMap((c) => c.plugins), [catalog.data]);
  const leadPlugins = new Set(plugins.filter((p) => p.workspaces.includes("crm_sales")).map((p) => p.key));
  const accounts = (connections.data ?? []).filter((c) => leadPlugins.has(c.plugin));
  const allRoutes = routes.data ?? [];
  const routeFor = (connection: PluginConnection) =>
    allRoutes.find((r) => r.connectionId === connection.id && (r.crmId ?? defaultCrm) === crmId);
  const onHere = accounts.filter((c) => routeFor(c)?.enabled);
  const connectedKeys = new Set(accounts.filter((c) => c.status !== "disconnected").map((c) => c.plugin));
  const missing = WANTED.map((key) => plugins.find((p) => p.key === key)).filter((p) => p && !connectedKeys.has(p.key));
  const reload = () => { connections.reload(); routes.reload(); metrics.reload(); catalog.reload(); };

  async function toggle(connection: PluginConnection, on: boolean) {
    const route = routeFor(connection);
    setBusy(connection.id);
    try {
      if (route) {
        await api(`/plugins/routes/${route.id}`, { method: "PATCH", body: JSON.stringify({ enabled: on }) });
      } else {
        await api("/plugins/routes", { method: "POST", body: JSON.stringify({ connectionId: Number(connection.id), crmId: Number(crmId), enabled: true }) });
      }
      toast.success(on ? `${connection.label} is on for ${crmName}.` : `${connection.label} is off for ${crmName}.`);
      routes.reload();
      connections.reload();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(null);
    }
  }

  const m = metrics.data;
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Lead Sources"
        description="Which connected accounts bring leads into each CRM, and how those leads land: pipeline, starting stage, who gets them, label and what a repeat enquiry does."
        actions={allowed ? <>
          <Button size="sm" variant="ghost" onClick={reload}><RefreshCw className="size-3.5" /> Refresh</Button>
          <Button size="sm" variant="secondary" asChild><Link href="/plugins?workspace=business"><Plug className="size-3.5" /> Open Plugins in Business Management</Link></Button>
        </> : undefined}
      />
      <div className="flex gap-0 border-b border-border px-4 sm:px-6">
        {([["sources", "Sources", Plug], ["web-forms", "Web forms", ClipboardList]] as const).map(([key, text, Icon]) => (
          <button key={key} type="button" onClick={() => setTab(key)}
            className={cn("-mb-px flex items-center gap-1.5 border-b-2 px-4 py-2.5 text-xs font-medium", tab === key ? "border-accent text-accent" : "border-transparent text-muted-foreground hover:text-foreground")}>
            <Icon className="size-3.5" /> {text}
          </button>
        ))}
      </div>

      {tab === "web-forms" && <div className="px-4 pb-24 pt-4 sm:px-6"><WebFormsSection canWrite={manager} /></div>}

      {tab === "sources" && (
        <div className="flex flex-col gap-5 px-4 pb-24 pt-4 sm:px-6">
          {!manager && <p className="border border-border bg-surface-2 p-3 text-sm">Ask an owner or admin to connect lead sources and switch them on for your CRM.</p>}
          {manager && !allowed && <p role="status" className="border border-warning/40 bg-warning/10 p-3 text-sm">Verify your email to manage lead sources. Use the link Janus sent you, or send it again from the banner at the top.</p>}
          {(connections.error || routes.error) && <p role="alert" className="text-sm text-danger">Could not load lead sources: {connections.error || routes.error}</p>}

          {allowed && m && (
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <StatTile label="Leads today" value={formatNumber(m.leadsToday)} />
              <StatTile label="Leads from sources" value={formatNumber(m.totalLeadsCaptured)} detail="All time, every CRM" />
              <StatTile label="Failed events" value={formatNumber(m.failedEvents)} tone={m.failedEvents ? "warning" : undefined} />
              <StatTile label="Not on in any CRM" value={String(m.sourcesNeedingAttention)} tone={m.sourcesNeedingAttention ? "warning" : undefined} />
            </div>
          )}

          {allowed && (
            <section className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Switched on for</h2>
                {activeCrms.length > 1 ? (
                  <select aria-label="CRM" value={crmId} onChange={(e) => setPicked(e.target.value)} className="h-8 border border-border bg-surface px-2 text-xs">
                    {activeCrms.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                ) : <span className="text-xs font-medium">{crmName}</span>}
                <span className="text-xs text-muted-foreground">{onHere.length} of {accounts.length} on</span>
              </div>
              {connections.loading && !connections.data && <p role="status" className="text-sm text-muted-foreground">Loading…</p>}
              {connections.data && accounts.length === 0 && (
                <div className="flex flex-col items-start gap-2 border border-dashed border-border p-4">
                  <p className="text-sm font-medium">Nothing is connected yet</p>
                  <p className="text-xs text-muted-foreground">Connect your website form, WhatsApp number, call provider or ads in Business Management → Plugins, then switch them on here.</p>
                  <Button size="sm" asChild><Link href="/plugins?workspace=business">Open Plugins in Business Management</Link></Button>
                </div>
              )}
              <ul className="flex flex-col border-t border-border">
                {accounts.map((connection) => {
                  const route = routeFor(connection);
                  const Icon = pluginIcon(connection.plugin, connection.category);
                  const elsewhere = connection.routes.filter((r) => r.enabled && (r.crmId ?? defaultCrm) !== crmId).map((r) => r.crmName);
                  const disconnected = connection.status === "disconnected";
                  return (
                    <li key={connection.id} className="flex flex-wrap items-center gap-3 border-b border-border py-3">
                      <span className="flex size-8 shrink-0 items-center justify-center bg-surface-2 text-muted-foreground"><Icon className="size-4" /></span>
                      <div className="min-w-0 flex-1 basis-56">
                        <p className="text-sm font-medium">{connection.label} <span className="text-xs font-normal text-muted-foreground">· {connection.pluginName}</span></p>
                        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                          <HealthDot health={connection.health} /> {HEALTH_LABEL[connection.health]}
                          {connection.health !== "connected" && <> · {connection.healthReason}</>}
                        </p>
                        <p className="text-[11px] text-muted-foreground">
                          {route ? `${formatNumber(route.leads)} ${route.leads === 1 ? "lead" : "leads"} here` : "Not set up for this CRM"}
                          {connection.lastEventAt && ` · last received ${formatDateTime(connection.lastEventAt)}`}
                          {elsewhere.length > 0 && ` · also on in ${elsewhere.join(", ")}`}
                        </p>
                        {disconnected && (
                          <p className="mt-1 text-xs text-warning">{connection.label} is disconnected. An owner or admin reconnects it in Business Management → Plugins.</p>
                        )}
                      </div>
                      {connection.singleRoute ? (
                        <span className="text-xs text-muted-foreground">{route ? "Chats filed here" : `Chats filed in ${connection.routes[0]?.crmName ?? "the default CRM"}`}</span>
                      ) : (
                        <label className="flex items-center gap-2 text-xs">
                          <Switch
                            checked={Boolean(route?.enabled)}
                            disabled={busy === connection.id || (disconnected && !route?.enabled)}
                            onCheckedChange={(on) => void toggle(connection, on)}
                            aria-label={`${connection.label} on for ${crmName}`}
                          />
                          {route?.enabled ? "On" : "Off"}
                        </label>
                      )}
                      <Button size="sm" variant="ghost" disabled={!route && !connection.singleRoute} onClick={() => setEditing(route ?? allRoutes.find((r) => r.connectionId === connection.id) ?? null)}>
                        <Settings2 className="size-3.5" /> Settings
                      </Button>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          {missing.length > 0 && (
            <section className="flex flex-col gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Not connected yet</h2>
              <ul className="grid gap-2 sm:grid-cols-2">
                {missing.map((plugin) => plugin && (
                  <li key={plugin.key} className="flex items-start gap-2 border border-border p-3 text-xs">
                    {plugin.availability === "available" ? <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" /> : <Clock className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />}
                    <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                      {plugin.availability === "available" ? (
                        <p>{plugin.name} is not connected yet — {allowed ? "connect it in Business Management → Plugins." : "ask an owner or admin to connect it in Business Management → Plugins."}</p>
                      ) : (
                        <p>{plugin.name} is coming next to Janus. {plugin.availabilityNote.split(". ")[0].replace(/\.$/, "")}.</p>
                      )}
                      {allowed && plugin.availability === "available" && (
                        <Button size="sm" variant="secondary" className="self-start" asChild>
                          <Link href={`/plugins?workspace=business&plugin=${plugin.key}`}>Open Plugins in Business Management</Link>
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}

      <Sheet open={editing !== null} onOpenChange={(open) => { if (!open) setEditing(null); }}>
        <SheetContent className="sm:max-w-lg">
          {editing && (
            <>
              <SheetHeader>
                <SheetTitle>{editing.connectionLabel}</SheetTitle>
                <SheetDescription>{editing.pluginName} · {editing.crmName}</SheetDescription>
              </SheetHeader>
              <SheetBody>
                <RouteSettings route={editing} crms={activeCrms} onSaved={() => { setEditing(null); routes.reload(); connections.reload(); }} />
              </SheetBody>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}
