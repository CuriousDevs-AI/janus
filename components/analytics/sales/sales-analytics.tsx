"use client";

/**
 * Sales Analytics: every CRM figure for the period, scoped to the person (a rep sees their own,
 * a manager their team, the owner everyone), with one filter bar, comparison to the period before,
 * the definition of each figure on hover, and every number opening the records behind it.
 * All figures come from /v1/crm/analytics; nothing is computed from lists in the browser.
 */
import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, BarChart3, CheckCircle2, Info, SlidersHorizontal } from "lucide-react";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { useApi } from "@/lib/api/use-api";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import type { AgentLine, AnalyticsFunnel, AnalyticsHighlight, AnalyticsMeta, AnalyticsPipeline, AnalyticsReps, AnalyticsResponse, AnalyticsSummary, AnalyticsTarget, AnalyticsTrend, LossLine, RepLine, SourceLine, TrendMetric } from "@/lib/api/analytics-types";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { Sheet, SheetBody, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { BarList, Heatmap, StackedBars, TrendChart, VizStyles, type TrendKind } from "./charts";
import { PRESETS, daysBetween, filterQuery, presetOf, presetRange, rangeLabel, readFilters, type AnalyticsFilters, type Preset } from "./filters";
import { DASH, HIDDEN_FOR_ROLE, count, days, inr, inrAverage, minutes, pct, pipelineBasis } from "./format";
import { useFieldAccess } from "@/lib/field-access";
import { AnalyticsProvider, Card, CsvButton, Definition, DrillLink, Kpi, useAnalytics, type DrillTarget } from "./kit";
import { companyDay } from "@/lib/format";

type Tab = "overview" | "response" | "sources" | "team" | "pipeline";
const TABS: { value: Tab; label: string }[] = [
  { value: "overview", label: "Overview" },
  { value: "response", label: "Response" },
  { value: "sources", label: "Sources" },
  { value: "team", label: "Team" },
  { value: "pipeline", label: "Pipeline & losses" },
];

// A figure on another screen (the Business Overview's tiles) opens its records here with ?drill=.
const LINKED_DRILLS: Record<string, string> = { leads_in: "New leads", deals_won: "Deals won", deals_lost: "Deals lost" };

export function SalesAnalytics() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const crm = useCrmContext();
  const meta = useApi<AnalyticsMeta>("/crm/analytics/meta");
  const today = meta.data?.today ?? companyDay();
  const filters = React.useMemo(() => readFilters(new URLSearchParams(params.toString()), today), [params, today]);
  const rawTab = params.get("tab");
  const tab: Tab = TABS.some((t) => t.value === rawTab) ? (rawTab as Tab) : "overview";
  const rawCrm = params.get("crm");
  const crmId = crm.multiCrm && rawCrm && crm.crms.some((c) => c.id === rawCrm) ? rawCrm : null;
  const query = filterQuery(filters, crmId);
  const rawDrill = params.get("drill");
  const linkedDrill = rawDrill && Object.hasOwn(LINKED_DRILLS, rawDrill) ? { metric: rawDrill, title: LINKED_DRILLS[rawDrill] } : null;

  const go = React.useCallback((next: Partial<AnalyticsFilters>, nextTab: Tab = tab, nextCrm: string | null = crmId) => {
    const q = new URLSearchParams(filterQuery({ ...filters, ...next }));
    q.set("workspace", "crm-sales");
    if (nextTab !== "overview") q.set("tab", nextTab);
    if (nextCrm) q.set("crm", nextCrm);
    router.replace(`${pathname}?${q.toString()}`, { scroll: false });
  }, [filters, tab, crmId, pathname, router]);

  const scopeWords = meta.data?.scope === "own" ? "Your own leads, deals and chats." : meta.data?.scope === "team" ? "Your team's leads, deals and chats." : "Everyone's leads, deals and chats.";
  return (
    <AnalyticsProvider meta={meta.data} filters={filters} query={query} crmId={crmId} initialDrill={linkedDrill}>
      <VizStyles />
      <div className="viz-root mx-auto flex w-full max-w-[1400px] flex-col gap-4 px-4 py-5 sm:px-6">
        <PageHeader title="Sales Analytics" description={`${scopeWords} Times and days in India time.`} />
        {meta.error && <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">Sales Analytics could not start: {meta.error} <button type="button" className="underline" onClick={meta.reload}>Retry</button></p>}
        <FilterBar meta={meta.data} filters={filters} today={today} tab={tab} crmId={crmId} onChange={go} />
        <div role="tablist" aria-label="Sales Analytics" className="janus-tab-strip flex gap-1 overflow-x-auto bg-surface-2 p-1">
          {TABS.map((t) => <button key={t.value} type="button" role="tab" aria-selected={tab === t.value} onClick={() => go({}, t.value)}
            className={cn("shrink-0 px-3 py-2 text-[12px] transition-colors", tab === t.value ? "bg-surface font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-surface/70 hover:text-foreground")}>{t.label}</button>)}
        </div>
        {meta.data && <div role="tabpanel">
          {tab === "overview" && <OverviewTab onTab={(t) => go({}, t)} />}
          {tab === "response" && <ResponseTab />}
          {tab === "sources" && <SourcesTab />}
          {tab === "team" && <TeamTab />}
          {tab === "pipeline" && <PipelineTab />}
        </div>}
      </div>
    </AnalyticsProvider>
  );
}

// ── Filter bar ──
const selectClass = "h-9 min-w-0 border border-input bg-surface-2 px-2.5 text-sm text-foreground";

function FilterBar({ meta, filters, today, tab, crmId, onChange }: {
  meta: AnalyticsMeta | undefined;
  filters: AnalyticsFilters;
  today: string;
  tab: Tab;
  crmId: string | null;
  onChange: (next: Partial<AnalyticsFilters>, tab?: Tab, crm?: string | null) => void;
}) {
  const crm = useCrmContext();
  const [open, setOpen] = React.useState(false);
  const preset = presetOf(filters, today, meta?.fiscalYearStart);
  const [custom, setCustom] = React.useState(preset === "custom");
  const active = (filters.owner.length ? 1 : 0) + (filters.source.length ? 1 : 0) + (filters.channel.length ? 1 : 0) + (crmId ? 1 : 0);
  const people = meta?.people ?? [];
  const controls = (
    <div className="flex flex-col gap-3 lg:flex-row lg:flex-wrap lg:items-end">
      <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Period
        <select aria-label="Period" className={selectClass} value={custom ? "custom" : preset} onChange={(e) => {
          const value = e.target.value as Preset;
          if (value === "custom") { setCustom(true); return; }
          setCustom(false);
          const [from, to] = presetRange(value, today, meta?.fiscalYearStart);
          onChange({ from, to });
        }}>
          {PRESETS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
          <option value="custom">Custom dates</option>
        </select>
      </label>
      {(custom || preset === "custom") && <div className="flex gap-2">
        <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">From
          <input type="date" className={selectClass} value={filters.from} max={filters.to} onChange={(e) => e.target.value && onChange({ from: e.target.value })} />
        </label>
        <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">To
          <input type="date" className={selectClass} value={filters.to} min={filters.from} max={today} onChange={(e) => e.target.value && onChange({ to: e.target.value })} />
        </label>
      </div>}
      <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Compare with
        <select aria-label="Compare with" className={selectClass} value={filters.cmp} onChange={(e) => onChange({ cmp: e.target.value as AnalyticsFilters["cmp"] })}>
          <option value="previous">The days just before</option>
          <option value="last_year">The same days last year</option>
          <option value="none">No comparison</option>
        </select>
      </label>
      {crm.multiCrm && <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Workspace
        <select aria-label="Workspace" className={selectClass} value={crmId ?? ""} onChange={(e) => onChange({}, tab, e.target.value || null)}>
          <option value="">All my workspaces</option>
          {crm.crms.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </label>}
      {people.length > 0 && <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Person
        <select aria-label="Person" className={selectClass} value={filters.owner[0] ?? ""} onChange={(e) => onChange({ owner: e.target.value ? [e.target.value] : [] })}>
          <option value="">{meta?.scope === "company" ? "Everyone" : "My whole team"}</option>
          {people.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
          {meta?.showUnassigned && <option value="unassigned">Unassigned leads</option>}
        </select>
      </label>}
      <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Source
        <select aria-label="Source" className={selectClass} value={filters.source[0] ?? ""} onChange={(e) => onChange({ source: e.target.value ? [e.target.value] : [] })}>
          <option value="">All sources</option>
          {(meta?.sources ?? []).map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </label>
      {tab === "response" && <label className="flex flex-col gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Channel
        <select aria-label="Channel" className={selectClass} value={filters.channel[0] ?? ""} onChange={(e) => onChange({ channel: e.target.value ? [e.target.value] : [] })}>
          <option value="">WhatsApp and email</option>
          <option value="whatsapp">WhatsApp</option>
          <option value="email">Email</option>
        </select>
      </label>}
      {active > 0 && <Button size="sm" variant="ghost" onClick={() => onChange({ owner: [], source: [], channel: [] }, tab, null)}>Clear filters</Button>}
    </div>
  );
  return (
    <div className="sticky top-0 z-20 border border-border bg-surface/95 p-3 backdrop-blur">
      <div className="hidden lg:block">{controls}</div>
      <div className="flex items-center justify-between gap-2 lg:hidden">
        <div className="min-w-0 text-sm"><p className="truncate font-medium">{rangeLabel(filters.from, filters.to)}</p><p className="text-xs text-muted-foreground">{daysBetween(filters.from, filters.to)} days{filters.cmp !== "none" && ", compared"}</p></div>
        <Button size="sm" variant="secondary" onClick={() => setOpen(true)}><SlidersHorizontal className="size-3.5" />Filters{active ? ` (${active})` : ""}</Button>
      </div>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent>
          <SheetHeader><SheetTitle>Filters</SheetTitle></SheetHeader>
          <SheetBody>{controls}<Button className="mt-5 w-full" onClick={() => setOpen(false)}>Show figures</Button></SheetBody>
        </SheetContent>
      </Sheet>
    </div>
  );
}

// ── Helpers ──
function usePart<T>(part: string, extra = "") {
  const { query } = useAnalytics();
  return useApi<T>(`/crm/analytics/${part}?${query}${extra}`);
}

function previousRange(p: { previous: { start: string; end: string } | null }) {
  return p.previous ? { from: p.previous.start, to: p.previous.end } : undefined;
}

function bucketFor(from: string, to: string): "day" | "week" | "month" {
  const n = daysBetween(from, to);
  return n <= 62 ? "day" : n <= 190 ? "week" : "month";
}

// ── Overview ──
const TRENDS: Record<TrendMetric, { label: string; kind: TrendKind }> = {
  leads: { label: "New leads", kind: "count" },
  contacted_fast: { label: "Contacted ≤ 1 h", kind: "pct" },
  won_deals: { label: "Deals won", kind: "count" },
  won_value: { label: "Won value", kind: "money" },
  win_rate: { label: "Win rate", kind: "pct" },
  avg_deal: { label: "Average deal", kind: "money" },
  cycle: { label: "Sales cycle", kind: "days" },
};

/** True when the person's role hides Deal value: the server sends no money, so none is drawn. */
function useValueHidden(): boolean {
  return useFieldAccess().hidden("amount");
}

/** One figure over the period, for a card's trend line. */
function useSpark(metric: TrendMetric, onOpen: (m: TrendMetric) => void) {
  const { filters } = useAnalytics();
  const trend = usePart<AnalyticsTrend>("trend", `&metric=${metric}&bucket=${bucketFor(filters.from, filters.to)}&cmp=none`);
  const values = trend.data?.points.map((p) => (p.value === null ? null : Number(p.value)));
  return values ? { values, onOpen: () => onOpen(metric) } : undefined;
}

function OverviewTab({ onTab }: { onTab: (tab: Tab) => void }) {
  const summary = usePart<AnalyticsSummary>("summary");
  const s = summary.data;
  const c = s?.current;
  const b = s?.before ?? null;
  const loading = summary.loading && !s;
  const prevRange = s ? previousRange(s) : undefined;
  const valueHidden = useValueHidden();
  const [metric, setMetric] = React.useState<TrendMetric>("leads");
  const chart = React.useRef<HTMLDivElement>(null);
  const open = React.useCallback((m: TrendMetric) => {
    setMetric(m);
    chart.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, []);
  const spark = {
    leads: useSpark("leads", open),
    contacted: useSpark("contacted_fast", open),
    won: useSpark("won_deals", open),
    value: useSpark("won_value", open),
    rate: useSpark("win_rate", open),
    avg: useSpark("avg_deal", open),
    cycle: useSpark("cycle", open),
  };
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <HighlightsCard />
        <TargetCard />
      </div>
      {summary.error && <Card title="Headline figures" error={summary.error} onRetry={summary.reload} />}
      <div className={cn("grid grid-cols-2 gap-2 lg:grid-cols-4", summary.loading && s && "opacity-60")}>
        <Kpi label="New leads" definition="leads_in" loading={loading} value={count(c?.leadsIn)} numeric={c?.leadsIn} previous={b?.leadsIn} previousText={count(b?.leadsIn)} drill={{ metric: "leads_in", title: "New leads" }} previousRange={prevRange} spark={spark.leads} />
        <Kpi label="Contacted ≤ 1 h" definition="contacted_fast" loading={loading} value={pct(c?.contactedFastPct)} numeric={c?.contactedFastPct} previous={b?.contactedFastPct ?? (b ? null : undefined)} previousText={pct(b?.contactedFastPct)} detail={c ? `${count(c.contactedFast)} of ${count(c.leadsIn)}` : undefined} drill={{ metric: "contacted_fast", title: "Contacted within 1 hour" }} previousRange={prevRange} spark={spark.contacted} />
        <Kpi label="Deals won" definition="deals_won" loading={loading} value={count(c?.dealsWon)} numeric={c?.dealsWon} previous={b?.dealsWon} previousText={count(b?.dealsWon)} drill={{ metric: "deals_won", title: "Deals won" }} previousRange={prevRange} spark={spark.won} />
        {valueHidden
          ? <Kpi label="Won value" definition="won_value" loading={loading} value={HIDDEN_FOR_ROLE} detail={c ? `${count(c.dealsWon)} ${c.dealsWon === 1 ? "deal" : "deals"} won` : undefined} drill={{ metric: "won_value", title: "Deals won" }} previousRange={prevRange} />
          : <Kpi label="Won value" definition="won_value" loading={loading} value={inr(c?.wonValue)} numeric={c ? Number(c.wonValue) : null} previous={b ? Number(b.wonValue) : undefined} previousText={inr(b?.wonValue)} drill={{ metric: "won_value", title: "Won value" }} previousRange={prevRange} spark={spark.value} />}
        <Kpi label="Win rate" definition="win_rate" loading={loading} value={pct(c?.winRate)} numeric={c?.winRate} previous={b?.winRate ?? (b ? null : undefined)} previousText={pct(b?.winRate)} detail={c ? `${count(c.dealsWon)} won · ${count(c.dealsLost)} lost` : undefined} drill={{ metric: "deals_lost", title: "Deals lost" }} previousRange={prevRange} spark={spark.rate} />
        {valueHidden
          ? <Kpi label="Open pipeline" definition="open_pipeline" loading={loading} value={HIDDEN_FOR_ROLE} detail={s ? `${count(s.now.openDeals)} open ${s.now.openDeals === 1 ? "deal" : "deals"} · now` : undefined} drill={{ metric: "open_pipeline", title: "Open deals" }} previousRange={prevRange} />
          : <Kpi label="Open pipeline" definition="open_pipeline" loading={loading} value={inr(s?.now.openValue, true)} detail={s ? `${count(s.now.openDeals)} deals · weighted ${inr(s.now.weightedValue, true)} · now` : undefined} drill={{ metric: "open_pipeline", title: "Open deals" }} previousRange={prevRange} />}
        {valueHidden
          ? <Kpi label="Average deal" definition="avg_deal" loading={loading} value={HIDDEN_FOR_ROLE} />
          : <Kpi label="Average deal" definition="avg_deal" loading={loading} value={inrAverage(c?.avgDeal)} numeric={c?.avgDeal ? Number(c.avgDeal) : null} previous={b ? (b.avgDeal ? Number(b.avgDeal) : null) : undefined} previousText={inrAverage(b?.avgDeal)} spark={spark.avg} />}
        <Kpi label="Sales cycle" definition="cycle" good="down" loading={loading} value={days(c?.cycleMedianDays)} numeric={c?.cycleMedianDays} previous={b ? b.cycleMedianDays : undefined} previousText={days(b?.cycleMedianDays)} detail={c?.cycleMeanDays !== null && c?.cycleMeanDays !== undefined ? `Average${c.cycleMeanDays < 1 ? ": " : " "}${c.cycleMeanDays < 1 ? days(c.cycleMeanDays).toLowerCase() : days(c.cycleMeanDays)}` : undefined} spark={spark.cycle} />
      </div>
      {s && <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
        <MiniFigure label="Not yet contacted" definition="not_contacted" value={c!.notContacted} warn drill={{ metric: "not_contacted", title: "Not yet contacted" }} />
        <MiniFigure label="Contacted, not logged" definition="contacted_unlogged" value={c!.contactedUnlogged} warn drill={{ metric: "contacted_unlogged", title: "Marked contacted, nothing logged" }} />
        <MiniFigure label="Overdue follow-ups" definition="overdue_followups" value={s.now.overdueFollowUps} warn drill={{ metric: "overdue_followups", title: "Overdue follow-ups" }} />
        <MiniFigure label="Overdue tasks" definition="overdue_activities" value={s.now.overdueActivities} warn drill={{ metric: "overdue_activities", title: "Overdue tasks" }} />
        <MiniFigure label="Leads dropped" definition="leads_dropped" value={c!.leadsDropped} drill={{ metric: "leads_dropped", title: "Leads dropped" }} />
      </div>}
      {prevRange && <p className="text-xs text-muted-foreground">Compared with {rangeLabel(prevRange.from, prevRange.to)}. Open pipeline, overdue follow-ups and tasks are as of now. Click a card&apos;s line to open its chart.</p>}
      <div className="grid gap-4 lg:grid-cols-2">
        <div ref={chart} className="min-w-0 scroll-mt-24"><TrendCard metric={metric} onMetric={setMetric} /></div>
        <FunnelCard />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <RepsCard top={5} onMore={() => onTab("team")} />
        <LossesCard top={5} onMore={() => onTab("pipeline")} />
      </div>
    </div>
  );
}

const TONES = {
  bad: { icon: AlertTriangle, className: "text-amber-700 dark:text-amber-400", word: "Needs attention" },
  good: { icon: CheckCircle2, className: "text-success", word: "Going well" },
  info: { icon: Info, className: "text-accent", word: "Worth knowing" },
} as const;

/** What changed and what needs attention, in plain sentences; each opens its records. */
function HighlightsCard() {
  const found = usePart<AnalyticsHighlight[]>("highlights");
  const { openDrill } = useAnalytics();
  const rows = found.data ?? [];
  return (
    <Card title="What changed" description="Worked out from the figures below, worst news first. Click one to see its records."
      loading={found.loading && !found.data} error={found.error} onRetry={found.reload}
      empty={found.data && rows.length === 0 ? "Nothing stands out: no big changes, and nothing waiting." : false}>
      <ul className="flex flex-col divide-y divide-border">
        {rows.map((h, i) => {
          const tone = TONES[h.tone];
          const Icon = tone.icon;
          const body = <><Icon className={cn("mt-0.5 size-4 shrink-0", tone.className)} aria-hidden /><span className="sr-only">{tone.word}: </span><span className="min-w-0 text-sm">{h.text}</span></>;
          return <li key={i} className="py-2 first:pt-0 last:pb-0">
            {h.metric
              ? <button type="button" onClick={() => openDrill({ metric: h.metric!, bucket: h.bucket ?? undefined, title: h.text })} className="flex w-full items-start gap-2 text-left hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">{body}</button>
              : <p className="flex items-start gap-2">{body}</p>}
          </li>;
        })}
      </ul>
    </Card>
  );
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** This calendar month against its target: won so far, on track, needed per day, closing. */
function TargetCard() {
  const target = usePart<AnalyticsTarget>("target");
  const session = useSession();
  const t = target.data;
  const month = t ? MONTHS[Number(t.monthStart.slice(5, 7)) - 1] : "This month";
  const of = t?.targetOf === "person" ? "Personal target" : t?.targetOf === "people" ? "Team members' targets" : t?.targetOf === "workspace" ? "Workspace target" : "Company target";
  const share = t?.pctOfTarget ?? 0;
  const pace = t?.onTrackPct ?? 0;
  const daysLeft = t ? t.daysTotal - t.daysGone + 1 : 0;
  const valueHidden = useValueHidden();
  if (valueHidden) {
    // No money, and no share of a target (the won value could be worked back from it).
    return (
      <Card title={`${month} so far`} definition="target" description={t ? `Day ${t.daysGone} of ${t.daysTotal}. Deal value and targets are hidden for your role.` : undefined}
        loading={target.loading && !t} error={target.error} onRetry={target.reload}>
        {t && <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          <div><dt className="text-xs text-muted-foreground">Deals won</dt><dd><DrillLink target={{ metric: "deals_won", title: `Won in ${month}`, range: { from: t.monthStart, to: t.today } }} className="text-2xl font-semibold">{count(t.wonDeals)}</DrillLink></dd></div>
          <div><dt className="text-xs text-muted-foreground">Days left, today included</dt><dd className="text-2xl font-semibold tabular-nums">{daysLeft}</dd></div>
          <div className="col-span-2 flex items-center justify-between gap-2 border-t border-border pt-2">
            <dt className="flex items-center gap-1.5 text-xs text-muted-foreground">Closing by {Number(t.monthEnd.slice(8, 10))} {month.slice(0, 3)}<Definition id="closing" /></dt>
            <dd className="text-right tabular-nums"><DrillLink target={{ metric: "closing", title: `Expected to close in ${month}` }} className="font-medium">{count(t.closingDeals)} {t.closingDeals === 1 ? "deal" : "deals"}</DrillLink><span className="block text-xs text-muted-foreground">{HIDDEN_FOR_ROLE}</span></dd>
          </div>
        </dl>}
      </Card>
    );
  }
  return (
    <Card title={`${month} so far`} definition="target" description={t ? `Day ${t.daysGone} of ${t.daysTotal}. Won value before GST.` : undefined}
      loading={target.loading && !t} error={target.error} onRetry={target.reload}>
      {t && <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <DrillLink target={{ metric: "won_value", title: `Won in ${month}`, range: { from: t.monthStart, to: t.today } }} className="text-2xl font-semibold">{inr(t.won)}</DrillLink>
          <span className="text-sm text-muted-foreground">{t.target ? <>of {inr(t.target)} · {pct(t.pctOfTarget)}<span className="block text-right text-xs">{of}</span></> : `${count(t.wonDeals)} ${t.wonDeals === 1 ? "deal" : "deals"} won`}</span>
        </div>
        {t.target && <div className="relative h-3 w-full" style={{ background: "var(--viz-track)" }} role="img" aria-label={`${pct(t.pctOfTarget)} of the target won${t.onTrack ? `; on track for ${pct(t.onTrackPct)}` : ""}`}>
          <div className="h-3" style={{ width: `${Math.min(100, share)}%`, background: share >= 100 ? "var(--viz-3)" : "var(--viz-1)" }} />
          {t.onTrack && <div className="absolute top-[-3px] h-[18px] w-[2px]" style={{ left: `calc(${Math.min(100, pace)}% - 1px)`, background: "var(--foreground)" }} title={`On track for ${inr(Math.round(Number(t.onTrack)), true)} at today's pace`} />}
        </div>}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          <div><dt className="text-xs text-muted-foreground">{t.onTrack ? "On track for, at today's pace" : "On track for"}</dt><dd className="font-medium tabular-nums">{t.onTrack ? <>{inr(Math.round(Number(t.onTrack)), true)}{t.onTrackPct != null && <span className={cn("ml-1 text-xs", t.onTrackPct >= 100 ? "text-success" : "text-amber-700 dark:text-amber-400")}>{pct(t.onTrackPct)}</span>}</> : <span className="text-muted-foreground" title="A pace is projected from the 7th of the month">Too early to project</span>}</dd></div>
          <div><dt className="text-xs text-muted-foreground">{t.target ? "Needed per day" : "Days left, today included"}</dt><dd className="font-medium tabular-nums">{t.target ? (Number(t.neededPerDay ?? 0) === 0 ? "Target reached" : `${inr(Math.ceil(Number(t.neededPerDay)), true)} · ${daysLeft} ${daysLeft === 1 ? "day" : "days"} left`) : daysLeft}</dd></div>
          <div className="col-span-2 flex items-center justify-between gap-2 border-t border-border pt-2">
            <dt className="flex items-center gap-1.5 text-xs text-muted-foreground">Closing by {Number(t.monthEnd.slice(8, 10))} {month.slice(0, 3)}<Definition id="closing" /></dt>
            <dd className="text-right tabular-nums"><DrillLink target={{ metric: "closing", title: `Expected to close in ${month}` }} className="font-medium">{count(t.closingDeals)} {t.closingDeals === 1 ? "deal" : "deals"} · {inr(t.closingValue, true)}</DrillLink><span className="block text-xs text-muted-foreground">weighted {inr(t.closingWeighted, true)}</span></dd>
          </div>
        </dl>
        {!t.target && <p className="text-xs text-muted-foreground">No bookings target covers these figures this month. {can(session, "goals:manage") ? <Link href="/forecast?workspace=crm-sales" className="text-accent underline-offset-4 hover:underline">Set one on Forecast</Link> : "A manager can set one on Forecast."}</p>}
      </div>}
    </Card>
  );
}

function MiniFigure({ label, definition, value, drill, warn }: { label: string; definition: string; value: number; drill: DrillTarget; warn?: boolean }) {
  return (
    <div className="flex items-center justify-between gap-2 border border-border bg-surface px-3 py-2">
      <span className="flex min-w-0 items-center gap-1.5 text-xs leading-snug text-muted-foreground"><span className="min-w-0">{label}</span><Definition id={definition} /></span>
      <DrillLink target={drill} className={cn("text-sm font-semibold", warn && value > 0 && "text-amber-700 dark:text-amber-400")}>{count(value)}</DrillLink>
    </div>
  );
}

function TrendCard({ metric, onMetric }: { metric: TrendMetric; onMetric: (m: TrendMetric) => void }) {
  const { filters } = useAnalytics();
  const bucket = bucketFor(filters.from, filters.to);
  const trend = usePart<AnalyticsTrend>("trend", `&metric=${metric}&bucket=${bucket}`);
  const info = TRENDS[metric];
  const valueHidden = useValueHidden();
  // A money trend for a role that hides Deal value: the server sends no points.
  const hidden = Boolean(trend.data?.hidden);
  const empty = !hidden && trend.data && trend.data.points.every((p) => !Number(p.value ?? 0) && !Number(p.previous ?? 0));
  const metrics = (Object.keys(TRENDS) as TrendMetric[]).filter((m) => !valueHidden || TRENDS[m].kind !== "money" || m === metric);
  return (
    <Card title={`${info.label} by ${bucket}`} description={info.kind === "count" || info.kind === "money" ? "Every day, week or month is shown, including those with none." : "Gaps are where there was nothing to measure."}
      action={<select aria-label="Trend" className={selectClass} value={metric} onChange={(e) => onMetric(e.target.value as TrendMetric)}>{metrics.map((m) => <option key={m} value={m}>{TRENDS[m].label}</option>)}</select>}
      loading={trend.loading && !trend.data} error={trend.error} onRetry={trend.reload} empty={empty ? "Nothing in this period or the one before." : false}>
      {hidden && <p className="py-10 text-center text-sm text-muted-foreground">{HIDDEN_FOR_ROLE}: your role does not include deal value, so this chart is not drawn.</p>}
      {trend.data && !hidden && <TrendChart points={trend.data.points} bucket={trend.data.bucket} kind={info.kind} label={info.label} />}
    </Card>
  );
}

export function FunnelCard() {
  const funnel = usePart<AnalyticsFunnel>("funnel");
  const f = funnel.data;
  return (
    <Card title="Conversion funnel" definition="funnel" description="This period's leads by the furthest stage each has reached by today: Contacted counts every lead moved to Contacted or later."
      loading={funnel.loading && !f} error={funnel.error} onRetry={funnel.reload} empty={f && f.steps[0].count === 0 ? "No leads came in during this period." : false}>
      {f && <>
        <BarList rows={f.steps.map((step) => ({
          key: step.key, label: step.label, value: step.count,
          note: step.key === "leads" ? undefined : `${pct(step.pctOfLeads)} of leads${step.pctOfPrevious !== null ? ` · ${pct(step.pctOfPrevious)} of step before` : ""}`,
          drill: { metric: "funnel", bucket: step.key, title: `Funnel: ${step.label}` },
        }))} />
        <p className="mt-3 text-xs text-muted-foreground">Of these leads, lost so far: <DrillLink target={{ metric: "funnel", bucket: "lost", title: "Funnel: lost" }} className="font-medium text-foreground">{count(f.lost)}</DrillLink>{f.lostPrevious !== null && ` · ${count(f.lostPrevious)} in the comparison period`}. A recent period has had less time to close.</p>
      </>}
    </Card>
  );
}

// ── Response ──
function ResponseTab() {
  const response = usePart<AnalyticsResponse>("response");
  const r = response.data;
  const c = r?.current;
  const b = r?.before ?? null;
  const loading = response.loading && !r;
  const prevRange = r ? previousRange(r) : undefined;
  if (response.error) return <Card title="Response" error={response.error} onRetry={response.reload} />;
  return (
    <div className="flex flex-col gap-4">
      <div className={cn("grid grid-cols-2 gap-2 lg:grid-cols-3 xl:grid-cols-6", response.loading && r && "opacity-60")}>
        <Kpi label="Speed to lead" definition="speed_to_lead" good="down" loading={loading} value={minutes(c?.speedMedianMinutes)} numeric={c?.speedMedianMinutes} previous={b ? b.speedMedianMinutes : undefined} previousText={minutes(b?.speedMedianMinutes)} detail={c ? `p90 ${minutes(c.speedP90Minutes)} · ${count(c.touched)} of ${count(c.leadsIn)} new leads got a first call or message` : undefined} drill={{ metric: "leads_in", title: "New leads (with first contact)" }} previousRange={prevRange} />
        <Kpi label="Not yet contacted" definition="not_contacted" good="down" loading={loading} value={count(c?.notContacted)} numeric={c?.notContacted} previous={b?.notContacted} previousText={count(b?.notContacted)} drill={{ metric: "not_contacted", title: "Not yet contacted" }} previousRange={prevRange} />
        <Kpi label="First response" definition="frt" good="down" loading={loading} value={minutes(c?.frtMedianMinutes)} numeric={c?.frtMedianMinutes} previous={b ? b.frtMedianMinutes : undefined} previousText={minutes(b?.frtMedianMinutes)} detail={c ? `p90 ${minutes(c.frtP90Minutes)} · ${count(c.firstWaits)} new chats` : undefined} drill={{ metric: "frt", title: "First waits answered" }} previousRange={prevRange} />
        <Kpi label="Target met" definition="sla_met" loading={loading} value={pct(c?.slaMetPct)} numeric={c?.slaMetPct} previous={b ? b.slaMetPct : undefined} previousText={pct(b?.slaMetPct)} detail={c ? (c.slaMeasured ? `${count(c.slaMet)} of ${count(c.slaMeasured)} waits` : "No reply target set on your numbers") : undefined} drill={{ metric: "sla_measured", title: "Waits with a reply target" }} previousRange={prevRange} />
        <Kpi label="Missed chats" definition="missed" good="down" loading={loading} value={count(c?.missed)} numeric={c?.missed} previous={b?.missed} previousText={count(b?.missed)} drill={{ metric: "missed", title: "Missed chats" }} previousRange={prevRange} />
        <Kpi label="Waiting now" definition="waiting_now" loading={loading} value={count(r?.waitingNow)} detail={r?.oldestWaitMinutes ? `Longest ${minutes(r.oldestWaitMinutes)}` : r ? "Nobody waiting" : undefined} drill={{ metric: "waiting_now", title: "Waiting for a reply now" }} previousRange={prevRange} />
      </div>
      {c && <p className="text-xs text-muted-foreground">Reply time over all waits: median {minutes(c.replyMedianMinutes)}, p90 {minutes(c.replyP90Minutes)} ({count(c.replied)} of {count(c.waits)} answered). <DrillLink target={{ metric: "auto_replied", title: "Automatic replies" }} className="font-medium text-foreground">{count(c.autoReplied)}</DrillLink> {c.autoReplied === 1 ? "wait" : "waits"} got an automatic reply first; those are not counted as responses. Clock time, not business hours.</p>}
      <AgentsCard response={r} loading={loading} />
      <Card title="When replies are slow" description="Median reply time by the hour the customer wrote, India time." loading={loading} empty={r && r.heatmap.length === 0 ? "No answered chats in this period." : false}>
        {r && <Heatmap cells={r.heatmap} />}
      </Card>
    </div>
  );
}

function AgentsCard({ response, loading }: { response: AnalyticsResponse | undefined; loading: boolean }) {
  const agents = response?.agents ?? [];
  const header = ["Person", "Waits", "Answered", "Median first response (min)", "Median reply (min)", "Target met %", "Missed", "Waiting now"];
  return (
    <Card title="By person" description="Each wait belongs to whoever answered it, else whoever had the chat." loading={loading} empty={response && agents.length === 0 ? "No customer chats in this period." : false}
      action={<CsvButton name="response-by-person" header={header} rows={() => agents.map((a) => [a.name, a.waits, a.replied, a.frtMedianMinutes ?? "", a.replyMedianMinutes ?? "", a.slaMetPct ?? "", a.missed, a.waitingNow])} disabled={!agents.length} />}>
      <ResponsiveTable<AgentLine> rows={agents} rowKey={(a) => a.userId ?? "nobody"} columns={[
        { label: "Person", cell: (a) => a.name, primary: true },
        { label: "Waits", numeric: true, cell: (a) => count(a.waits) },
        { label: "Answered", numeric: true, cell: (a) => count(a.replied) },
        { label: "First response", numeric: true, cell: (a) => minutes(a.frtMedianMinutes) },
        { label: "Reply time", numeric: true, cell: (a) => minutes(a.replyMedianMinutes) },
        { label: "Target met", numeric: true, cell: (a) => pct(a.slaMetPct) },
        { label: "Missed", numeric: true, cell: (a) => count(a.missed) },
        { label: "Waiting now", numeric: true, cell: (a) => count(a.waitingNow) },
      ]} />
    </Card>
  );
}

// ── Sources ──
function SourcesTab() {
  const sources = usePart<SourceLine[]>("sources");
  const rows = sources.data ?? [];
  const valueHidden = useValueHidden();
  const header = ["Source", "Leads in", "Contacted ≤ 1 h", "Contacted ≤ 1 h %", "Not contacted", "Qualified", "Deals created", "Won", "Won value (₹)", "Win %", "Lost", "Open", "Revenue won in period (₹)"]
    .filter((h) => !valueHidden || !h.includes("(₹)"));
  const csvRow = (r: SourceLine) => valueHidden
    ? [r.label, r.leads, r.contactedFast, r.contactedFastPct ?? "", r.notContacted, r.qualified, r.deals, r.won, r.winPct ?? "", r.lost, r.open]
    : [r.label, r.leads, r.contactedFast, r.contactedFastPct ?? "", r.notContacted, r.qualified, r.deals, r.won, r.wonValue, r.winPct ?? "", r.lost, r.open, r.revenue];
  const drill = (src: SourceLine, measure: string, title: string): DrillTarget => ({ metric: `source_${measure}`, bucket: src.source, title: `${src.label}: ${title}` });
  const loading = sources.loading && !sources.data;
  const empty = sources.data && rows.length === 0 ? "No leads came in, and no deals were won, in this period." : false;
  return (
    <div className="flex flex-col gap-4">
      <Card title="Where leads come from, and how they end" description="This period's leads by source: won, still open, or lost by today." loading={loading} error={sources.error} onRetry={sources.reload} empty={empty}>
        <StackedBars segments={[{ key: "won", label: "Won", color: "var(--viz-3)" }, { key: "open", label: "Still open", color: "var(--viz-1)" }, { key: "lost", label: "Lost", color: "var(--viz-2)" }]}
          rows={rows.filter((r) => r.leads > 0).map((r) => ({ key: r.source, label: r.label, total: r.leads, parts: { won: r.won, open: r.open, lost: r.lost }, drill: (seg) => drill(r, seg, seg === "won" ? "won" : seg === "open" ? "still open" : "lost") }))} />
      </Card>
      <Card title="Sources" description={valueHidden ? `Won counts this period's leads won by today. Won value and revenue: ${HIDDEN_FOR_ROLE.toLowerCase()}.` : "Won counts this period's leads won by today. Revenue counts deals won in the period, whatever month their lead came in."} loading={loading} error={sources.error} onRetry={sources.reload} empty={empty}
        action={<CsvButton name="sources" header={header} disabled={!rows.length} rows={() => rows.map(csvRow)} />}>
        <ResponsiveTable<SourceLine> rows={rows} rowKey={(r) => r.source} columns={[
          { label: "Source", cell: (r) => r.label, primary: true },
          { label: "Leads in", numeric: true, cell: (r) => <DrillLink target={drill(r, "leads", "leads in")}>{count(r.leads)}</DrillLink> },
          { label: "Contacted ≤ 1 h", numeric: true, definition: "contacted_fast", cell: (r) => <DrillLink target={drill(r, "contacted_fast", "contacted within 1 hour")}>{pct(r.contactedFastPct)}</DrillLink> },
          { label: "Not contacted", numeric: true, definition: "not_contacted", cell: (r) => <DrillLink target={drill(r, "not_contacted", "not yet contacted")}>{count(r.notContacted)}</DrillLink> },
          { label: "Qualified", numeric: true, cell: (r) => <DrillLink target={drill(r, "qualified", "qualified")}>{pct(r.qualifiedPct)}</DrillLink> },
          { label: "Deals", numeric: true, cell: (r) => <DrillLink target={drill(r, "deal", "deals created")}>{count(r.deals)}</DrillLink> },
          { label: "Won", numeric: true, cell: (r) => <DrillLink target={drill(r, "won", "won")}>{valueHidden ? count(r.won) : <>{count(r.won)} · {inr(r.wonValue, true)}</>}</DrillLink> },
          { label: "Win %", numeric: true, cell: (r) => pct(r.winPct) },
          { label: "Lost", numeric: true, cell: (r) => <DrillLink target={drill(r, "lost", "lost")}>{count(r.lost)}</DrillLink> },
          ...(valueHidden ? [] : [{ label: "Revenue in period", numeric: true, definition: "source_revenue", cell: (r: SourceLine) => <DrillLink target={drill(r, "revenue", "won in period")}>{inr(r.revenue, true)}</DrillLink> }]),
        ]} />
      </Card>
    </div>
  );
}

// ── Team ──
function TeamTab() {
  return <RepsCard />;
}

export function RepsCard({ top, onMore }: { top?: number; onMore?: () => void }) {
  const reps = usePart<AnalyticsReps>("reps");
  const data = reps.data;
  const all = data?.rows ?? [];
  const rows = top ? all.filter((r) => r.kind !== "median").slice(0, top) : all;
  const bucket = (r: RepLine) => r.ownerId ?? "unassigned";
  const drill = (r: RepLine, measure: string, title: string): DrillTarget | null => r.kind === "median" ? null : { metric: `rep_${measure}`, bucket: bucket(r), title: `${r.name}: ${title}` };
  const cellLink = (r: RepLine, measure: string, title: string, text: string) => { const t = drill(r, measure, title); return t ? <DrillLink target={t}>{text}</DrillLink> : text; };
  const valueHidden = useValueHidden();
  const header = valueHidden
    ? ["Person", "Leads assigned", "Open leads", "Not contacted", "Speed to lead (min)", "Calls", "Connected", "Connected %", "Tasks due", "Done on time", "On time %", "Won", "Lost", "Win rate %"]
    : ["Person", "Leads assigned", "Open leads", "Not contacted", "Speed to lead (min)", "Calls", "Connected", "Connected %", "Tasks due", "Done on time", "On time %", "Won", "Won value (₹)", "Lost", "Win rate %", "Open pipeline (₹)", "Target (₹)", "Attainment %"];
  const csvRow = (r: RepLine) => valueHidden
    ? [r.name, r.leads, r.openLeads, r.notContacted, r.speedMedianMinutes ?? "", r.calls, r.connected, r.connectedPct ?? "", r.tasksDue, r.onTime, r.onTimePct ?? "", r.won, r.lost, r.winRate ?? ""]
    : [r.name, r.leads, r.openLeads, r.notContacted, r.speedMedianMinutes ?? "", r.calls, r.connected, r.connectedPct ?? "", r.tasksDue, r.onTime, r.onTimePct ?? "", r.won, r.wonValue, r.lost, r.winRate ?? "", r.openValue, r.target ?? "", r.attainmentPct ?? ""];
  const described = data?.ownOnly ? "Your own figures, beside the middle of your team (no names)." : "Won value is split-credited. Deals won and lost count by the day they closed; open figures are as of now.";
  return (
    <Card title={top ? "Leaderboard" : "Team: activity against outcome"} description={valueHidden ? `${described} Won value, pipeline and targets: ${HIDDEN_FOR_ROLE.toLowerCase()}.` : described}
      loading={reps.loading && !data} error={reps.error} onRetry={reps.reload} empty={data && all.length === 0 ? "Nobody has leads, deals or activities in this period." : false}
      action={top ? onMore && <Button size="sm" variant="ghost" onClick={onMore}>Full team</Button> : <CsvButton name="team" header={header} disabled={!all.length} rows={() => all.map(csvRow)} />}>
      <ResponsiveTable<RepLine> rows={rows} rowKey={(r) => `${r.kind}-${r.ownerId}`} rowClass={(r) => r.kind === "median" ? "text-muted-foreground" : ""} columns={[
        { label: "Person", primary: true, cell: (r) => r.kind === "median" ? <em>Team median</em> : r.name },
        { label: "Leads", numeric: true, cell: (r) => cellLink(r, "leads", "leads assigned", count(r.leads)) },
        ...(top ? [] : [
          { label: "Not contacted", numeric: true, definition: "not_contacted", cell: (r: RepLine) => cellLink(r, "not_contacted", "not yet contacted", count(r.notContacted)) },
          { label: "Speed to lead", numeric: true, definition: "speed_to_lead", cell: (r: RepLine) => minutes(r.speedMedianMinutes) },
          { label: "Calls", numeric: true, definition: "calls", cell: (r: RepLine) => cellLink(r, "calls", "calls", count(r.calls)) },
          { label: "Connected", numeric: true, definition: "connected", cell: (r: RepLine) => r.kind === "unassigned" ? DASH : <>{cellLink(r, "connected", "connected calls", count(r.connected))} <span className="text-xs text-muted-foreground">{pct(r.connectedPct)}</span></> },
          { label: "On time", numeric: true, definition: "on_time", cell: (r: RepLine) => r.kind === "unassigned" ? DASH : <>{cellLink(r, "on_time", "done on time", `${count(r.onTime)}/${count(r.tasksDue)}`)} <span className="text-xs text-muted-foreground">{pct(r.onTimePct)}</span></> },
        ]),
        { label: "Won", numeric: true, definition: "won_value", cell: (r) => cellLink(r, "won", "deals won", valueHidden ? count(r.won) : `${count(r.won)} · ${inr(r.wonValue, true)}`) },
        { label: "Win rate", numeric: true, definition: "win_rate", cell: (r) => pct(r.winRate) },
        ...(top || valueHidden ? [] : [
          { label: "Open pipeline", numeric: true, cell: (r: RepLine) => cellLink(r, "open_deals", "open deals", inr(r.openValue, true)) },
          ...(data?.targetsShown ? [{ label: "Target", numeric: true, cell: (r: RepLine) => r.target ? `${pct(r.attainmentPct)} of ${inr(r.target, true)}` : DASH }] : []),
        ]),
      ]} />
      {!top && data && !data.targetsShown && <p className="mt-3 text-xs text-muted-foreground">Targets are monthly: choose a single month to see each person&apos;s target and attainment.</p>}
    </Card>
  );
}

// ── Pipeline & losses ──
function PipelineTab() {
  const pipeline = usePart<AnalyticsPipeline>("pipeline");
  const p = pipeline.data;
  const valueHidden = useValueHidden();
  const basis = pipelineBasis(useAnalytics().meta?.scope, p?.unassignedIncluded);
  return (
    <div className="flex flex-col gap-4">
      <Card title="Open pipeline by stage" definition="open_pipeline" description={[valueHidden ? `As of now, by number of deals. Values: ${HIDDEN_FOR_ROLE.toLowerCase()}.` : "As of now, before GST. Weighted uses each stage's probability.", basis].filter(Boolean).join(" ")} loading={pipeline.loading && !p} error={pipeline.error} onRetry={pipeline.reload} empty={p && p.stages.length === 0 ? "No open deals right now." : false}
        action={p && <CsvButton name="pipeline" header={valueHidden ? ["Stage", "Deals"] : ["Stage", "Deals", "Value (₹)", "Weighted (₹)"]} rows={() => p.stages.map((s) => valueHidden ? [s.label, s.deals] : [s.label, s.deals, s.value, s.weighted])} />}>
        {p && <>
          {valueHidden
            ? <BarList format={(n) => count(n)} rows={p.stages.map((s) => ({ key: s.stage, label: s.inPipeline ? s.label : `${s.label} (not a pipeline stage)`, value: s.deals, note: `${s.deals === 1 ? "deal" : "deals"} · value ${HIDDEN_FOR_ROLE.toLowerCase()}`, drill: { metric: "stage", bucket: s.stage, title: `Open at ${s.label}` } }))} />
            : <BarList format={(n) => inr(n, true)} rows={p.stages.map((s) => ({ key: s.stage, label: s.inPipeline ? s.label : `${s.label} (not a pipeline stage)`, value: Number(s.value), note: s.inPipeline ? `${count(s.deals)} ${s.deals === 1 ? "deal" : "deals"} · weighted ${inr(s.weighted, true)}` : `${count(s.deals)} ${s.deals === 1 ? "deal" : "deals"} · weighted as zero until moved to a stage the pipeline has`, drill: { metric: "stage", bucket: s.stage, title: `Open at ${s.label}` } }))} />}
          <p className="mt-3 text-xs text-muted-foreground">
            <DrillLink target={{ metric: "slipped", title: "Close date passed" }} className="font-medium text-foreground">{count(p.slipped)}</DrillLink> open {p.slipped === 1 ? "deal has" : "deals have"} a close date already past, and{" "}
            <DrillLink target={{ metric: "undated", title: "No close date" }} className="font-medium text-foreground">{count(p.undated)}</DrillLink> {p.undated === 1 ? "has" : "have"} none.
          </p>
        </>}
      </Card>
      <LossesCard />
    </div>
  );
}

export function LossesCard({ top, onMore }: { top?: number; onMore?: () => void }) {
  const losses = usePart<LossLine[]>("losses");
  const all = losses.data ?? [];
  const rows = top ? all.slice(0, top) : all;
  const total = all.reduce((sum, r) => sum + r.count, 0);
  const valueHidden = useValueHidden();
  const header = ["Reason", "Deals lost", "Leads dropped", "Total", "Value lost (₹)", "% of lost", "Stage most were at"].filter((h) => !valueHidden || !h.includes("(₹)"));
  const csvRow = (r: LossLine) => valueHidden
    ? [r.label, r.deals, r.leads, r.count, r.pctOfLost ?? "", r.stageAtLoss ?? ""]
    : [r.label, r.deals, r.leads, r.count, r.value, r.pctOfLost ?? "", r.stageAtLoss ?? ""];
  return (
    <Card title="Why we lose" definition="losses" description={valueHidden ? `Deals lost in the period, and leads dropped before becoming a deal. Value lost: ${HIDDEN_FOR_ROLE.toLowerCase()}.` : "Deals lost in the period, and leads dropped before becoming a deal."} loading={losses.loading && !losses.data} error={losses.error} onRetry={losses.reload} empty={losses.data && all.length === 0 ? "Nothing was lost in this period." : false}
      action={top ? onMore && <Button size="sm" variant="ghost" onClick={onMore}>All reasons</Button> : <CsvButton name="losses" header={header} disabled={!all.length} rows={() => all.map(csvRow)} />}>
      <ResponsiveTable<LossLine> rows={rows} rowKey={(r) => r.category} columns={[
        { label: "Reason", primary: true, cell: (r) => r.label },
        { label: "Deals lost", numeric: true, cell: (r) => <DrillLink target={{ metric: "loss_deals", bucket: r.category, title: `Deals lost: ${r.label}` }}>{count(r.deals)}</DrillLink> },
        { label: "Leads dropped", numeric: true, cell: (r) => <DrillLink target={{ metric: "loss_leads", bucket: r.category, title: `Leads dropped: ${r.label}` }}>{count(r.leads)}</DrillLink> },
        { label: "Share", numeric: true, cell: (r) => pct(r.pctOfLost) },
        ...(valueHidden ? [] : [{ label: "Value lost", numeric: true, cell: (r: LossLine) => inr(r.value, true) }]),
        ...(top ? [] : [{ label: "Lost at stage", cell: (r: LossLine) => r.stageAtLoss ?? DASH }]),
      ]} />
      {total > 0 && top && <p className="mt-2 text-xs text-muted-foreground">{count(total)} lost in the period, deals and leads together, whenever they came in.</p>}
    </Card>
  );
}

// ── A table that becomes stacked cards on a phone ──
interface Column<T> { label: string; cell: (row: T) => React.ReactNode; numeric?: boolean; primary?: boolean; definition?: string }

function ResponsiveTable<T>({ rows, columns, rowKey, rowClass }: { rows: T[]; columns: Column<T>[]; rowKey: (row: T) => string; rowClass?: (row: T) => string }) {
  return (
    <>
      <div className="hidden overflow-x-auto md:block">
        <table className="w-full text-sm">
          <thead><tr className="border-b border-border text-left text-[11px] uppercase tracking-wide text-muted-foreground">
            {columns.map((c) => <th key={c.label} scope="col" className={cn("px-2 py-2 font-medium", c.numeric && "text-right")}><span className={cn("inline-flex items-center gap-1", c.numeric && "justify-end")}>{c.label}{c.definition && <Definition id={c.definition} />}</span></th>)}
          </tr></thead>
          <tbody className="divide-y divide-border">{rows.map((row) => <tr key={rowKey(row)} className={rowClass?.(row)}>
            {columns.map((c) => <td key={c.label} className={cn("px-2 py-2", c.numeric && "text-right tabular-nums", c.primary && "font-medium")}>{c.cell(row)}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <ul className="flex flex-col gap-2 md:hidden">{rows.map((row) => <li key={rowKey(row)} className={cn("border border-border p-3", rowClass?.(row))}>
        {columns.filter((c) => c.primary).map((c) => <p key={c.label} className="text-sm font-medium">{c.cell(row)}</p>)}
        <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs">{columns.filter((c) => !c.primary).map((c) => <div key={c.label} className="flex flex-col"><dt className="text-muted-foreground">{c.label}</dt><dd className="text-sm tabular-nums">{c.cell(row)}</dd></div>)}</dl>
      </li>)}</ul>
    </>
  );
}

/** For other pages: the empty state when someone has no CRM access. */
export function NoSalesAccess() {
  return (
    <div className="mx-auto flex max-w-[1400px] flex-col items-center gap-3 px-6 py-16 text-center">
      <BarChart3 className="size-8 text-muted-foreground" />
      <p className="text-sm font-medium">Sales Analytics</p>
      <p className="max-w-md text-sm text-muted-foreground">Your role does not include CRM. Ask an admin to give you access to CRM &amp; Sales.</p>
      <Link href="/" className="text-sm text-accent hover:underline">Go home</Link>
    </div>
  );
}

