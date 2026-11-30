"use client";
import { useMemo, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Search } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { PageHeader } from "@/components/shared/page-header";
import { FilterChips, StatTile } from "@/components/shared/stat-tile";
import { PluginPanel } from "@/components/plugins/plugin-panel";
import { ImportPanel } from "@/components/imports/import-panel";
import { AVAILABILITY_LABEL, HealthDot, IndiaBadge, pluginIcon } from "@/components/plugins/plugin-meta";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { Plugin, PluginCategory, PluginConnection } from "@/lib/api/plugins-types";
import { can } from "@/lib/permissions";
import { cn } from "@/lib/utils";
import { formatNumber } from "@/lib/format";

type Show = "all" | "connected" | "attention" | "india";

/**
 * Business Management → Plugins: everything Janus connects to, by category. Accounts are
 * connected here once, for the company; each workspace switches them on where they are needed
 * (CRM & Sales: Lead Sources).
 */
export default function PluginsPage() {
  const session = useSession();
  const allowed = can(session, "sources:manage") && Boolean(session.user.email_verified_at);
  const catalog = useApi<PluginCategory[]>("/plugins/catalog");
  const connections = useApi<PluginConnection[]>(allowed ? "/plugins/connections" : null);
  const crms = useApi<CrmWorkspace[]>(allowed ? "/crm-workspaces" : null);
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const selected = params.get("plugin");
  const [search, setSearch] = useState("");
  const [show, setShow] = useState<Show>("all");

  const accounts = useMemo(() => connections.data ?? [], [connections.data]);
  const byPlugin = useMemo(() => {
    const map = new Map<string, PluginConnection[]>();
    for (const c of accounts) map.set(c.plugin, [...(map.get(c.plugin) ?? []), c]);
    return map;
  }, [accounts]);
  const all = useMemo(() => (catalog.data ?? []).flatMap((c) => c.plugins), [catalog.data]);
  const live = accounts.filter((c) => c.status !== "disconnected");
  const attention = accounts.filter((c) => c.health === "needs_attention");
  const attentionPlugins = new Set(attention.map((c) => c.plugin));
  const connectedPlugins = new Set(live.map((c) => c.plugin));

  const visible = (plugin: Plugin) => {
    const q = search.trim().toLowerCase();
    if (q && !`${plugin.name} ${plugin.summary} ${plugin.category}`.toLowerCase().includes(q)) return false;
    if (show === "connected") return connectedPlugins.has(plugin.key);
    if (show === "attention") return attentionPlugins.has(plugin.key);
    if (show === "india") return plugin.india;
    return true;
  };

  const open = (key: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (key) next.set("plugin", key); else next.delete("plugin");
    next.set("workspace", "business");
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };
  const current = all.find((p) => p.key === selected) ?? null;
  const reload = () => { connections.reload(); catalog.reload(); };

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Plugins"
        description="Everything Janus connects to. Connect an account once for the company (several numbers, logins or forms per plugin are fine); each workspace then switches it on where it is needed — for CRM & Sales, in Lead Sources."
      />
      <div className="flex flex-col gap-5 px-4 pb-24 sm:px-6">
        {!allowed && (
          <p className="border border-border bg-surface-2 p-3 text-sm">
            {can(session, "sources:manage")
              ? "Verify your email to connect plugins. Use the link Janus sent you, or send it again from the banner at the top."
              : "Owners and admins connect plugins. You can see what Janus connects to below."}
          </p>
        )}
        {allowed && (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatTile label="Connected accounts" value={String(live.length)} />
            <StatTile label="Need attention" value={String(attention.length)} tone={attention.length ? "warning" : undefined} onSelect={() => setShow(show === "attention" ? "all" : "attention")} active={show === "attention"} />
            <StatTile label="Received, 7 days" value={formatNumber(live.reduce((n, c) => n + c.received7d, 0))} />
            <StatTile label="Failed, 7 days" value={formatNumber(live.reduce((n, c) => n + c.failed7d, 0))} tone={live.some((c) => c.failed7d) ? "warning" : undefined} />
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative w-full max-w-xs">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              type="search"
              aria-label="Search plugins"
              placeholder="Search IndiaMART, WhatsApp, Exotel…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="h-8 w-full border border-border bg-surface pl-8 pr-3 text-xs focus:border-accent focus:outline-none"
            />
          </div>
          <FilterChips<Show>
            label="Show"
            value={show}
            onChange={setShow}
            options={[
              { value: "all", label: "All", count: all.length },
              ...(allowed ? [
                { value: "connected" as const, label: "Connected", count: connectedPlugins.size },
                { value: "attention" as const, label: "Needs attention", count: attentionPlugins.size, tone: "warning" as const },
              ] : []),
              { value: "india", label: "Made for India", count: all.filter((p) => p.india).length },
            ]}
          />
        </div>
        {catalog.error && <p role="alert" className="text-sm text-danger">Could not load plugins: {catalog.error}</p>}
        {catalog.loading && !catalog.data && <p role="status" className="text-sm text-muted-foreground">Loading plugins…</p>}
        {(catalog.data ?? []).map((category) => {
          const plugins = category.plugins.filter(visible);
          if (!plugins.length) return null;
          return (
            <section key={category.name} className="flex flex-col gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">{category.name}</h2>
              <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                {plugins.map((plugin) => {
                  const mine = byPlugin.get(plugin.key) ?? [];
                  const Icon = pluginIcon(plugin.key, plugin.category);
                  const worst = mine.some((c) => c.health === "needs_attention") ? "needs_attention" : mine.some((c) => c.health === "connected") ? "connected" : null;
                  const muted = plugin.availability === "coming_next" || plugin.availability === "later";
                  return (
                    <button
                      key={plugin.key}
                      type="button"
                      onClick={() => open(plugin.key)}
                      className={cn("flex items-start gap-3 border border-border bg-surface p-3 text-left transition-colors hover:border-accent hover:bg-surface-2", muted && "border-dashed")}
                    >
                      <span className={cn("flex size-9 shrink-0 items-center justify-center", muted ? "bg-surface-2 text-muted-foreground" : "bg-accent-muted text-accent")}>
                        <Icon className="size-4" />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-1.5">
                          <span className="text-sm font-medium">{plugin.name}</span>
                          {plugin.india && <IndiaBadge />}
                        </span>
                        <span className="mt-0.5 block text-[11px] leading-relaxed text-muted-foreground">{plugin.summary}</span>
                        <span className="mt-1.5 flex items-center gap-1.5 text-[11px]">
                          {mine.length > 0 && worst ? (
                            <><HealthDot health={worst} /><span>{mine.filter((c) => c.status !== "disconnected").length} connected{worst === "needs_attention" ? " · needs attention" : ""}</span></>
                          ) : (
                            <span className={muted ? "text-muted-foreground" : "text-accent"}>{plugin.availability === "available" ? `Connect · ${plugin.plugAndPlay}` : AVAILABILITY_LABEL[plugin.availability]}</span>
                          )}
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>
            </section>
          );
        })}
      </div>
      <Sheet open={current !== null} onOpenChange={(next) => { if (!next) open(null); }}>
        <SheetContent className="sm:max-w-xl">
          {current && (
            <>
              <SheetHeader>
                <SheetTitle>{current.name}</SheetTitle>
                <SheetDescription>{current.plugAndPlay}</SheetDescription>
              </SheetHeader>
              <SheetBody>
                {allowed && current.category === "Bring your data" ? (
                  <ImportPanel plugin={current} crms={crms.data ?? []} onChanged={reload} />
                ) : allowed || current.availability !== "available" ? (
                  <PluginPanel plugin={current} connections={byPlugin.get(current.key) ?? []} crms={crms.data ?? []} onChanged={reload} />
                ) : (
                  <p className="text-sm">{current.summary} Ask an owner or admin to connect it.</p>
                )}
              </SheetBody>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}
