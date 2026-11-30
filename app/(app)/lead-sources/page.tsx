"use client";
import { createElement, useMemo, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { ArrowRight, ClipboardList, Plug, RefreshCw, Settings2 } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { WebFormsSection } from "@/components/crm/web-forms-section";
import { EmptyState } from "@/components/shared/empty-state";
import { PageHeader } from "@/components/shared/page-header";
import { HEALTH_LABEL, HealthDot, IndiaBadge, pluginIcon } from "@/components/plugins/plugin-meta";
import { RouteSettings } from "@/components/plugins/route-settings";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace, SourceMetrics } from "@/lib/api/types";
import type { Plugin, PluginCategory, PluginConnection, PluginRoute, RouteSummary } from "@/lib/api/plugins-types";
import { can } from "@/lib/permissions";
import { formatNumber, formatRelative } from "@/lib/format";
import { cn, formatDateTime } from "@/lib/utils";

type Tab = "sources" | "web-forms";

/** Lead sources most Indian sales teams look for first: listed first among those to connect. */
const WANTED = ["indiamart", "justdial", "meta_lead_ads", "google_ads", "whatsapp", "website_form", "exotel", "google_sheets", "tradeindia", "zapier"];
/** How many "available to connect" tiles show before "Show all". */
const FIRST_TILES = 8;
const PLUGINS_URL = "/plugins?workspace=business";

const STAGE_LABEL: Record<string, string> = { new: "New", contacted: "Contacted", qualified: "Qualified" };
const META = new Set(["meta_lead_ads", "whatsapp", "instagram_dm", "messenger"]);
const GOOGLE = new Set(["google_sheets", "google_forms", "google_ads"]);

/** A short, neutral line for a source Janus cannot connect yet: the detail is in Plugins. */
function waitingLabel(plugin: Plugin): string {
  if (plugin.availability === "coming_next") return "Coming next";
  if (plugin.availability === "later") return "Planned for later";
  if (META.has(plugin.key)) return "Waiting for Meta approval";
  if (GOOGLE.has(plugin.key)) return "Waiting for Google setup";
  if (plugin.key === "email_inbox") return "Waiting for email sign-in setup";
  return `Waiting for ${plugin.name} setup`;
}

function plural(n: number, one: string, many: string) {
  return `${formatNumber(n)} ${n === 1 ? one : many}`;
}

/** "Owner: take turns (Priya, Rohan)" in plain words. */
function ownerText(s: RouteSummary): string {
  const names = s.ownerNames.join(", ");
  const otherwise = s.fallbackName ? `, else ${s.fallbackName}` : "";
  switch (s.ownerRule) {
    case "fixed":
      return names || "one person who has left (choose someone new)";
    case "round_robin":
      return names ? `take turns (${names})` : "take turns (the CRM's round-robin)";
    case "by_field":
      return `by ${s.ownerField || "a field"}${names ? ` (${names})` : ""}${otherwise}`;
    default:
      return `as the CRM assigns${otherwise}`;
  }
}

/**
 * CRM & Sales → Lead Sources: the switchboard. Accounts are connected once for the company in
 * Business Management → Plugins; here each one is turned on for a CRM, with its stage, owner rule,
 * label, mapping, filters and what a repeat enquiry does. Anyone in sales can see what is on.
 */
export default function LeadSourcesPage() {
  const session = useSession();
  const manager = can(session, "sources:manage");
  const allowed = manager && Boolean(session.user.email_verified_at);
  const [tab, setTab] = useState<Tab>("sources");
  const catalog = useApi<PluginCategory[]>("/plugins/catalog");
  const summaries = useApi<RouteSummary[]>("/plugins/routes/summary");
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
  const [showAll, setShowAll] = useState(false);

  const here = (id: string | null) => (id ?? defaultCrm) === crmId;
  const plugins = useMemo(() => (catalog.data ?? []).flatMap((c) => c.plugins).filter((p) => p.workspaces.includes("crm_sales")), [catalog.data]);
  const leadPlugins = new Set(plugins.map((p) => p.key));
  const accounts = (connections.data ?? []).filter((c) => leadPlugins.has(c.plugin));
  const allRoutes = routes.data ?? [];
  const routeFor = (connection: PluginConnection) => allRoutes.find((r) => r.connectionId === connection.id && here(r.crmId));
  const onHere = (summaries.data ?? []).filter((s) => here(s.crmId));
  const onIds = new Set(onHere.map((s) => s.connectionId));
  const notOn = accounts.filter((c) => !onIds.has(c.id));
  const byOrder = (p: Plugin) => { const at = WANTED.indexOf(p.key); return at < 0 ? WANTED.length : at; };
  const unconnected = plugins.filter((p) => p.connections === 0).sort((a, b) => byOrder(a) - byOrder(b));
  const available = unconnected.filter((p) => p.availability === "available");
  const waiting = unconnected.filter((p) => p.availability !== "available");
  const tiles = showAll ? available : available.slice(0, FIRST_TILES);
  const nothingConnected = catalog.data !== undefined && plugins.every((p) => p.connections === 0) && (!allowed || (connections.data !== undefined && accounts.length === 0));
  const reload = () => { summaries.reload(); connections.reload(); routes.reload(); metrics.reload(); catalog.reload(); };

  async function setOn(connection: PluginConnection, on: boolean, openAfter = false) {
    const route = routeFor(connection);
    setBusy(connection.id);
    try {
      const saved = route
        ? await api<PluginRoute>(`/plugins/routes/${route.id}`, { method: "PATCH", body: JSON.stringify({ enabled: on }) })
        : await api<PluginRoute>("/plugins/routes", { method: "POST", body: JSON.stringify({ connectionId: Number(connection.id), crmId: Number(crmId), enabled: true }) });
      toast.success(on ? `${connection.label} is on for ${crmName}.` : `${connection.label} is off for ${crmName}.`);
      if (openAfter && !connection.singleRoute) setEditing(saved);
      reload();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(null);
    }
  }

  const m = metrics.data;
  const summaryParts = [
    `${plural(onHere.length, "source brings", "sources bring")} leads into ${crmName}`,
    ...(allowed && notOn.length > 0 ? [`${formatNumber(notOn.length)} connected but off`] : []),
    `${formatNumber(available.length)} more available`,
  ];

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Lead Sources"
        description="Which sources bring leads into each CRM, and where those leads go: starting stage, who gets them, label and what a repeat enquiry does."
        actions={<Button size="sm" variant="ghost" onClick={reload}><RefreshCw className="size-3.5" /> Refresh</Button>}
      />
      <div className="flex gap-0 border-b border-border px-4 sm:px-6">
        {([["sources", "Sources", Plug], ["web-forms", "Web forms", ClipboardList]] as const).map(([key, text, Icon]) => (
          <button key={key} type="button" onClick={() => setTab(key)}
            className={cn("-mb-px flex items-center gap-1.5 border-b-2 px-4 py-2.5 text-xs font-medium", tab === key ? "border-accent text-accent" : "border-transparent text-muted-foreground hover:text-foreground")}>
            <Icon className="size-3.5" /> {text}
          </button>
        ))}
      </div>

      {tab === "web-forms" && (
        <div className="flex flex-col gap-3 px-4 pb-24 pt-4 sm:px-6">
          {/* Forms are made in one place, Plugins → Website forms; here they are listed, and each
              is turned on for a CRM like any other source, on the Sources tab. */}
          <p className="border border-border bg-surface-2 p-3 text-sm">
            Web forms are made and changed in Business Management → Plugins → Website forms. Each form is a source: turn it on for a CRM, and choose its stage and owner, on the Sources tab.
          </p>
          <WebFormsSection canWrite={false} manageHref={allowed ? `${PLUGINS_URL}&plugin=website_form` : undefined} />
        </div>
      )}

      {tab === "sources" && (
        <div className="flex flex-col gap-6 px-4 pb-24 pt-4 sm:px-6">
          {/* One line: what is happening in this CRM. */}
          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              {activeCrms.length > 1 && (
                <select aria-label="CRM" value={crmId} onChange={(e) => setPicked(e.target.value)} className="h-8 border border-border bg-surface px-2 text-xs font-medium">
                  {activeCrms.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              )}
              {summaries.data && <p className="text-sm">{summaryParts.join(" · ")}</p>}
            </div>
            {allowed && m && (
              <p className="text-xs text-muted-foreground">
                {plural(m.leadsToday, "lead", "leads")} today · {plural(m.totalLeadsCaptured, "lead", "leads")} from sources so far, in every CRM
                {m.failedEvents > 0 && <span className="text-warning"> · {plural(m.failedEvents, "event", "events")} failed: see each source in Plugins</span>}
              </p>
            )}
            {manager && !allowed && <p role="status" className="border border-warning/40 bg-warning/10 p-3 text-sm">Verify your email to turn sources on or change where their leads go. Use the link Janus sent you, or send it again from the banner at the top.</p>}
            {(summaries.error || connections.error || routes.error) && <p role="alert" className="text-sm text-danger">Could not load lead sources: {summaries.error || connections.error || routes.error}</p>}
          </div>

          {nothingConnected ? (
            <EmptyState
              icon={Plug}
              title="No lead sources are connected yet"
              description={allowed
                ? "Connect IndiaMART, your website form, WhatsApp or your ads once in Business Management → Plugins. Then turn them on here for each CRM."
                : "Lead sources are connected once for the whole company in Business Management → Plugins. Ask your admin to connect them."}
              action={allowed ? <Button size="sm" asChild><Link href={PLUGINS_URL}><Plug className="size-3.5" /> Connect a source</Link></Button> : undefined}
              className="py-10"
            />
          ) : (
            <>
              <section className="flex flex-col gap-2" aria-labelledby="on-here">
                <h2 id="on-here" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">On in {crmName}</h2>
                {summaries.loading && !summaries.data && <p role="status" className="text-sm text-muted-foreground">Loading…</p>}
                {summaries.data && onHere.length === 0 && (
                  <p className="border border-dashed border-border p-3 text-sm text-muted-foreground">
                    Nothing is on in {crmName} yet.{allowed && notOn.length > 0 ? " Turn a connected source on below." : !allowed ? " Ask your admin to turn a source on." : ""}
                  </p>
                )}
                {onHere.length > 0 && (
                  <ul className="flex flex-col border border-border">
                    {onHere.map((s) => {
                      const connection = accounts.find((c) => c.id === s.connectionId);
                      const route = allRoutes.find((r) => r.id === s.id);
                      return (
                        <OnRow key={s.id} summary={s}>
                          {allowed && route && (
                            <>
                              <Button size="sm" variant="secondary" onClick={() => setEditing(route)}><Settings2 className="size-3.5" /> Edit</Button>
                              {!s.singleRoute && connection && (
                                <label className="flex items-center gap-2 text-xs">
                                  <Switch checked disabled={busy === connection.id} onCheckedChange={(on) => void setOn(connection, on)} aria-label={`${s.connectionLabel} on for ${crmName}`} />
                                  On
                                </label>
                              )}
                            </>
                          )}
                        </OnRow>
                      );
                    })}
                  </ul>
                )}
              </section>

              {allowed && notOn.length > 0 && (
                <section className="flex flex-col gap-2" aria-labelledby="not-on">
                  <h2 id="not-on" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Connected, not on in {crmName}</h2>
                  <ul className="flex flex-col border border-border">
                    {notOn.map((connection) => {
                      const route = routeFor(connection);
                      const Icon = pluginIcon(connection.plugin, connection.category);
                      const disconnected = connection.status === "disconnected";
                      const elsewhere = connection.routes.filter((r) => r.enabled && !here(r.crmId)).map((r) => r.crmName);
                      return (
                        <li key={connection.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border p-3 last:border-b-0">
                          <span className="flex size-9 shrink-0 items-center justify-center border border-border bg-surface-2 text-muted-foreground"><Icon className="size-4" /></span>
                          <div className="min-w-0 flex-1 basis-48">
                            <p className="truncate text-sm font-medium">{connection.label} <span className="text-xs font-normal text-muted-foreground">· {connection.pluginName}</span></p>
                            <p className="text-xs text-muted-foreground">
                              {disconnected ? <span className="text-warning">Disconnected. Reconnect it in Plugins first.</span>
                                : connection.singleRoute ? `Chats are filed in ${connection.routes[0]?.crmName ?? "the default CRM"}`
                                : elsewhere.length > 0 ? `On in ${elsewhere.join(", ")}` : "Not on in any CRM yet"}
                              {connection.lastEventAt && ` · last received ${formatRelative(connection.lastEventAt)}`}
                            </p>
                          </div>
                          <div className="flex items-center gap-2">
                            {disconnected ? (
                              <Button size="sm" variant="secondary" asChild><Link href={`${PLUGINS_URL}&plugin=${connection.plugin}`}>Reconnect</Link></Button>
                            ) : connection.singleRoute ? (
                              <Button size="sm" variant="secondary" disabled={!connection.routes[0]} onClick={() => setEditing(allRoutes.find((r) => r.connectionId === connection.id) ?? null)}><Settings2 className="size-3.5" /> Settings</Button>
                            ) : (
                              <>
                                {route && <Button size="sm" variant="ghost" onClick={() => setEditing(route)}><Settings2 className="size-3.5" /> Settings</Button>}
                                <Button size="sm" disabled={busy === connection.id} onClick={() => void setOn(connection, true, true)}>Turn on</Button>
                              </>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </section>
              )}
            </>
          )}

          {(available.length > 0 || waiting.length > 0) && (
            <section className="flex flex-col gap-3" aria-labelledby="to-connect">
              <h2 id="to-connect" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Available to connect</h2>
              {!nothingConnected && (
                <div className="flex flex-wrap items-center justify-between gap-2 border border-border bg-surface-2 p-3">
                  <p className="text-sm">
                    Sources are connected once for the whole company in Business Management → Plugins.
                    {!allowed && <span className="text-muted-foreground"> Ask your admin to connect them.</span>}
                  </p>
                  {allowed && <Button size="sm" variant="secondary" asChild><Link href={PLUGINS_URL}><Plug className="size-3.5" /> Open Plugins</Link></Button>}
                </div>
              )}
              {available.length > 0 && (
                <ul className="grid gap-px border border-border bg-border sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                  {tiles.map((plugin) => <Tile key={plugin.key} plugin={plugin} href={allowed ? `${PLUGINS_URL}&plugin=${plugin.key}` : null} />)}
                </ul>
              )}
              {available.length > FIRST_TILES && (
                <Button size="sm" variant="ghost" className="self-start" onClick={() => setShowAll(!showAll)}>
                  {showAll ? "Show fewer" : `Show all ${available.length} sources`}
                </Button>
              )}
              {waiting.length > 0 && (
                <div className="flex flex-col gap-2">
                  <h3 className="text-xs font-medium text-muted-foreground">Coming soon</h3>
                  <ul className="flex flex-wrap gap-2">
                    {waiting.map((plugin) => {
                      const Icon = pluginIcon(plugin.key, plugin.category);
                      return (
                        <li key={plugin.key} className="flex items-center gap-2 border border-border px-2.5 py-1.5 text-xs">
                          <Icon className="size-3.5 text-muted-foreground" />
                          <span className="font-medium">{plugin.name}</span>
                          <Badge variant="neutral">{waitingLabel(plugin)}</Badge>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              )}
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
                <RouteSettings route={editing} crms={activeCrms} onSaved={() => { setEditing(null); reload(); }} />
              </SheetBody>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}

/** A source that is on in this CRM: what it is, whether it works, what came in, where leads go. */
function OnRow({ summary: s, children }: { summary: RouteSummary; children?: React.ReactNode }) {
  const healthy = s.connectionHealth === "connected";
  return (
    <li className="flex flex-wrap items-start gap-x-3 gap-y-2 border-b border-border p-3 last:border-b-0">
      <span className="flex size-9 shrink-0 items-center justify-center border border-border bg-surface-2 text-muted-foreground"><SourceIcon plugin={s.plugin} category={s.category} /></span>
      <div className="flex min-w-0 flex-1 basis-56 flex-col gap-1">
        <p className="truncate text-sm font-medium">{s.connectionLabel} <span className="text-xs font-normal text-muted-foreground">· {s.pluginName}</span></p>
        <p className={cn("flex items-start gap-1.5 text-xs", healthy ? "text-muted-foreground" : "text-warning")}>
          <HealthDot health={s.connectionHealth} className="mt-1" />
          <span>{HEALTH_LABEL[s.connectionHealth]}{!healthy && s.healthReason && `: ${s.healthReason}`}</span>
        </p>
        <p className="text-xs text-muted-foreground">
          {s.lastEventAt
            ? <>Last received <span title={formatDateTime(s.lastEventAt)}>{formatRelative(s.lastEventAt)}</span> · {plural(s.received7d, "event", "events")} in the last 7 days · {plural(s.leads, "lead", "leads")} made here</>
            : "Nothing received yet"}
        </p>
        <p className="flex flex-wrap items-center gap-1 text-xs">
          {s.singleRoute ? (
            <span>Every new chat is filed here · who answers is set in Chats → Routing</span>
          ) : (
            <>
              <span>New leads</span><ArrowRight className="size-3 text-muted-foreground" aria-label="go to" />
              <span>Stage <span className="font-medium">{STAGE_LABEL[s.stage ?? "new"] ?? s.stage}</span></span>
              <span className="text-muted-foreground">·</span>
              <span>Owner: <span className="font-medium">{ownerText(s)}</span></span>
            </>
          )}
        </p>
      </div>
      {children && <div className="flex items-center gap-3 self-center">{children}</div>}
    </li>
  );
}

function SourceIcon({ plugin, category }: { plugin: string; category: string }) {
  return createElement(pluginIcon(plugin, category), { className: "size-4", "aria-hidden": true });
}

/** One source that can be connected: logo, name, one line of what it brings. */
function Tile({ plugin, href }: { plugin: Plugin; href: string | null }) {
  const body = (
    <>
      <span className="flex size-8 shrink-0 items-center justify-center border border-border bg-surface-2 text-muted-foreground"><SourceIcon plugin={plugin.key} category={plugin.category} /></span>
      <span className="flex min-w-0 flex-col gap-0.5">
        <span className="flex items-center gap-1.5 text-sm font-medium">{plugin.name}{plugin.india && <IndiaBadge />}</span>
        <span className="line-clamp-2 text-xs text-muted-foreground">{plugin.summary}</span>
      </span>
    </>
  );
  return (
    <li className="bg-surface">
      {href ? (
        <Link href={href} className="flex h-full items-start gap-2.5 p-3 hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none" aria-label={`Connect ${plugin.name} in Plugins`}>{body}</Link>
      ) : (
        <div className="flex h-full items-start gap-2.5 p-3">{body}</div>
      )}
    </li>
  );
}
