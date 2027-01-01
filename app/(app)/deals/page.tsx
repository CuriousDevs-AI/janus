"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  RefreshCw, Loader2, Search, CalendarClock, LayoutGrid, List, Settings2, ArrowUpDown,
  Eye, MoreHorizontal, Pencil, X, SlidersHorizontal, Clock, Plus, UserPlus, CalendarDays,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { can } from "@/lib/permissions";
import { useApi } from "@/lib/api/use-api";
import { api, apiPage, message } from "@/lib/api/client";
import type { Deal, Lead } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { PageHeader } from "@/components/shared/page-header";
import { formatCurrencyINR, formatRelativeTime, cn } from "@/lib/utils";
import { useFieldAccess } from "@/lib/crm/field-access";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { usePipelineConfig, barColor } from "@/lib/hooks/use-pipeline-config";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { apiQuery, useUrlFilters } from "@/lib/hooks/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { DealCard } from "@/components/crm/deals/deal-card";
import { moveDealStage } from "@/components/crm/deals/move-stage";
import { PipelineStagesDialog } from "@/components/crm/pipeline-stages-dialog";
import { DealDetailSheet } from "@/components/crm/deals/deal-detail-sheet";
import { DealForm } from "@/components/crm/deals/deal-form";
import { LostReasonFields } from "@/components/crm/lost-reason-fields";
import type { LostCategory } from "@/lib/crm/lost-reasons";
import { ExportMenu, ListPager, useCursorPages } from "@/components/crm/list-paging";
import { useCrmLabel } from "@/components/crm/crm-picker";
import { SavedViews } from "@/components/crm/saved-views";
import { companyDay, formatDate, formatNumber, plural } from "@/lib/format";

const todayIst = () => companyDay();
const COLUMN_PAGE = 20;

type ViewMode = "board" | "table";
type StageTotal = { stage: string; count: number; amount: string; unassignedCount: number; unassignedAmount?: string };

// Every filter is in the page link: shareable, and Back returns to the filters before.
const DEAL_FILTERS = {
  q: "",
  stage: "all",
  owner: "all",
  status: "all",
  closing: "all",
  stale: "",
  // The Advisor's "won deals not invoiced": won between two days, with no invoice raised.
  wonFrom: "",
  wonTo: "",
  uninvoiced: "",
  sort: "updated",
};

const SORTS = [
  ["updated", "Recently changed"],
  ["newest", "Newest first"],
  ["oldest", "Oldest first"],
  ["close", "Close date"],
  ["amount", "Deal value"],
] as const;

function useLocalPref<T extends string>(key: string, fallback: T): [T, (v: T) => void] {
  const [val, setVal] = useState<T>(() => {
    try { return (localStorage.getItem(key) as T) || fallback; } catch { return fallback; }
  });
  const set = (v: T) => { setVal(v); try { localStorage.setItem(key, v); } catch {} };
  return [val, set];
}

export default function DealsPage() {
  const router = useRouter();
  const session = useSession();
  // A role that hides the deal value sees counts, never money (the server sends none).
  const valueHidden = useFieldAccess().hidden("amount");
  const { crms, multiCrm, selectedId: crmId } = useCrmContext();
  const crmLabel = useCrmLabel();
  const canWrite = can(session, "leads:write");
  const canAssign = can(session, "leads:assign");
  const canAdmin = can(session, "settings:manage");

  const pipeline = usePipelineConfig(true, crmId);
  const { stages, stageMap } = pipeline;

  const { filters, setFilters, clear, active: filtersActive } = useUrlFilters(DEAL_FILTERS);
  const [query, setQuery] = useState(filters.q);
  const [linkQuery, setLinkQuery] = useState(filters.q);
  if (linkQuery !== filters.q) { setLinkQuery(filters.q); setQuery(filters.q); }
  useEffect(() => {
    if (query.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => setFilters({ q: query.trim() }, { replace: true }), 300);
    return () => clearTimeout(timer);
  }, [query, filters.q, setFilters]);

  const [view, setView] = useLocalPref<ViewMode>("janus:deals:view", "board");
  const [perPage, setPerPage] = useLocalPref<string>("janus:deals:perPage", "50");
  const pageSize = Number(perPage) || 50;
  const [version, setVersion] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [editing, setEditing] = useState<Deal | null>(null);
  // A deal dragged or moved to Lost on the board: its drawer opens asking why.
  const [losing, setLosing] = useState<Deal | null>(null);
  const drawerDeal = losing ?? editing;
  const closeDrawer = () => { setEditing(null); setLosing(null); };
  const [creating, setCreating] = useState(false);
  const [stageSettingsOpen, setStageSettingsOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const today = todayIst();

  // The filters every view shares (the stage filter narrows the table; the board shows every stage).
  const base = {
    q: filters.q.trim(),
    owner: filters.owner !== "all" ? filters.owner : null,
    status: filters.status !== "all" ? filters.status : null,
    closing: filters.closing !== "all" ? filters.closing : null,
    stale: filters.stale === "1",
    won_from: filters.wonFrom || null,
    won_to: filters.wonTo || null,
    uninvoiced: filters.uninvoiced === "1",
    crm_id: multiCrm && crmId ? crmId : null,
  };
  const boardQuery = apiQuery(base);
  const tableQuery = apiQuery({ ...base, stage: filters.stage !== "all" ? filters.stage : null });
  const sortParam = filters.sort !== "updated" ? `sort=${filters.sort}` : "";

  // Per-stage counts and values over every matching deal, from the server.
  const board = useApi<StageTotal[]>(`/deals/board?${boardQuery}&v=${version}`);
  const totals = useMemo(() => new Map((board.data ?? []).map((t) => [t.stage, t])), [board.data]);
  const sum = (keys: string[]) => keys.reduce((s, k) => s + Number(totals.get(k)?.amount ?? 0), 0);
  const count = (keys: string[]) => keys.reduce((s, k) => s + (totals.get(k)?.count ?? 0), 0);
  const openKeys = [...totals.keys()].filter((k) => k !== "won" && k !== "lost");
  const openCount = count(openKeys);
  const openValue = sum(openKeys);
  // Deals nobody owns are in this view but not in a person's own pipeline on Overview and Analytics.
  const unassignedCount = openKeys.reduce((s, k) => s + (totals.get(k)?.unassignedCount ?? 0), 0);
  const unassignedValue = openKeys.reduce((s, k) => s + Number(totals.get(k)?.unassignedAmount ?? 0), 0);
  const weighted = openKeys.reduce((s, k) => s + Number(totals.get(k)?.amount ?? 0) * (stageMap.get(k)?.probability ?? 0) / 100, 0);
  const won = count(["won"]);
  const lost = count(["lost"]);
  const winRate = won + lost ? Math.round((won / (won + lost)) * 100) : null;
  const pipelineStages = stages.filter((s) => s.key !== "won" && s.key !== "lost");
  const pipelineTotal = Math.max(1, sum(pipelineStages.map((s) => s.key)));

  const reload = useCallback(() => {
    setRefreshing(true);
    setVersion((v) => v + 1);
    setTimeout(() => setRefreshing(false), 600);
  }, []);

  async function move(deal: Deal, stage: string) {
    if (!canWrite || busy) return;
    setBusy(true);
    const asked = await moveDealStage(deal, stage, stageMap.get(stage)?.label ?? stage, () => setLosing(deal), (href) => router.push(href));
    setBusy(false);
    if (asked) reload();
  }

  const resetFilters = () => { setQuery(""); clear(); };
  const ownerLabel = filters.owner === "me" ? "My pipeline" : filters.owner === "none" ? "Nobody's" : "Owner";
  const closeLabel = filters.closing === "this_month" ? "Closing this month" : filters.closing === "overdue" ? "Past close date" : filters.closing === "next_30" ? "Next 30 days" : "Expected close";
  const exportQuery = [view === "table" ? tableQuery : boardQuery, sortParam].filter(Boolean).join("&");

  return (
    <div className={cn("flex h-full flex-col", view === "board" && "board-shell")}>
      <PageHeader
        title="Deals"
        description={crmLabel ? `Track, manage and close the deals in ${crmLabel}.` : "Track, manage and close your deals."}
        actions={<>
          <Button size="sm" variant="secondary" onClick={reload} disabled={refreshing} aria-label="Refresh">
            {refreshing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
          </Button>
          <ExportMenu kind="deals" query={exportQuery} total={view === "board" ? count([...totals.keys()]) : undefined} />
          {canAdmin && <Button size="sm" variant="outline" onClick={() => setStageSettingsOpen(true)}><Settings2 className="size-3.5" /> Stages</Button>}
          {canWrite && <Button size="sm" onClick={() => setCreating(true)}><Plus className="size-3.5" /> New deal</Button>}
        </>}
      />

      {board.error && <p role="alert" className="mx-4 border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger sm:mx-6">Your deals could not be read: {board.error}</p>}

      {/* ── Toolbar ── */}
      <div className="flex flex-wrap items-center gap-x-1 gap-y-2 border-b border-border px-4 pb-2.5 sm:px-6">
        <div className="relative mr-2 w-full sm:w-52">
          <Search className="pointer-events-none absolute left-0 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search deals, customers…" className="h-7 w-full border-0 bg-transparent pl-5 pr-6 text-[13px] text-foreground outline-none placeholder:text-muted-foreground/60" />
          {query && <button type="button" aria-label="Clear search" onClick={() => setQuery("")} className="absolute right-0 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"><X className="size-3" /></button>}
        </div>

        {(
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.stage !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
                <SlidersHorizontal className="size-3" />{filters.stage === "all" ? "Stage" : stageMap.get(filters.stage)?.label ?? filters.stage}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onSelect={() => setFilters({ stage: null })} className={filters.stage === "all" ? "font-semibold" : ""}>All stages</DropdownMenuItem>
              {stages.map((s) => (
                <DropdownMenuItem key={s.key} onSelect={() => setFilters({ stage: s.key })} className={filters.stage === s.key ? "font-semibold" : ""}>
                  <span className={cn("size-2 rounded-full", s.color)} /> {s.label} <span className="ml-auto text-[10px] tabular-nums text-muted-foreground">{totals.get(s.key)?.count ?? 0}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.owner !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>{ownerLabel}</button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setFilters({ owner: null })} className={filters.owner === "all" ? "font-semibold" : ""}>Everyone&apos;s</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFilters({ owner: "me" })} className={filters.owner === "me" ? "font-semibold" : ""}>My pipeline</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFilters({ owner: "none" })} className={filters.owner === "none" ? "font-semibold" : ""}>Nobody&apos;s</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.closing !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              <CalendarClock className="size-3" />{closeLabel}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setFilters({ closing: null })} className={filters.closing === "all" ? "font-semibold" : ""}>Any date</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFilters({ closing: "this_month" })} className={filters.closing === "this_month" ? "font-semibold" : ""}>Closing this month</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFilters({ closing: "next_30" })} className={filters.closing === "next_30" ? "font-semibold" : ""}>Closing in the next 30 days</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFilters({ closing: "overdue" })} className={cn(filters.closing === "overdue" && "font-semibold", "text-warning")}>Past their close date</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.status !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              {filters.status === "open" ? "Open" : filters.status === "won" ? "Won" : filters.status === "lost" ? "Lost" : "Open, won and lost"}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {([["all", "Open, won and lost"], ["open", "Open only"], ["won", "Won"], ["lost", "Lost"]] as const).map(([k, l]) => (
              <DropdownMenuItem key={k} onSelect={() => setFilters({ status: k })} className={filters.status === k ? "font-semibold" : ""}>{l}</DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        {/* Going quiet: open, and past the close date or nothing done for 14 days (the same rule as Notifications). */}
        <button type="button" aria-pressed={filters.stale === "1"} onClick={() => setFilters({ stale: filters.stale === "1" ? null : "1" })} className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.stale === "1" ? "font-semibold text-warning" : "text-muted-foreground hover:text-foreground")} title="Open deals past their close date, or with no activity for 14 days">
          <Clock className="size-3" />Going quiet
        </button>
        {(filters.wonFrom || filters.wonTo || filters.uninvoiced === "1") && (
          <button type="button" onClick={() => setFilters({ wonFrom: null, wonTo: null, uninvoiced: null })} className="inline-flex items-center gap-1 px-2 py-1 text-xs font-semibold text-foreground">
            {filters.wonFrom && filters.wonTo ? `Won ${formatDate(filters.wonFrom)} – ${formatDate(filters.wonTo)}` : "Won"}{filters.uninvoiced === "1" ? ", not invoiced" : ""} <X className="size-3" />
          </button>
        )}

        <SavedViews list="deals" />
        {filtersActive && (
          <button type="button" onClick={resetFilters} className="px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
            <X className="inline size-3" /> Clear
          </button>
        )}

        <div className="ml-auto flex items-center gap-1">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className="inline-flex items-center gap-1 px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                <ArrowUpDown className="size-3" />{valueHidden && filters.sort === "amount"
                  // The server lists these in the usual order: by value would tell what the role hides.
                  ? "Recently changed · deal value hidden for your role"
                  : SORTS.find(([k]) => k === filters.sort)?.[1] ?? "Recently changed"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {SORTS.filter(([k]) => !valueHidden || k !== "amount").map(([k, l]) => (
                <DropdownMenuItem key={k} onSelect={() => setFilters({ sort: k })} className={filters.sort === k ? "font-semibold" : ""}>{l}</DropdownMenuItem>
              ))}
              {valueHidden && <p className="max-w-[220px] px-2 py-1.5 text-[11px] text-muted-foreground">Sorting by deal value is not offered: deal value is hidden for your role.</p>}
            </DropdownMenuContent>
          </DropdownMenu>
          <div className="hidden h-4 w-px bg-border sm:block" />
          {([["board", LayoutGrid, "Board"], ["table", List, "Table"]] as const).map(([v, Icon, name]) => (
            <button key={v} type="button" aria-label={`${name} view`} aria-pressed={view === v} onClick={() => setView(v)} className={cn("p-1 transition-colors", view === v ? "text-foreground" : "text-muted-foreground/50 hover:text-muted-foreground")}><Icon className="size-3.5" /></button>
          ))}
        </div>
      </div>

      {/* ── Totals over every matching deal ── */}
      {board.data && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-1.5 text-[11px] tabular-nums text-muted-foreground sm:px-6">
          <span><span className="font-semibold text-foreground">{formatNumber(openCount)}</span> open {openCount === 1 ? "deal" : "deals"}</span>
          {!valueHidden && <span><span className="font-semibold text-foreground">{formatCurrencyINR(openValue)}</span> pipeline value</span>}
          {unassignedCount > 0 && <span>includes {plural(unassignedCount, "unassigned deal")}{valueHidden ? "" : ` (${formatCurrencyINR(unassignedValue)})`}</span>}
          {!valueHidden && <span><span className="font-semibold text-foreground">{formatCurrencyINR(weighted)}</span> weighted by stage</span>}
          {winRate !== null && <span><span className="font-semibold text-foreground">{winRate}%</span> won of {formatNumber(won + lost)} closed</span>}
        </div>
      )}

      {board.data && view === "board" && !valueHidden && (
        <div className="px-4 pb-2 sm:px-6">
          <div className="flex h-2 w-full overflow-hidden bg-surface-2">
            {pipelineStages.map((stage) => {
              const value = Number(totals.get(stage.key)?.amount ?? 0);
              const pct = (value / pipelineTotal) * 100;
              if (pct < 0.5) return null;
              return <span key={stage.key} className={cn("h-full", barColor(stage.color))} style={{ width: `${pct}%` }} title={`${stage.label}: ${formatCurrencyINR(value)} (${totals.get(stage.key)?.count ?? 0})`} />;
            })}
          </div>
        </div>
      )}

      {view === "board" ? (
        // Phones stack the stages one under another (the page scrolls); wider screens lay them side
        // by side, each column scrolling on its own.
        <div className="flex min-h-0 flex-1 px-4 py-3 sm:px-6 md:overflow-x-auto">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3 md:flex-row">
            {stages.filter((s) => filters.stage === "all" || s.key === filters.stage).filter((s) => filters.status === "all" || (filters.status === "open" ? s.key !== "won" && s.key !== "lost" : s.key === filters.status)).map((stage) => (
              <StageColumn
                key={`${stage.key}|${boardQuery}|${sortParam}|${version}`}
                stage={stage}
                stages={stages}
                query={`${boardQuery}${sortParam ? `&${sortParam}` : ""}`}
                total={totals.get(stage.key)}
                writable={canWrite}
                busy={busy}
                today={today}
                canAdmin={canAdmin}
                onEditStages={() => setStageSettingsOpen(true)}
                onEdit={setEditing}
                onMove={move}
              />
            ))}
          </div>
        </div>
      ) : (
        <DealsTable
          query={tableQuery}
          sortParam={sortParam}
          pageSize={pageSize}
          setPerPage={setPerPage}
          version={version}
          stages={stages}
          stageMap={stageMap}
          crms={multiCrm ? crms : null}
          writable={canWrite}
          canAssign={canAssign}
          today={today}
          sessionUserId={session.user.id}
          sessionUserName={session.user.name}
          onEdit={setEditing}
          onMove={move}
          onChanged={reload}
        />
      )}

      {pipeline.workspaceId && <PipelineStagesDialog crmId={pipeline.workspaceId} open={stageSettingsOpen} onOpenChange={setStageSettingsOpen} onSaved={() => { pipeline.reload(); reload(); }} />}

      <NewDealDialog open={creating} onOpenChange={setCreating} crmParam={multiCrm && crmId ? `&crm_id=${crmId}` : ""} onSaved={() => { setCreating(false); reload(); }} />

      {drawerDeal && (
        <DealDetailSheet
          deal={drawerDeal}
          open
          onOpenChange={(o) => { if (!o) closeDrawer(); }}
          stages={stages}
          writable={canWrite}
          sessionUserId={session.user.id}
          sessionUserName={session.user.name}
          onMove={(stage) => { void move(drawerDeal, stage); closeDrawer(); }}
          onSaved={() => { closeDrawer(); reload(); toast.success("Deal saved"); }}
          startLosing={drawerDeal === losing}
        />
      )}
    </div>
  );
}

type Stage = ReturnType<typeof usePipelineConfig>["stages"][number];

/** One stage of the board: its count and value over every matching deal, and its cards a page at a time. */
function StageColumn({
  stage, stages, query, total, writable, busy, today, canAdmin, onEditStages, onEdit, onMove,
}: {
  stage: Stage;
  stages: Stage[];
  query: string;
  total?: StageTotal;
  writable: boolean;
  busy: boolean;
  today: string;
  canAdmin: boolean;
  onEditStages: () => void;
  onEdit: (deal: Deal) => void;
  onMove: (deal: Deal, stage: string) => void;
}) {
  const session = useSession();
  const [items, setItems] = useState<Deal[] | null>(null);
  const [error, setError] = useState("");
  const [loadingMore, setLoadingMore] = useState(false);
  const [over, setOver] = useState(false);
  const load = useCallback(async (after: string, signal?: AbortSignal) => {
    const { rows } = await apiPage<Deal>(`/deals?stage=${encodeURIComponent(stage.key)}&limit=${COLUMN_PAGE}&after_id=${after}${query ? `&${query}` : ""}`, { signal });
    return rows;
  }, [stage.key, query]);
  useEffect(() => {
    const controller = new AbortController();
    load("0", controller.signal)
      .then((rows) => { if (!controller.signal.aborted) setItems(rows); })
      .catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [load]);
  const more = async () => {
    if (!items?.length) return;
    setLoadingMore(true);
    try { const rows = await load(items[items.length - 1].id); setItems([...items, ...rows]); }
    catch (e) { toast.error(message(e)); }
    finally { setLoadingMore(false); }
  };
  const shown = items?.length ?? 0;
  const all = total?.count ?? 0;
  return (
    <section
      aria-label={`${stage.label} deals`}
      onDragOver={(e) => { if (writable && !busy) { e.preventDefault(); setOver(true); } }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        // The card carries its own deal, so a deal from any column (or page) can be moved.
        try { const deal = JSON.parse(e.dataTransfer.getData("application/json")) as Deal; if (deal?.id) onMove(deal, stage.key); } catch {}
      }}
      className={cn("flex min-w-0 flex-1 flex-col border border-border md:min-w-[250px] bg-surface-2/40 transition-colors", over && "ring-2 ring-accent/40")}
    >
      <div className="flex shrink-0 items-center gap-2 bg-surface px-3 py-2.5">
        <span className={cn("size-2.5 shrink-0 rounded-full", stage.color)} />
        <h2 className="flex-1 text-xs font-semibold">{stage.label}</h2>
        <Badge variant="neutral" className="text-[10px] tabular-nums">{formatNumber(all)}</Badge>
        {canAdmin && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" aria-label={`${stage.label} options`} className="p-0.5 text-muted-foreground/50 hover:text-muted-foreground"><MoreHorizontal className="size-3.5" /></button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={onEditStages}><Settings2 className="mr-2 size-3.5" />Edit stages</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      <div className="flex shrink-0 items-baseline justify-between border-b border-border bg-surface px-3 pb-2">
        <span className="text-sm font-bold tabular-nums">{total && total.amount == null ? "" : formatCurrencyINR(Number(total?.amount ?? 0))}</span>
        <span className="text-[10px] text-muted-foreground">{formatNumber(all)} deal{all !== 1 ? "s" : ""}</span>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-2">
        {error && <p role="alert" className="text-xs text-danger">{error}</p>}
        {items === null && !error && <div role="status" className="h-16 animate-pulse bg-surface-2" />}
        {items?.map((deal) => (
          <DealCard key={deal.id} deal={deal} writable={writable} busy={busy} today={today} sessionUserId={session.user.id} sessionUserName={session.user.name} stageColor={stage.color} stages={stages} onEdit={() => onEdit(deal)} onMove={(s) => onMove(deal, s)} onDragStart={(e) => { e.dataTransfer.setData("text/plain", deal.id); e.dataTransfer.setData("application/json", JSON.stringify(deal)); e.dataTransfer.effectAllowed = "move"; }} onDragEnd={() => setOver(false)} />
        ))}
        {items && shown < all && (
          <button type="button" disabled={loadingMore} onClick={() => void more()} className="py-2 text-xs font-medium text-accent hover:underline disabled:opacity-50">
            {loadingMore ? "Loading…" : `Show more (${formatNumber(all - shown)} more)`}
          </button>
        )}
        {items?.length === 0 && (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 py-10 text-center">
            <p className="text-xs font-medium text-muted-foreground">No deals here</p>
            {writable && <p className="text-[11px] text-muted-foreground/70">Drag a deal here to move it.</p>}
          </div>
        )}
      </div>
    </section>
  );
}

type Member = { user_id: string | number; name: string; status: string };

/** The table: one server page at a time, with a true total, and changes to many deals at once. */
function DealsTable({
  query, sortParam, pageSize, setPerPage, version, stages, stageMap, crms, writable, canAssign, today,
  sessionUserId, sessionUserName, onEdit, onMove, onChanged,
}: {
  query: string;
  sortParam: string;
  pageSize: number;
  setPerPage: (v: string) => void;
  version: number;
  stages: Stage[];
  stageMap: Map<string, Stage>;
  crms: { id: string; name: string }[] | null;
  writable: boolean;
  canAssign: boolean;
  today: string;
  sessionUserId: string;
  sessionUserName: string;
  onEdit: (deal: Deal) => void;
  onMove: (deal: Deal, stage: string) => void;
  onChanged: () => void;
}) {
  const listKey = `${query}|${sortParam}|${pageSize}`;
  const valueHidden = useFieldAccess().hidden("amount");
  const pages = useCursorPages(listKey);
  const [result, setResult] = useState<{ key: string; rows: Deal[]; total: number | null; error?: string } | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState<null | "owner" | "stage" | "close_date">(null);
  const [bulkValue, setBulkValue] = useState("");
  const [bulkLost, setBulkLost] = useState<{ category: LostCategory | ""; note: string }>({ category: "", note: "" });
  const [saving, setSaving] = useState(false);
  const people = useApi<Member[]>(canAssign ? "/crm/people" : null);
  const pageKey = `${listKey}|${pages.after}|${version}`;

  useEffect(() => {
    const controller = new AbortController();
    apiPage<Deal>(`/deals?limit=${pageSize}&after_id=${pages.after}${query ? `&${query}` : ""}${sortParam ? `&${sortParam}` : ""}`, { signal: controller.signal })
      .then(({ rows, total }) => { if (!controller.signal.aborted) setResult({ key: pageKey, rows, total }); })
      .catch((e) => { if (!controller.signal.aborted) setResult({ key: pageKey, rows: [], total: null, error: message(e) }); });
    return () => controller.abort();
  }, [pageKey, pageSize, pages.after, query, sortParam]);

  const loaded = result && result.key.startsWith(`${listKey}|${pages.after}|`) ? result : null;
  const rows = loaded?.rows ?? [];
  const allSelected = rows.length > 0 && rows.every((d) => selected.has(d.id));
  const toggle = (id: string) => setSelected((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const stageMeta = (key: string) => stageMap.get(key) ?? { key, label: key, color: "bg-slate-500", probability: 0 };

  async function applyBulk() {
    if (!bulk) return;
    setSaving(true);
    try {
      const body: Record<string, unknown> = { ids: [...selected], action: bulk };
      if (bulk === "owner") body.ownerId = bulkValue === "none" ? null : bulkValue;
      if (bulk === "stage") { body.stage = bulkValue; if (bulkValue === "lost") { body.lostCategory = bulkLost.category; body.lostReason = bulkLost.note.trim(); } }
      if (bulk === "close_date") body.expectedCloseAt = bulkValue;
      const done = await api<{ changed: number; failed: { id: string; reason: string }[] }>("/deals/bulk", { method: "POST", body: JSON.stringify(body) });
      if (done.failed.length) toast.warning(`${done.changed} deal${done.changed === 1 ? "" : "s"} changed; ${done.failed.length} not changed`, { description: [...new Set(done.failed.map((f) => f.reason))].slice(0, 2).join(" ") });
      else toast.success(`${done.changed} deal${done.changed === 1 ? "" : "s"} changed`);
      setBulk(null);
      setBulkValue("");
      setSelected(new Set());
      onChanged();
    } catch (e) { toast.error(message(e)); }
    finally { setSaving(false); }
  }

  const selectedValue = rows.filter((d) => selected.has(d.id)).reduce((s, d) => s + Number(d.amount), 0);
  const bulkReady = bulk === "stage" ? Boolean(bulkValue) && (bulkValue !== "lost" || (Boolean(bulkLost.category) && (bulkLost.category !== "other" || Boolean(bulkLost.note.trim())))) : Boolean(bulkValue);

  return (
    <>
      <div className="flex-1 overflow-auto px-4 py-3 sm:px-6">
        {loaded?.error && <p role="alert" className="mb-2 text-sm text-danger">Your deals could not be read: {loaded.error}</p>}
        {!loaded ? (
          <div role="status" className="space-y-2 py-2">{Array.from({ length: 8 }).map((_, i) => <div key={i} className="h-6 animate-pulse bg-surface-2" />)}</div>
        ) : rows.length === 0 ? (
          <div className="flex flex-col items-center gap-2 py-16 text-center">
            <LayoutGrid className="size-8 text-muted-foreground/20" />
            <p className="text-sm font-medium">No deals match your filters</p>
            <p className="text-xs text-muted-foreground">Try other filters, or clear them.</p>
          </div>
        ) : (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-border/50 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                {writable && <th className="w-8 pb-2 pr-2"><Checkbox aria-label="Select every deal on this page" checked={allSelected} onCheckedChange={(c) => setSelected(c ? new Set(rows.map((d) => d.id)) : new Set())} /></th>}
                <th className="pb-2 pr-3">Deal</th>
                {crms && <th className="hidden pb-2 pr-3 md:table-cell">CRM</th>}
                <th className="hidden pb-2 pr-3 sm:table-cell">Customer</th>
                {!valueHidden && <th className="pb-2 pr-3 text-right">Value</th>}
                <th className="pb-2 pr-3">Stage</th>
                <th className="hidden pb-2 pr-3 sm:table-cell">Expected close</th>
                <th className="hidden pb-2 pr-3 md:table-cell">Owner</th>
                <th className="hidden pb-2 pr-3 lg:table-cell">Changed</th>
                <th className="w-10 pb-2" />
              </tr>
            </thead>
            <tbody>
              {rows.map((deal) => {
                const overdue = deal.expectedCloseAt && deal.expectedCloseAt < today && !["won", "lost"].includes(deal.stage);
                const sm = stageMeta(deal.stage);
                return (
                  <tr key={deal.id} className={cn("group border-b border-border/30 transition-colors hover:bg-surface-2/40", selected.has(deal.id) && "bg-accent/5")}>
                    {writable && <td className="py-2 pr-2"><Checkbox aria-label={`Select ${deal.name}`} checked={selected.has(deal.id)} onCheckedChange={() => toggle(deal.id)} /></td>}
                    <td className="py-2 pr-3">
                      <Link href={`/deals/${deal.id}?workspace=crm-sales`} className="text-xs font-medium hover:text-accent">{deal.name}</Link>
                      <p className="text-[11px] text-muted-foreground sm:hidden">{deal.customerName || deal.company}</p>
                    </td>
                    {crms && <td className="hidden py-2 pr-3 text-xs text-muted-foreground md:table-cell">{crms.find((c) => c.id === deal.crmId)?.name ?? "—"}</td>}
                    <td className="hidden max-w-[160px] truncate py-2 pr-3 text-xs text-muted-foreground sm:table-cell">{deal.customerName || deal.company || "—"}</td>
                    {!valueHidden && <td className="py-2 pr-3 text-right text-xs font-semibold tabular-nums">{deal.amount != null ? formatCurrencyINR(Number(deal.amount), false) : ""}</td>}
                    <td className="py-2 pr-3">
                      {writable ? (
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <button type="button" className="inline-flex items-center gap-1.5 px-1.5 py-0.5 text-xs transition-colors hover:bg-surface-2"><span className={cn("size-2 rounded-full", sm.color)} /> {sm.label}</button>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="start">
                            {stages.map((s) => <DropdownMenuItem key={s.key} onSelect={() => onMove(deal, s.key)} className={deal.stage === s.key ? "font-semibold" : ""}><span className={cn("size-2 rounded-full", s.color)} /> {s.label}</DropdownMenuItem>)}
                          </DropdownMenuContent>
                        </DropdownMenu>
                      ) : <span className="inline-flex items-center gap-1.5 text-xs"><span className={cn("size-2 rounded-full", sm.color)} />{sm.label}</span>}
                    </td>
                    <td className={cn("hidden py-2 pr-3 text-xs sm:table-cell", overdue ? "font-medium text-warning" : "text-muted-foreground")}>{deal.expectedCloseAt ? formatDate(deal.expectedCloseAt) : "—"}</td>
                    <td className="hidden max-w-[120px] truncate py-2 pr-3 text-xs text-muted-foreground md:table-cell">{deal.ownerId === sessionUserId ? sessionUserName : deal.ownerName || "Nobody"}</td>
                    <td className="hidden py-2 pr-3 text-xs text-muted-foreground lg:table-cell">{formatRelativeTime(deal.updatedAt)}</td>
                    <td className="py-2">
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild><button type="button" aria-label={`More for ${deal.name}`} className="p-1 transition-opacity hover:bg-surface-2 sm:opacity-0 sm:group-hover:opacity-100"><MoreHorizontal className="size-3.5 text-muted-foreground" /></button></DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem asChild><Link href={`/deals/${deal.id}?workspace=crm-sales`}><Eye className="mr-2 size-3.5" /> Open</Link></DropdownMenuItem>
                          {writable && <DropdownMenuItem onSelect={() => onEdit(deal)}><Pencil className="mr-2 size-3.5" /> Edit</DropdownMenuItem>}
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <ListPager page={pages.page} perPage={pageSize} shown={rows.length} total={loaded?.total ?? null} noun={["deal", "deals"]} onPrev={pages.prev} onNext={() => { const last = rows.at(-1); if (last) pages.next(last.id); }} nextDisabled={!loaded}>
        <span>Per page</span>
        <DropdownMenu>
          <DropdownMenuTrigger asChild><button type="button" className="border border-border px-2 py-0.5 text-[11px] font-medium text-foreground hover:bg-surface-2">{pageSize}</button></DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {["25", "50", "100"].map((n) => <DropdownMenuItem key={n} onSelect={() => setPerPage(n)} className={String(pageSize) === n ? "font-semibold" : ""}>{n}</DropdownMenuItem>)}
          </DropdownMenuContent>
        </DropdownMenu>
      </ListPager>

      {writable && selected.size > 0 && (
        <div className="fixed inset-x-2 bottom-4 z-50 mx-auto flex w-fit max-w-[calc(100vw-1rem)] flex-wrap items-center gap-1 border border-border bg-surface px-3 py-1.5 shadow-xl">
          <span className="pr-2 text-xs"><span className="font-semibold text-accent">{selected.size}</span> selected{!valueHidden && <> · <span className="tabular-nums">{formatCurrencyINR(selectedValue)}</span></>}</span>
          {canAssign && <button type="button" onClick={() => { setBulk("owner"); setBulkValue(""); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground"><UserPlus className="size-3" />Owner</button>}
          <button type="button" onClick={() => { setBulk("stage"); setBulkValue(""); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground"><SlidersHorizontal className="size-3" />Stage</button>
          <button type="button" onClick={() => { setBulk("close_date"); setBulkValue(today); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground"><CalendarDays className="size-3" />Close date</button>
          <button type="button" aria-label="Clear selection" onClick={() => setSelected(new Set())} className="inline-flex size-6 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-foreground"><X className="size-3.5" /></button>
        </div>
      )}

      <Dialog open={bulk !== null} onOpenChange={(o) => { if (!o) setBulk(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{bulk === "owner" ? `Give ${selected.size} deal${selected.size === 1 ? "" : "s"} to` : bulk === "stage" ? `Move ${selected.size} deal${selected.size === 1 ? "" : "s"} to` : `New close date for ${selected.size} deal${selected.size === 1 ? "" : "s"}`}</DialogTitle>
            <DialogDescription>{bulk === "owner" ? "Each deal's lead and open follow-ups go with it to the new owner." : "Each deal is checked as if changed on its own; any that cannot be changed are listed afterwards."}</DialogDescription>
          </DialogHeader>
          {bulk === "owner" && (
            <Select value={bulkValue} onValueChange={setBulkValue}>
              <SelectTrigger aria-label="New owner"><SelectValue placeholder="Choose a person" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">Nobody yet</SelectItem>
                {(people.data ?? []).filter((p) => p.status === "active").map((p) => <SelectItem key={p.user_id} value={String(p.user_id)}>{p.name}</SelectItem>)}
              </SelectContent>
            </Select>
          )}
          {bulk === "stage" && (
            <>
              <Select value={bulkValue} onValueChange={setBulkValue}>
                <SelectTrigger aria-label="New stage"><SelectValue placeholder="Choose a stage" /></SelectTrigger>
                <SelectContent>{stages.map((s) => <SelectItem key={s.key} value={s.key}>{s.label}</SelectItem>)}</SelectContent>
              </Select>
              {bulkValue === "lost" && <LostReasonFields id="bulk-deal-lost" category={bulkLost.category} note={bulkLost.note} onChange={(category, note) => setBulkLost({ category, note })} />}
            </>
          )}
          {bulk === "close_date" && (
            <div className="flex flex-col gap-1.5"><Label htmlFor="bulk-close">Expected close</Label><Input id="bulk-close" type="date" value={bulkValue} onChange={(e) => setBulkValue(e.target.value)} /></div>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setBulk(null)}>Cancel</Button>
            <Button type="button" disabled={saving || !bulkReady} onClick={() => void applyBulk()}>{saving ? "Saving…" : "Apply"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** A deal starts from a lead: find the lead, then fill in the deal. */
function NewDealDialog({ open, onOpenChange, crmParam, onSaved }: { open: boolean; onOpenChange: (o: boolean) => void; crmParam: string; onSaved: () => void }) {
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [lead, setLead] = useState<Lead | null>(null);
  useEffect(() => { const t = setTimeout(() => setDebounced(search.trim()), 250); return () => clearTimeout(t); }, [search]);
  const found = useApi<Lead[]>(open && !lead ? `/leads?limit=8&sort=last_activity${debounced ? `&q=${encodeURIComponent(debounced)}` : ""}${crmParam}` : null);
  const choices = (found.data ?? []).filter((l) => l.stage !== "converted" && l.stage !== "lost" && !l.dealId);
  const close = (o: boolean) => { if (!o) { setLead(null); setSearch(""); } onOpenChange(o); };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{lead ? `New deal for ${lead.contactName || lead.company || "this lead"}` : "New deal"}</DialogTitle>
          <DialogDescription>{lead ? "The deal follows the lead's owner and customer." : "Every deal starts from a lead. Find the lead this deal is for."}</DialogDescription>
        </DialogHeader>
        {lead ? (
          <>
            <DealForm leadId={lead.id} customerName={lead.contactName || lead.company || ""} onSaved={() => { toast.success("Deal created"); close(false); onSaved(); }} />
            <button type="button" onClick={() => setLead(null)} className="self-start text-xs text-muted-foreground hover:text-foreground">Choose another lead</button>
          </>
        ) : (
          <div className="flex flex-col gap-2">
            <Input autoFocus value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Name, phone, email or company" aria-label="Find a lead" />
            <div className="max-h-72 overflow-y-auto border border-border">
              {found.loading && <p className="p-3 text-xs text-muted-foreground">Looking…</p>}
              {!found.loading && choices.length === 0 && <p className="p-3 text-xs text-muted-foreground">No open lead without a deal matches. Add the lead on the Leads page first.</p>}
              {choices.map((l) => (
                <button key={l.id} type="button" onClick={() => setLead(l)} className="flex w-full items-center justify-between gap-2 border-b border-border/50 px-3 py-2 text-left text-sm last:border-0 hover:bg-surface-2">
                  <span className="min-w-0"><span className="block truncate font-medium">{l.contactName || l.company || l.phone}</span><span className="block truncate text-[11px] text-muted-foreground">{[l.company, l.phone, l.ownerName].filter(Boolean).join(" · ")}</span></span>
                  <Badge variant="neutral" className="shrink-0 text-[10px]">{l.stage}</Badge>
                </button>
              ))}
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
