"use client";

/**
 * The pieces every Sales Analytics figure is made of: the shared context (filters, definitions,
 * drill-down), a KPI tile with its definition on hover and its change against the comparison
 * period, a card with its own loading, error and retry, the drill-down sheet listing the records
 * behind any number, and CSV export of any table.
 */
import * as React from "react";
import Link from "next/link";
import { ArrowDownRight, ArrowUpRight, Download, Info, Loader2, Minus, RotateCw } from "lucide-react";
import { api, message } from "@/lib/api/client";
import type { AnalyticsDrill, AnalyticsMeta, DrillRow } from "@/lib/api/analytics-types";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { DASH, change, count, inr, minutes } from "./format";
import { rangeLabel, type AnalyticsFilters } from "./filters";
import { formatDateTime, formatSettings } from "@/lib/format";

export interface DrillTarget {
  metric: string;
  bucket?: string;
  title: string;
  /** The period to list, when not the page's own (the comparison period). */
  range?: { from: string; to: string };
}

interface Ctx {
  meta: AnalyticsMeta | undefined;
  filters: AnalyticsFilters;
  /** The API query for the current filters. */
  query: string;
  crmId: string | null;
  openDrill: (target: DrillTarget) => void;
}

const AnalyticsContext = React.createContext<Ctx | null>(null);

export function useAnalytics(): Ctx {
  const ctx = React.useContext(AnalyticsContext);
  if (!ctx) throw new Error("useAnalytics outside AnalyticsProvider");
  return ctx;
}

export function AnalyticsProvider({ meta, filters, query, crmId, initialDrill = null, children }: Omit<Ctx, "openDrill"> & { initialDrill?: DrillTarget | null; children: React.ReactNode }) {
  const [drill, setDrill] = React.useState<DrillTarget | null>(initialDrill);
  const value = React.useMemo(() => ({ meta, filters, query, crmId, openDrill: setDrill }), [meta, filters, query, crmId]);
  return (
    <AnalyticsContext.Provider value={value}>
      <TooltipProvider delayDuration={150}>
        {children}
        <DrillSheet target={drill} onClose={() => setDrill(null)} />
      </TooltipProvider>
    </AnalyticsContext.Provider>
  );
}

/** The exact definition of a figure, on hover or focus. */
export function Definition({ id, className }: { id: string; className?: string }) {
  const { meta } = useAnalytics();
  const found = meta?.definitions[id];
  if (!found) return null;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button type="button" aria-label={`How ${found.label} is counted`} className={cn("inline-flex shrink-0 text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent", className)}>
          <Info className="size-3.5" aria-hidden />
        </button>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs text-[12px] leading-relaxed">{found.definition}</TooltipContent>
    </Tooltip>
  );
}

export type Good = "up" | "down" | "none";

/**
 * A headline figure. Clicking the value lists the records behind it; the comparison line shows
 * the previous value and the change, green when it moved the good way.
 */
export function Kpi({ label, definition, value, numeric, previous, previousText, previousRange, good = "up", drill, detail, loading, spark }: {
  label: string;
  definition: string;
  value: string;
  numeric?: number | null;
  previous?: number | null;
  previousText?: string;
  /** The comparison period, so the previous value lists its own records. */
  previousRange?: { from: string; to: string };
  good?: Good;
  drill?: DrillTarget;
  detail?: string;
  loading?: boolean;
  /** A small line of the figure over the period; clicking it opens the full chart. */
  spark?: { values: (number | null)[]; onOpen: () => void };
}) {
  const { openDrill } = useAnalytics();
  const delta = previous === undefined ? null : change(numeric ?? null, previous);
  // From nothing to something has no percentage: say "up from 0" instead.
  const fromZero = delta === null && previous === 0 && (numeric ?? 0) > 0;
  const direction = delta !== null ? delta : fromZero ? 1 : 0;
  const better = direction === 0 || good === "none" ? null : (direction > 0) === (good === "up");
  const Arrow = direction === 0 ? Minus : direction > 0 ? ArrowUpRight : ArrowDownRight;
  const changeText = delta !== null ? `${delta > 0 ? "+" : ""}${delta}%` : fromZero ? "Up from" : previous === null ? "Nothing to compare" : "No change";
  return (
    <div className="flex min-w-0 flex-col gap-1 border border-border bg-surface p-4">
      <p className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        <span className="truncate">{label}</span>
        <Definition id={definition} />
      </p>
      {loading ? <span className="mt-1 inline-block h-6 w-24 animate-pulse bg-surface-2" />
        : drill ? <button type="button" onClick={() => openDrill(drill)} className="w-fit text-left text-xl font-semibold tabular-nums underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" aria-label={`${label}: ${value}. Show the records`}>{value}</button>
        : <p className="text-xl font-semibold tabular-nums">{value}</p>}
      {detail && !loading && <p className="text-xs text-muted-foreground">{detail}</p>}
      {previous !== undefined && !loading && (
        <p className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
          <span className={cn("inline-flex items-center gap-0.5 font-medium", better === true && "text-success", better === false && "text-danger")}>
            <Arrow className="size-3" aria-hidden />
            {changeText}
            <span className="sr-only">{better === true ? " (better)" : better === false ? " (worse)" : ""}</span>
          </span>
          {previous !== null && <span>{fromZero ? "" : "vs "}{drill && previousRange ? <button type="button" onClick={() => openDrill({ ...drill, title: `${drill.title} (comparison period)`, range: previousRange })} className="underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" aria-label={`${label} in the comparison period: ${previousText ?? DASH}. Show the records`}>{previousText ?? DASH}</button> : previousText ?? DASH}</span>}
        </p>
      )}
      {spark && !loading && <Sparkline values={spark.values} label={label} onOpen={spark.onOpen} />}
    </div>
  );
}

/** The figure over the period as a thin line; gaps where there was nothing to measure. */
export function Sparkline({ values, label, onOpen }: { values: (number | null)[]; label: string; onOpen: () => void }) {
  const known = values.filter((v): v is number => v !== null);
  if (values.length < 2 || known.length === 0) return null;
  const max = Math.max(...known), min = Math.min(0, ...known);
  const span = max - min || 1;
  const x = (i: number) => (i / (values.length - 1)) * 100;
  const y = (v: number) => 26 - ((v - min) / span) * 24;
  const runs: string[] = [];
  let run: string[] = [];
  values.forEach((v, i) => {
    if (v === null) { if (run.length) runs.push(run.join(" ")); run = []; return; }
    run.push(`${x(i).toFixed(2)},${y(v).toFixed(2)}`);
  });
  if (run.length) runs.push(run.join(" "));
  const last = values.length - 1 - [...values].reverse().findIndex((v) => v !== null);
  return (
    <button type="button" onClick={onOpen} aria-label={`${label} over the period: open the chart`} title="Open the chart"
      className="mt-1 block w-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
      <svg viewBox="0 0 100 28" preserveAspectRatio="none" className="h-7 w-full" aria-hidden>
        {/* The line stretches with the card, so a lone point is drawn as a short dash, not a dot. */}
        {runs.map((points, i) => {
          const [px, py] = points.split(" ")[0].split(",").map(Number);
          const shown = points.includes(" ") ? points : `${Math.max(0, px - 1.5)},${py} ${Math.min(100, px + 1.5)},${py}`;
          return <polyline key={i} points={shown} fill="none" stroke="var(--viz-1)" strokeWidth={i === runs.length - 1 && last === values.length - 1 ? 2 : 1.5} vectorEffect="non-scaling-stroke" />;
        })}
      </svg>
    </button>
  );
}

/** A card with its own states: skeleton, a readable error with Retry, and faded while refreshing. */
export function Card({ title, definition, description, action, loading, error, onRetry, empty, children, className }: {
  title: string;
  definition?: string;
  description?: string;
  action?: React.ReactNode;
  loading?: boolean;
  error?: string;
  onRetry?: () => void;
  empty?: string | false;
  children?: React.ReactNode;
  className?: string;
}) {
  const { filters } = useAnalytics();
  return (
    <section className={cn("min-w-0 border border-border bg-surface p-4 sm:p-5", className)}>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="flex items-center gap-1.5 text-[13px] font-semibold">{title}{definition && <Definition id={definition} />}</h2>
          {description && <p className="mt-0.5 text-[12px] text-muted-foreground">{description}</p>}
        </div>
        {action}
      </div>
      {error ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">
          <span>These figures could not be read: {error}</span>
          {onRetry && <Button size="sm" variant="secondary" onClick={onRetry}><RotateCw className="size-3.5" />Retry</Button>}
        </div>
      ) : loading ? (
        <div className="space-y-2" aria-busy="true" aria-label="Loading">{Array.from({ length: 4 }).map((_, i) => <div key={i} className="h-5 animate-pulse bg-surface-2" />)}</div>
      ) : empty ? (
        <p className="py-6 text-center text-sm text-muted-foreground">{empty} <span className="block text-xs">{rangeLabel(filters.from, filters.to)}</span></p>
      ) : children}
    </section>
  );
}

/** A number that opens the records behind it. */
export function DrillLink({ children, target, className, label }: { children: React.ReactNode; target: DrillTarget; className?: string; label?: string }) {
  const { openDrill } = useAnalytics();
  return <button type="button" aria-label={label} onClick={() => openDrill(target)} className={cn("tabular-nums underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent", className)}>{children}</button>;
}

// ── CSV ──
function cell(value: unknown): string {
  const text = value === null || value === undefined ? "" : String(value);
  // A leading = + - @ would run as a formula in a spreadsheet.
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

export function downloadCsv(name: string, header: string[], rows: unknown[][]) {
  const body = [header, ...rows].map((r) => r.map(cell).join(",")).join("\r\n");
  const blob = new Blob(["﻿" + body], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${name.replace(/[^a-z0-9-]+/gi, "-").toLowerCase()}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function CsvButton({ name, header, rows, disabled }: { name: string; header: string[]; rows: () => unknown[][]; disabled?: boolean }) {
  const { filters } = useAnalytics();
  return (
    <Button size="sm" variant="ghost" disabled={disabled} onClick={() => downloadCsv(`${name}-${filters.from}-to-${filters.to}`, header, rows())}>
      <Download className="size-3.5" />CSV
    </Button>
  );
}

/** A time on the company's clock a reader can check ("29 Nov 2026, 4:05 pm"). */
export function istTime(at: string | null): string {
  return formatDateTime(at, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
}

/** The company's timezone as a CSV column says it: "IST" for India time. */
const zoneWord = () => (formatSettings().timeZone === "Asia/Kolkata" ? "IST" : formatSettings().timeZone);

// ── Drill-down ──
const KIND_WORDS: Record<DrillRow["kind"], [string, string]> = { lead: ["lead", "leads"], deal: ["deal", "deals"], activity: ["activity", "activities"], chat: ["wait", "waits"] };

function DrillSheet({ target, onClose }: { target: DrillTarget | null; onClose: () => void }) {
  const { query, filters } = useAnalytics();
  const [state, setState] = React.useState<{ key: string; data?: AnalyticsDrill; rows: DrillRow[]; error?: string; loading: boolean }>({ key: "", rows: [], loading: false });
  const [exporting, setExporting] = React.useState(false);

  const base = React.useMemo(() => {
    if (!target) return null;
    const q = new URLSearchParams(query);
    if (target.range) { q.set("from", target.range.from); q.set("to", target.range.to); }
    q.set("metric", target.metric);
    if (target.bucket) q.set("bucket", target.bucket);
    return q;
  }, [target, query]);
  const key = base?.toString() ?? "";

  const load = React.useCallback(async (after: string | null, limit = 100) => {
    if (!base) return;
    const q = new URLSearchParams(base);
    q.set("limit", String(limit));
    if (after) q.set("after_id", after);
    return api<AnalyticsDrill>(`/crm/analytics/drill?${q.toString()}`);
  }, [base]);

  React.useEffect(() => {
    if (!base) return;
    let live = true;
    setState({ key, rows: [], loading: true });
    load(null).then((data) => { if (live && data) setState({ key, data, rows: data.rows, loading: false }); })
      .catch((error) => { if (live) setState({ key, rows: [], loading: false, error: message(error) }); });
    return () => { live = false; };
  }, [base, key, load]);

  async function more() {
    const after = state.data?.nextAfterId;
    if (!after) return;
    setState((s) => ({ ...s, loading: true }));
    try {
      const data = await load(after);
      if (data) setState((s) => ({ ...s, data, rows: [...s.rows, ...data.rows], loading: false }));
    } catch (error) { setState((s) => ({ ...s, loading: false, error: message(error) })); }
  }

  async function exportAll() {
    if (!target) return;
    setExporting(true);
    try {
      const all: DrillRow[] = [];
      let after: string | null = null;
      for (let page = 0; page < 20; page++) {
        const data: AnalyticsDrill | undefined = await load(after, 500);
        if (!data) break;
        all.push(...data.rows);
        after = data.nextAfterId;
        if (!after) break;
      }
      const range = target.range ?? filters;
      downloadCsv(`${target.title}-${range.from}-to-${range.to}`, ["Kind", "Id", "Name", "Details", "Person", "Stage", "Amount (₹, before GST)", "Minutes", `When (${zoneWord()})`],
        all.map((r) => [r.kind, r.id, r.title, r.detail, r.owner ?? "", r.stage ?? "", r.amount ?? "", r.minutes ?? "", istTime(r.at)]));
    } catch (error) { setState((s) => ({ ...s, error: message(error) })); }
    setExporting(false);
  }

  const data = state.key === key ? state.data : undefined;
  const words = data ? KIND_WORDS[data.kind] : ["record", "records"];
  const range = target?.range ?? filters;
  const sum = state.rows.reduce((acc, r) => acc + (r.amount ? Number(r.amount) : 0), 0);
  // A role that hides deal value gets no amount at all (the server leaves it out).
  const showsMoney = state.rows.some((r) => r.amount != null);
  return (
    <Sheet open={target !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
      <SheetContent className="sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>{target?.title}</SheetTitle>
          <SheetDescription>
            {data ? `${count(data.total)} ${data.total === 1 ? words[0] : words[1]}` : "Reading the records…"} · {rangeLabel(range.from, range.to)}
            {showsMoney && data && state.rows.length === data.total && <> · total {inr(sum)}</>}
          </SheetDescription>
        </SheetHeader>
        <SheetBody className="px-0 py-0">
          {state.error && <p role="alert" className="m-4 border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">The records could not be read: {state.error}</p>}
          {!state.error && data && data.total === 0 && <p className="px-5 py-10 text-center text-sm text-muted-foreground">No records in this period.</p>}
          <ul className="divide-y divide-border">
            {state.rows.map((row) => (
              <li key={`${row.kind}-${row.id}`}>
                <Link href={row.href} className="flex items-start justify-between gap-3 px-5 py-3 hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">{row.title}</p>
                    <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{[row.detail, row.stage, row.owner].filter(Boolean).join(" · ")}</p>
                    <p className="mt-0.5 text-[11px] text-muted-foreground">{istTime(row.at)}{row.minutes !== null && row.kind === "lead" ? ` · first contact after ${minutes(row.minutes)}` : row.minutes !== null && row.kind === "chat" ? ` · waited ${minutes(row.minutes)}` : ""}</p>
                  </div>
                  {row.amount != null && <span className="shrink-0 text-sm font-semibold tabular-nums">{inr(row.amount)}</span>}
                </Link>
              </li>
            ))}
          </ul>
          {state.loading && <p className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Reading the records…</p>}
          {data?.nextAfterId && !state.loading && <div className="flex justify-center py-4"><Button size="sm" variant="secondary" onClick={more}>Show more</Button></div>}
        </SheetBody>
        <SheetFooter>
          <Button size="sm" variant="secondary" onClick={exportAll} disabled={!data || data.total === 0 || exporting}>
            {exporting ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}Export CSV
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
