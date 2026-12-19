"use client";

/**
 * Sales Analytics charts, on one validated palette (dataviz method; the four categorical slots
 * pass the colour-vision checks in light and dark, run with scripts/validate_palette.js). Bars are
 * HTML so each one is a button that lists its records; the trend is a Recharts line with a hover
 * tooltip. Boxy, as the design system is: no rounded data ends.
 */
import * as React from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { HeatCell, TrendPoint } from "@/lib/api/analytics-types";
import { cn } from "@/lib/utils";
import { dayLabel } from "./filters";
import { count, days, inr, minutes } from "./format";
import { useAnalytics, type DrillTarget } from "./kit";

/** Colour roles for every chart, light and dark (the dark steps are chosen for the dark surface). */
export function VizStyles() {
  return <style>{`
.viz-root{--viz-1:#2a78d6;--viz-2:#eb6834;--viz-3:#1baf7a;--viz-4:#eda100;--viz-muted:#9a9890;--viz-grid:rgba(10,20,36,.08);--viz-track:#f1efea;
--viz-seq-1:#cde2fb;--viz-seq-2:#9ec5f4;--viz-seq-3:#6da7ec;--viz-seq-4:#3987e5;--viz-seq-5:#256abf;--viz-seq-6:#184f95}
html.dark .viz-root{--viz-1:#3987e5;--viz-2:#d95926;--viz-3:#199e70;--viz-4:#c98500;--viz-muted:#77756e;--viz-grid:rgba(255,255,255,.08);--viz-track:#1f2330;
--viz-seq-1:#184f95;--viz-seq-2:#1c5cab;--viz-seq-3:#256abf;--viz-seq-4:#2a78d6;--viz-seq-5:#5598e7;--viz-seq-6:#86b6ef}
@media (prefers-color-scheme: dark){html:not(.light) .viz-root{--viz-1:#3987e5;--viz-2:#d95926;--viz-3:#199e70;--viz-4:#c98500;--viz-muted:#77756e;--viz-grid:rgba(255,255,255,.08);--viz-track:#1f2330;
--viz-seq-1:#184f95;--viz-seq-2:#1c5cab;--viz-seq-3:#256abf;--viz-seq-4:#2a78d6;--viz-seq-5:#5598e7;--viz-seq-6:#86b6ef}}
`}</style>;
}

export function Swatch({ color, dashed }: { color: string; dashed?: boolean }) {
  return dashed
    ? <span aria-hidden className="inline-block h-0 w-4 border-t-2 border-dashed" style={{ borderColor: color }} />
    : <span aria-hidden className="inline-block size-2.5" style={{ background: color }} />;
}

/** Horizontal bars, one per row, each a button to its records. Value at the bar's end. */
export function BarList({ rows, format = count, color = "var(--viz-1)" }: {
  rows: { key: string; label: string; value: number; note?: string; drill?: DrillTarget }[];
  format?: (n: number) => string;
  color?: string;
}) {
  const { openDrill } = useAnalytics();
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <ul className="flex flex-col gap-2.5">
      {rows.map((row) => {
        const width = `${Math.max(row.value > 0 ? 1.5 : 0, (row.value / max) * 100)}%`;
        const body = <>
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span className="min-w-0 truncate">{row.label}</span>
            <span className="shrink-0 font-semibold tabular-nums">{format(row.value)}</span>
          </div>
          <div className="mt-1 h-3 w-full" style={{ background: "var(--viz-track)" }}><div className="h-3" style={{ width, background: color }} /></div>
          {row.note && <p className="mt-0.5 text-xs text-muted-foreground">{row.note}</p>}
        </>;
        return <li key={row.key}>{row.drill
          ? <button type="button" onClick={() => openDrill(row.drill!)} className="block w-full text-left hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" aria-label={`${row.label}: ${format(row.value)}${row.note ? `, ${row.note}` : ""}. Show the records`}>{body}</button>
          : body}</li>;
      })}
    </ul>
  );
}

export interface Segment { key: string; label: string; color: string }

/** One stacked bar per row (parts of a whole), 2px surface gaps between parts, legend above. */
export function StackedBars({ segments, rows }: {
  segments: Segment[];
  rows: { key: string; label: string; total: number; parts: Record<string, number>; drill?: (segment: string) => DrillTarget }[];
}) {
  const { openDrill } = useAnalytics();
  const max = Math.max(1, ...rows.map((r) => r.total));
  return (
    <div>
      <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground" aria-label="Legend">
        {segments.map((s) => <li key={s.key} className="flex items-center gap-1.5"><Swatch color={s.color} />{s.label}</li>)}
      </ul>
      <ul className="flex flex-col gap-3">
        {rows.map((row) => (
          <li key={row.key}>
            <div className="flex items-baseline justify-between gap-3 text-sm"><span className="min-w-0 truncate">{row.label}</span><span className="shrink-0 font-semibold tabular-nums">{count(row.total)}</span></div>
            <div className="mt-1 flex h-3 gap-[2px]" style={{ width: `${(row.total / max) * 100}%`, minWidth: row.total ? "4px" : 0 }}>
              {segments.map((s) => {
                const n = row.parts[s.key] ?? 0;
                if (!n) return null;
                return <button key={s.key} type="button" title={`${s.label}: ${count(n)}`} aria-label={`${row.label}, ${s.label}: ${count(n)}. Show the records`}
                  onClick={() => row.drill && openDrill(row.drill(s.key))} className="h-3 hover:opacity-80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" style={{ flexGrow: n, flexBasis: 0, background: s.color }} />;
              })}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function bucketLabel(bucket: string, kind: "day" | "week" | "month"): string {
  if (kind === "month") { const [y, m] = bucket.split("-"); return `${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(m) - 1]} ${y.slice(2)}`; }
  return dayLabel(bucket, false);
}

export type TrendKind = "count" | "money" | "pct" | "days";

/** The metric over the period (solid) against the comparison period (dashed). Counts are
 * zero-filled; a share, average or median leaves a gap where there was nothing to measure. */
export function TrendChart({ points, bucket, kind, label }: { points: TrendPoint[]; bucket: "day" | "week" | "month"; kind: TrendKind; label: string }) {
  const data = points.map((p) => ({ name: bucketLabel(p.bucket, bucket), bucket: p.bucket, now: p.value === null ? null : Number(p.value), before: p.previous === null ? null : Number(p.previous), beforeBucket: p.previousBucket }));
  const hasBefore = data.some((d) => d.before !== null);
  const money = kind === "money";
  const fmt = (n: number | null) => n === null ? "nothing to measure" : kind === "money" ? inr(n, true) : kind === "pct" ? `${n.toFixed(n % 1 === 0 ? 0 : 1)}%` : kind === "days" ? days(n) : count(n);
  return (
    <div>
      <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground" aria-label="Legend">
        <li className="flex items-center gap-1.5"><Swatch color="var(--viz-1)" />{label}, this period</li>
        {hasBefore && <li className="flex items-center gap-1.5"><Swatch color="var(--viz-muted)" dashed />Comparison period</li>}
      </ul>
      <div className="h-56 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--viz-grid)" vertical={false} />
            <XAxis dataKey="name" tick={{ fill: "var(--muted-foreground)", fontSize: 11 }} axisLine={{ stroke: "var(--viz-grid)" }} tickLine={false} minTickGap={16} />
            <YAxis tick={{ fill: "var(--muted-foreground)", fontSize: 11 }} axisLine={false} tickLine={false} width={money || kind === "days" ? 64 : 40} allowDecimals={kind !== "count"} domain={kind === "pct" ? [0, 100] : [0, "auto"]} tickFormatter={(v: number) => kind === "days" ? `${v} d` : fmt(v)} />
            <Tooltip cursor={{ stroke: "var(--viz-grid)", strokeWidth: 1 }}
              content={({ active, payload }) => {
                if (!active || !payload?.length) return null;
                const row = payload[0].payload as (typeof data)[number];
                return <div className="border border-border-strong bg-popover px-2.5 py-1.5 text-[12px] text-popover-foreground shadow-lg">
                  <p className="flex items-center gap-1.5"><Swatch color="var(--viz-1)" />{bucketLabel(row.bucket, bucket)}: <span className="font-semibold tabular-nums">{fmt(row.now)}</span></p>
                  {row.before !== null && row.beforeBucket && <p className="flex items-center gap-1.5 text-muted-foreground"><Swatch color="var(--viz-muted)" dashed />{bucketLabel(row.beforeBucket, bucket)}: <span className="tabular-nums">{fmt(row.before)}</span></p>}
                </div>;
              }} />
            {hasBefore && <Line type="monotone" dataKey="before" stroke="var(--viz-muted)" strokeWidth={2} strokeDasharray="4 4" dot={false} isAnimationActive={false} />}
            <Line type="monotone" dataKey="now" connectNulls={false} stroke="var(--viz-1)" strokeWidth={2} dot={data.length <= 31 || kind !== "count" ? { r: 3, strokeWidth: 2, stroke: "var(--surface)", fill: "var(--viz-1)" } : false} activeDot={{ r: 5, strokeWidth: 2, stroke: "var(--surface)" }} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** Median reply time by when the customer wrote (IST), weekday × hour. Darker is slower. */
export function Heatmap({ cells }: { cells: HeatCell[] }) {
  const by = new Map(cells.map((c) => [`${c.weekday}-${c.hour}`, c]));
  const values = cells.map((c) => c.medianMinutes ?? 0).filter((v) => v > 0).sort((a, b) => a - b);
  const step = (v: number) => {
    if (!values.length) return 1;
    const rank = values.findIndex((x) => x >= v);
    return Math.min(6, 1 + Math.floor(((rank < 0 ? values.length - 1 : rank) / Math.max(1, values.length - 1)) * 5));
  };
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[560px] border-separate border-spacing-[2px] text-[10px]">
        <caption className="sr-only">Median reply time by weekday and hour, India time</caption>
        <thead><tr><th className="w-8" />{Array.from({ length: 24 }, (_, h) => <th key={h} scope="col" className="font-normal text-muted-foreground">{h % 3 === 0 ? h : ""}</th>)}</tr></thead>
        <tbody>{WEEKDAYS.map((day, d) => <tr key={day}><th scope="row" className="pr-1 text-left font-normal text-muted-foreground">{day}</th>{Array.from({ length: 24 }, (_, h) => {
          const cell = by.get(`${d}-${h}`);
          const tip = cell ? `${day} ${h}:00–${h + 1}:00: ${cell.waits} answered, median ${minutes(cell.medianMinutes)}` : `${day} ${h}:00: no answered waits`;
          return <td key={h} title={tip} aria-label={tip} className={cn("h-5")} style={{ background: cell ? `var(--viz-seq-${step(cell.medianMinutes ?? 0)})` : "var(--viz-track)" }} />;
        })}</tr>)}</tbody>
      </table>
      <p className="mt-2 flex items-center gap-2 text-[11px] text-muted-foreground">Faster<span className="flex gap-[2px]">{[1, 2, 3, 4, 5, 6].map((i) => <span key={i} className="inline-block h-2.5 w-4" style={{ background: `var(--viz-seq-${i})` }} />)}</span>Slower · empty: no answered waits</p>
    </div>
  );
}
