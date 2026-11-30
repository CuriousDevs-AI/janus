/**
 * Reports in Janus Intelligence: the table (and chart) under an answer, as the API sends it
 * (backend core/reports.py), and the plain helpers that turn it into a CSV file, a copied table
 * and a chart's scale. No React and no imports, so `node --test lib/ai/report.test.mjs` runs it.
 *
 * Every figure in a report was worked out by Janus from the records; these helpers only lay the
 * figures out, never change them.
 */

export type ReportColumnType = "text" | "number" | "money" | "percent" | "date";
export interface ReportColumn { key: string; label: string; type: ReportColumnType }
/** "funnel": deal or lead stages in pipeline order (the report builder). */
export interface ReportChart { type: "bar" | "line" | "pie" | "funnel"; x: string; y: string; series?: string[] | null }
export interface ReportPeriod { label: string; start: string; end: string }
export type ReportRow = Record<string, unknown>;
/** The same report for the period before, matched to this one's rows by `_key`. */
export interface ReportCompare { period: ReportPeriod; columns: ReportColumn[]; rows: ReportRow[]; totals?: ReportRow | null }
export interface Report {
  kind: string;
  title: string;
  /** null: a snapshot of now (open deals, tasks due). */
  period: ReportPeriod | null;
  columns: ReportColumn[];
  rows: ReportRow[];
  totals?: ReportRow | null;
  chart?: ReportChart | null;
  /** "ai": the model chose this report; its figures are still Janus's own. */
  source: "rules" | "ai";
  asOf: string;
  note?: string | null;
  compare?: ReportCompare | null;
  /** The question asked for the comparison: the page opens with it on. */
  compareOn?: boolean;
}
/** Asked to do something with the report: download it, draw it or copy it. */
export type ReportAction = "csv" | "excel" | "chart" | "copy";

/** Whether a kept chat turn's `meta.report` is a report this page can draw. */
export function isReport(value: unknown): value is Report {
  if (!value || typeof value !== "object") return false;
  const r = value as Partial<Report>;
  return typeof r.title === "string" && Array.isArray(r.columns) && Array.isArray(r.rows);
}

/** The table as shown: with "Compare with last period" on, each compared measure gains its figure
 * before and the change, matched row by row. */
export function shownTable(report: Report, compare: boolean): { columns: ReportColumn[]; rows: ReportRow[]; totals: ReportRow | null } {
  const cmp = compare ? report.compare : null;
  if (!cmp) return { columns: report.columns, rows: report.rows, totals: report.totals ?? null };
  const before = new Map(cmp.rows.map((row) => [String(row._key), row]));
  // Each compared measure's two extra columns go right after it.
  const columns: ReportColumn[] = [];
  for (const column of report.columns) {
    columns.push(column);
    columns.push(...cmp.columns.filter((extra) => extra.key === `prev_${column.key}` || extra.key === `chg_${column.key}`));
  }
  const rows = report.rows.map((row) => ({ ...row, ...(before.get(String(row._key)) ?? {}) }));
  const totals = report.totals ? { ...report.totals, ...(cmp.totals ?? {}) } : null;
  return { columns, rows, totals };
}

/** One CSV cell (RFC 4180). Text that a spreadsheet would run as a formula (=, +, -, @) is kept as
 * text with a leading apostrophe; numbers stay numbers. */
export function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  let text = String(value);
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function lines(report: Report, compare: boolean): unknown[][] {
  const { columns, rows, totals } = shownTable(report, compare);
  const out: unknown[][] = [columns.map((column) => column.type === "money" ? `${column.label} (₹)` : column.type === "percent" ? `${column.label} (%)` : column.label)];
  for (const row of rows) out.push(columns.map((column) => row[column.key]));
  if (totals) out.push(columns.map((column, index) => totals[column.key] ?? (index === 0 ? "Total" : null)));
  return out;
}

/** The report as a CSV file's text: a header of column names, then the rows, then the totals.
 * Money is plain rupees (12345.5), so a spreadsheet can add it up. */
export function reportCsv(report: Report, { compare = false }: { compare?: boolean } = {}): string {
  return lines(report, compare).map((line) => line.map(csvCell).join(",")).join("\r\n") + "\r\n";
}

/** The report as tab-separated text, which pastes into Excel or Google Sheets as a table. */
export function reportTsv(report: Report, { compare = false }: { compare?: boolean } = {}): string {
  const cell = (value: unknown) => value === null || value === undefined ? "" : String(value).replace(/[\t\r\n]+/g, " ");
  return [report.title + (report.period ? ` (${report.period.start} to ${report.period.end})` : ""), ...lines(report, compare).map((line) => line.map(cell).join("\t"))].join("\n");
}

/** A file name for the report: its title in plain words and the day it was made. */
export function reportFileName(report: Report, extension = "csv"): string {
  const slug = report.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "report";
  return `janus-${slug}-${(report.asOf || "").slice(0, 10) || "today"}.${extension}`;
}

/** A round top for a chart's axis: 1, 2, 2.5 or 5 times a power of ten, at least `max`. */
export function niceMax(max: number): number {
  if (!Number.isFinite(max) || max <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(max));
  for (const step of [1, 2, 2.5, 5, 10]) if (step * power >= max) return step * power;
  return 10 * power;
}

/** A chart's scale: the axis from 0 (or below, for a fall) to a round top, `count` evenly spaced
 * ticks, and `y` placing a value on a chart `height` tall (0 at the top, as SVG draws). */
export function chartScale(values: number[], height: number, count = 4): { min: number; max: number; ticks: number[]; y: (value: number) => number } {
  const finite = values.filter((value) => Number.isFinite(value));
  const top = niceMax(Math.max(0, ...finite));
  const low = Math.min(0, ...finite);
  const min = low < 0 ? -niceMax(-low) : 0;
  const ticks = Array.from({ length: count + 1 }, (_, index) => min + ((top - min) * index) / count);
  const y = (value: number) => height - ((value - min) / (top - min)) * height;
  return { min, max: top, ticks, y };
}

/** A number from a report cell; null when there is none. */
export function cellNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

// ── Acting on the last report ("export this", "make a chart", "as Excel") ──
const EXCEL = /\b(excel|xlsx|xls|spreadsheet)\b/;
const EXPORT = /\b(export|download|csv)\b|\bas (a )?(csv|file)\b/;
const CHART = /\b(chart|graph|plot|visuali[sz]e)\b/;

/** What a person asked to do with a report, or null. Mirrors the server (core/reports.action_in). */
export function reportActionIn(question: string): ReportAction | null {
  const q = question.toLowerCase().replace(/\s+/g, " ").trim();
  if (EXCEL.test(q)) return "excel";
  if (EXPORT.test(q)) return "csv";
  if (CHART.test(q)) return "chart";
  if (/\bcopy\b/.test(q) && /\b(table|report|this|it)\b/.test(q)) return "copy";
  return null;
}

/** What Janus says when it acts on a report shown before. */
export function actedText(report: Report, action: ReportAction): string {
  if (action === "chart" && !report.chart) return `“${report.title}” has no chart: it is a list, not figures to draw. Here is the table.`;
  return {
    csv: `Here is “${report.title}” again. It is downloading as a CSV file; the buttons under it download or copy it again.`,
    excel: `Janus can't make .xlsx files yet, so “${report.title}” is downloading as a CSV file, which opens in Excel.`,
    chart: `Here is “${report.title}” as a chart.`,
    copy: `Here is “${report.title}” again. Use Copy table under it to copy it.`,
  }[action];
}

export const NO_REPORT_TEXT = "There is no report in this chat yet to export or draw. Ask for one first, such as “top 5 customers this month” or “collected vs owed by month”, then say “export this” or “make a chart”.";

/** The report trimmed to fit a kept chat turn (the server keeps at most 20,000 characters of
 * details): the comparison goes first, then rows from the end. */
export function keepable(report: Report, limit = 18_000): Report {
  let kept: Report = report;
  if (JSON.stringify(kept).length > limit) kept = { ...kept, compare: null };
  while (JSON.stringify(kept).length > limit && kept.rows.length > 1) kept = { ...kept, rows: kept.rows.slice(0, Math.ceil(kept.rows.length * 0.7)), note: `${kept.note ?? ""} Kept with the first rows only.`.trim() };
  return kept;
}
