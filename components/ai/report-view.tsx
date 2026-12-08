"use client";

import * as React from "react";
import Link from "next/link";
import { ChartColumn, Check, Copy, Download, GitCompareArrows, SlidersHorizontal, Table2 } from "lucide-react";
import { toast } from "sonner";
import { formatDate, formatExactMoney, formatMoney, formatNumber } from "@/lib/format";
import { cellNumber, chartScale, reportCsv, reportFileName, reportTsv, shownTable, type Report, type ReportAction, type ReportColumn, type ReportRow } from "@/lib/ai/report";
import { BUILDABLE_CHAT_KINDS } from "@/lib/api/report-builder-types";
import { cn } from "@/lib/utils";

/** The chart palette Sales Analytics uses (validated for colour vision, light and dark). */
const PALETTE = ["var(--rv-1)", "var(--rv-2)", "var(--rv-3)", "var(--rv-4)", "var(--rv-5)", "var(--rv-6)"];
const STYLE = `.report-viz{--rv-1:#2a78d6;--rv-2:#eb6834;--rv-3:#1baf7a;--rv-4:#eda100;--rv-5:#8a63d2;--rv-6:#9a9890;--rv-grid:rgba(10,20,36,.08);--rv-before:#b9c7d8}
html.dark .report-viz{--rv-1:#3987e5;--rv-2:#d95926;--rv-3:#199e70;--rv-4:#c98500;--rv-5:#9c7ae0;--rv-6:#77756e;--rv-grid:rgba(255,255,255,.08);--rv-before:#3a4658}
@media (prefers-color-scheme: dark){html:not(.light) .report-viz{--rv-1:#3987e5;--rv-2:#d95926;--rv-3:#199e70;--rv-4:#c98500;--rv-5:#9c7ae0;--rv-6:#77756e;--rv-grid:rgba(255,255,255,.08);--rv-before:#3a4658}}`;

/** A report cell as people read it: money in the company's style (₹12,34,567), counts grouped,
 * shares with one decimal, days as the company writes them. */
export function formatCell(value: unknown, column: Pick<ReportColumn, "type">, compact = false): string {
  if (value === null || value === undefined || value === "") return "—";
  switch (column.type) {
    case "money": { const n = cellNumber(value); return n === null ? "—" : compact ? formatMoney(n, { compact: true }) : formatExactMoney(n); }
    case "number": return formatNumber(cellNumber(value), { maximumFractionDigits: 1 }, "—");
    case "percent": { const n = cellNumber(value); return n === null ? "—" : `${formatNumber(n, { maximumFractionDigits: 1 })}%`; }
    case "date": return formatDate(String(value), undefined, String(value));
    default: return String(value);
  }
}

export function downloadReportCsv(report: Report, compare = false) {
  // A byte-order mark, so Excel reads ₹ and Indian names in UTF-8.
  const blob = new Blob(["﻿", reportCsv(report, { compare })], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = reportFileName(report);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Where the report builder opens a CRM chat report, or null when it cannot repeat it. */
function builderHref(report: Report): string | null {
  if (!BUILDABLE_CHAT_KINDS.has(report.kind)) return null;
  const query = new URLSearchParams({ chat: report.kind });
  if (report.period) { query.set("start", report.period.start); query.set("end", report.period.end); query.set("label", report.period.label); }
  return `/reports?${query.toString()}`;
}

/**
 * A report under a Janus Intelligence answer: a compact table, a small chart, and buttons to
 * download it as CSV or copy it. `action` ("export this", "make a chart", "as Excel") is done once,
 * when the answer arrives; a kept answer redrawn after a reload never repeats it. `openInBuilder`
 * offers the same report in CRM & Sales → Reports, to change and save; `initialView` and
 * `tall` are for the report builder, which draws its own reports here too.
 */
/** `browserCsv={false}`: the page offers its own server-made downloads (the report builder). */
export function ReportView({ report, action, openInBuilder = false, initialView, tall = false, browserCsv = true }: { report: Report; action?: ReportAction | null; openInBuilder?: boolean; initialView?: "table" | "chart"; tall?: boolean; browserCsv?: boolean }) {
  const comparable = Boolean(report.compare);
  const [compare, setCompare] = React.useState(Boolean(report.compareOn && comparable));
  const [view, setView] = React.useState<"table" | "chart">(initialView ?? (action === "chart" && report.chart ? "chart" : "table"));
  const builder = openInBuilder ? builderHref(report) : null;
  const [copied, setCopied] = React.useState(false);
  const done = React.useRef(false);
  const box = React.useRef<HTMLDivElement>(null);
  const table = shownTable(report, compare);

  const copy = React.useCallback(async () => {
    try { await navigator.clipboard.writeText(reportTsv(report, { compare })); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }
    catch { toast.error("Could not copy. Download the CSV instead."); }
  }, [report, compare]);

  React.useEffect(() => {
    if (!action || done.current) return;
    done.current = true;
    if (action === "csv" || action === "excel") downloadReportCsv(report, compare);
    if (action === "copy") navigator.clipboard.writeText(reportTsv(report, { compare })).then(() => toast.success("Table copied."), () => toast.error("Could not copy. Use Copy table."));
    if (action === "chart") box.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  // Once, for the answer that asked.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const when = report.period ? `${formatDate(report.period.start)} to ${formatDate(report.period.end)}` : `As of ${formatDate(report.asOf, { day: "numeric", month: "short", year: "numeric" })}`;
  return <div ref={box} className="report-viz mt-3 border border-border bg-surface">
    <style>{STYLE}</style>
    <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border px-3 py-2">
      <div className="min-w-0">
        <p className="text-[13px] font-semibold">{report.title}</p>
        <p className="text-[11px] text-muted-foreground">{when}{compare && report.compare ? ` · against ${report.compare.period.label}` : ""}</p>
      </div>
      {report.chart && <div className="flex border border-border" role="group" aria-label="Show as">
        <ViewButton on={view === "table"} onClick={() => setView("table")} label="Table"><Table2 className="size-3.5" aria-hidden /></ViewButton>
        <ViewButton on={view === "chart"} onClick={() => setView("chart")} label="Chart"><ChartColumn className="size-3.5" aria-hidden /></ViewButton>
      </div>}
    </div>

    {report.rows.length === 0 ? <p className="px-3 py-3 text-[13px] text-muted-foreground">Nothing to show for this period.</p>
      : view === "chart" && report.chart ? <div className="overflow-x-auto px-3 py-3"><ReportChartView report={report} compare={compare} /></div>
        : <ReportTable columns={table.columns} rows={table.rows} totals={table.totals} tall={tall} />}

    {report.note && <p className="border-t border-border px-3 py-1.5 text-[11px] leading-snug text-muted-foreground">{report.note}</p>}
    <div className="flex flex-wrap items-center gap-1 border-t border-border px-2 py-1.5">
      {browserCsv && <ActionButton onClick={() => downloadReportCsv(report, compare)}><Download className="size-3" aria-hidden />Download CSV</ActionButton>}
      <ActionButton onClick={() => void copy()}>{copied ? <><Check className="size-3" aria-hidden />Copied</> : <><Copy className="size-3" aria-hidden />Copy table</>}</ActionButton>
      {builder && <Link href={builder} className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"><SlidersHorizontal className="size-3" aria-hidden />Open in Reports to change and save</Link>}
      {comparable && <label className="ml-1 inline-flex cursor-pointer items-center gap-1.5 px-1.5 py-0.5 text-[11px] text-muted-foreground hover:text-foreground">
        <input type="checkbox" className="size-3 accent-[var(--accent)]" checked={compare} onChange={(event) => setCompare(event.target.checked)} />
        <GitCompareArrows className="size-3" aria-hidden />Compare with last period
      </label>}
      <span className="ml-auto px-1.5 text-[10px] text-muted-foreground">CSV opens in Excel; Janus can&apos;t make .xlsx files yet{report.source === "ai" ? " · report chosen by the AI, figures by Janus" : ""}</span>
    </div>
  </div>;
}

function ViewButton({ on, onClick, label, children }: { on: boolean; onClick: () => void; label: string; children: React.ReactNode }) {
  return <button type="button" aria-pressed={on} onClick={onClick} className={cn("inline-flex items-center gap-1 px-2 py-1 text-[11px] transition-colors", on ? "bg-accent/10 font-medium text-accent" : "text-muted-foreground hover:bg-surface-2 hover:text-foreground")}>{children}{label}</button>;
}

function ActionButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return <button type="button" onClick={onClick} className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground">{children}</button>;
}

function ReportTable({ columns, rows, totals, tall = false }: { columns: ReportColumn[]; rows: ReportRow[]; totals: ReportRow | null; tall?: boolean }) {
  const numeric = (column: ReportColumn) => column.type !== "text" && column.type !== "date";
  const change = (column: ReportColumn, value: unknown) => {
    if (!column.key.startsWith("chg_")) return "";
    const n = cellNumber(value);
    return n === null || n === 0 ? "" : n > 0 ? "text-success" : "text-danger";
  };
  return <div className={cn("overflow-auto", tall ? "max-h-[640px] print:max-h-none print:overflow-visible" : "max-h-[360px]")}>
    <table className="w-full border-collapse text-left text-[12px]">
      <thead className="sticky top-0 bg-surface-2"><tr>{columns.map((column) => <th key={column.key} scope="col" className={cn("whitespace-nowrap border-b border-border px-3 py-1.5 font-medium", numeric(column) && "text-right")}>{column.label}</th>)}</tr></thead>
      <tbody>
        {rows.map((row, index) => <tr key={String(row._key ?? index)} className={index ? "border-t border-border" : ""}>
          {columns.map((column, ci) => {
            const text = formatCell(row[column.key], column);
            const href = ci === 0 && typeof row._href === "string" && row._href.startsWith("/") ? row._href : null;
            return <td key={column.key} className={cn("px-3 py-1.5 align-top", numeric(column) && "whitespace-nowrap text-right tabular-nums", change(column, row[column.key]))}>
              {href ? <Link href={href} className="font-medium text-foreground hover:text-accent hover:underline">{text}</Link> : ci === 0 ? <span className="font-medium">{text}</span> : text}
            </td>;
          })}
        </tr>)}
        {totals && <tr className="border-t-2 border-border bg-surface-2/60 font-semibold">{columns.map((column, ci) => <td key={column.key} className={cn("px-3 py-1.5", numeric(column) && "whitespace-nowrap text-right tabular-nums")}>{ci === 0 ? String(totals[column.key] ?? "Total") : totals[column.key] === undefined ? "" : formatCell(totals[column.key], column)}</td>)}</tr>}
      </tbody>
    </table>
  </div>;
}

/** The chart: bars (one per row, a bar per measure), a line over time, or a share pie. With the
 * comparison on, the period before is drawn beside each bar, or as a dashed line. */
function ReportChartView({ report, compare }: { report: Report; compare: boolean }) {
  const chart = report.chart!;
  const { rows } = shownTable(report, compare);
  const byKey = new Map(report.columns.map((column) => [column.key, column]));
  const measure = byKey.get(chart.y) ?? report.columns[1];
  const keys = (chart.series?.length ? chart.series : [chart.y]).filter((key) => byKey.has(key));
  const series = compare && report.compare?.columns.some((c) => c.key === `prev_${chart.y}`) && chart.type !== "pie"
    ? [...keys, `prev_${chart.y}`] : keys;
  const label = (key: string) => key.startsWith("prev_") ? `${byKey.get(key.slice(5))?.label ?? key}, ${report.compare?.period.label ?? "before"}` : byKey.get(key)?.label ?? key;
  const color = (key: string, index: number) => key.startsWith("prev_") ? "var(--rv-before)" : PALETTE[index % PALETTE.length];
  const shown = rows.slice(0, 24);
  const legend = series.length > 1 && <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground">{series.map((key, index) => <span key={key} className="inline-flex items-center gap-1"><span aria-hidden className="inline-block size-2.5" style={{ background: color(key, index) }} />{label(key)}</span>)}</div>;
  const name = (row: ReportRow) => String(row[chart.x] ?? "");

  if (chart.type === "funnel") {
    const values = shown.map((row) => Math.max(0, cellNumber(row[chart.y]) ?? 0));
    const top = Math.max(1, ...values);
    return <ol className="flex flex-col gap-1" aria-label={`${report.title}, as a funnel`}>
      {shown.map((row, index) => {
        const reached = cellNumber(row.reached);
        return <li key={String(row._key ?? index)} className="grid grid-cols-[minmax(84px,140px)_1fr] items-center gap-2 text-[12px]">
          <span className="truncate">{name(row)}</span>
          <span className="flex items-center justify-center">
            <span className="flex h-6 min-w-[2px] items-center justify-center text-[11px] font-medium text-white tabular-nums" style={{ width: `${Math.max(2, (values[index] / top) * 100)}%`, background: PALETTE[0] }} title={`${name(row)}: ${formatCell(values[index], measure)}`}>
              {values[index] / top > 0.18 ? formatCell(values[index], measure) : ""}
            </span>
            {values[index] / top <= 0.18 && <span className="ml-1.5 tabular-nums text-muted-foreground">{formatCell(values[index], measure)}</span>}
            {reached !== null && <span className="ml-2 hidden text-[11px] text-muted-foreground sm:inline">{formatNumber(reached)} at this stage or later</span>}
          </span>
        </li>;
      })}
    </ol>;
  }

  if (chart.type === "pie") {
    const values = shown.map((row) => Math.max(0, cellNumber(row[chart.y]) ?? 0));
    const total = values.reduce((a, b) => a + b, 0);
    if (!total) return <p className="text-[12px] text-muted-foreground">Nothing to draw: every figure is zero.</p>;
    const sweeps = values.map((value) => (value / total) * Math.PI * 2);
    const starts = sweeps.map((_, index) => -Math.PI / 2 + sweeps.slice(0, index).reduce((a, b) => a + b, 0));
    const arcs = values.map((value, index) => {
      const sweep = sweeps[index], start = starts[index], angle = start + sweep;
      const point = (a: number, r: number) => `${50 + r * Math.cos(a)},${50 + r * Math.sin(a)}`;
      const big = sweep > Math.PI ? 1 : 0;
      const d = sweep >= Math.PI * 2 - 1e-6
        ? "M50,8 A42,42 0 1 1 49.99,8 L49.99,26 A24,24 0 1 0 50,26 Z"
        : `M${point(start, 42)} A42,42 0 ${big} 1 ${point(angle, 42)} L${point(angle, 24)} A24,24 0 ${big} 0 ${point(start, 24)} Z`;
      return <path key={index} d={d} fill={PALETTE[index % PALETTE.length]} stroke="var(--surface)" strokeWidth={1}><title>{`${name(shown[index])}: ${formatCell(value, measure)}`}</title></path>;
    });
    return <div className="flex flex-wrap items-center gap-4">
      <svg viewBox="0 0 100 100" className="size-32 shrink-0" role="img" aria-label={`${report.title}, as a pie`}>{arcs}</svg>
      <ul className="flex min-w-0 flex-1 flex-col gap-1 text-[12px]">{shown.map((row, index) => <li key={index} className="flex items-center gap-2">
        <span aria-hidden className="inline-block size-2.5 shrink-0" style={{ background: PALETTE[index % PALETTE.length] }} />
        <span className="min-w-0 flex-1 truncate">{name(row)}</span>
        <span className="tabular-nums text-muted-foreground">{formatCell(values[index], measure)} · {formatNumber((values[index] * 100) / total, { maximumFractionDigits: 1 })}%</span>
      </li>)}</ul>
    </div>;
  }

  const all = shown.flatMap((row) => series.map((key) => cellNumber(row[key]) ?? 0));
  const width = 600, height = 160, left = 64, bottom = 22, plot = height - bottom - 6;
  const scale = chartScale(all, plot);
  const y = (value: number) => 6 + scale.y(value);
  const step = (width - left) / Math.max(shown.length, 1);
  const ticks = scale.ticks.map((tick) => <g key={tick}>
    <line x1={left} x2={width} y1={y(tick)} y2={y(tick)} stroke="var(--rv-grid)" />
    <text x={left - 6} y={y(tick) + 3} textAnchor="end" fontSize={10} fill="var(--muted-foreground)" className="tabular-nums">{formatCell(tick, measure, true)}</text>
  </g>);
  const every = Math.ceil(shown.length / 8);
  const xLabels = shown.map((row, index) => index % every === 0 && <text key={index} x={left + step * index + step / 2} y={height - 6} textAnchor="middle" fontSize={10} fill="var(--muted-foreground)">{name(row).length > 14 ? `${name(row).slice(0, 13)}…` : name(row)}</text>);

  if (chart.type === "line") {
    return <div>
      <svg viewBox={`0 0 ${width} ${height}`} className="h-auto w-full min-w-[440px]" role="img" aria-label={`${report.title}, as a line`}>
        {ticks}
        {series.map((key, si) => <polyline key={key} fill="none" stroke={color(key, si)} strokeWidth={2} strokeDasharray={key.startsWith("prev_") ? "4 3" : undefined} strokeLinejoin="round"
          points={shown.map((row, index) => `${left + step * index + step / 2},${y(cellNumber(row[key]) ?? 0)}`).join(" ")} />)}
        {series.map((key, si) => shown.map((row, index) => <circle key={`${key}-${index}`} cx={left + step * index + step / 2} cy={y(cellNumber(row[key]) ?? 0)} r={2.5} fill={color(key, si)}><title>{`${name(row)} · ${label(key)}: ${formatCell(row[key], measure)}`}</title></circle>))}
        {xLabels}
      </svg>
      {legend}
    </div>;
  }

  const gap = Math.min(8, step * 0.2);
  const barWidth = Math.max(2, (step - gap) / series.length);
  return <div>
    <svg viewBox={`0 0 ${width} ${height}`} className="h-auto w-full min-w-[440px]" role="img" aria-label={`${report.title}, as bars`}>
      {ticks}
      {shown.map((row, index) => series.map((key, si) => {
        const value = cellNumber(row[key]) ?? 0;
        const top = Math.min(y(value), y(0));
        return <rect key={`${index}-${key}`} x={left + step * index + gap / 2 + barWidth * si} y={top} width={barWidth - 1} height={Math.max(Math.abs(y(0) - y(value)), value ? 1 : 0)} fill={color(key, si)}>
          <title>{`${name(row)} · ${label(key)}: ${formatCell(row[key], byKey.get(key.replace(/^prev_/, "")) ?? measure)}`}</title>
        </rect>;
      }))}
      {xLabels}
    </svg>
    {legend}
    {rows.length > shown.length && <p className="mt-1 text-[11px] text-muted-foreground">The chart shows the first {shown.length} rows; the table and the CSV have all {rows.length}.</p>}
  </div>;
}
