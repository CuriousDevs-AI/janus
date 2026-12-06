/**
 * The report builder (CRM & Sales → Reports), as the API sends it (backend crm/report_builder.py).
 * A report is a definition (`ReportSpec`) naming whitelisted fields; the server works the figures
 * out for whoever is looking and answers with the same `Report` Janus Intelligence's chat reports
 * use, so it draws, downloads and copies with the same components.
 */
import type { Report } from "@/lib/ai/report";

export type ReportSource = "leads" | "deals" | "customers" | "activities" | "quotes" | "calls";
export type FieldType = "text" | "number" | "money" | "date" | "datetime" | "enum" | "person" | "bool";
export type FilterOp = "is" | "is_not" | "contains" | "not_contains" | "gt" | "gte" | "lt" | "lte" | "between" | "before" | "after" | "in_period" | "empty" | "not_empty";
export type SummaryFn = "count" | "sum" | "avg" | "min" | "max";
export type BuilderChart = "table" | "bar" | "line" | "pie" | "funnel";
export type Preset = "all" | "today" | "yesterday" | "this_week" | "last_week" | "this_month" | "last_month" | "this_quarter" | "last_quarter" | "this_fy" | "last_fy" | "last_30_days" | "last_90_days" | "custom";
export type Bucket = "day" | "week" | "month" | "quarter" | "fy";
export type Visibility = "private" | "team" | "company";
export type Frequency = "daily" | "weekly" | "monthly";
/** What each scheduled email carries as a file, made for each recipient's own role. */
export type Attach = "none" | "csv" | "pdf" | "both";

export interface Option { value: string; label: string }
export interface FieldInfo { key: string; label: string; type: FieldType; ops: FilterOp[]; groupable: boolean; summable: boolean; options?: Option[] | null }
export interface Catalog {
  sources: Record<ReportSource, string>;
  fields: Record<ReportSource, FieldInfo[]>;
  defaults: Record<ReportSource, string[]>;
  dateFields: Record<ReportSource, string>;
  presets: Record<Preset, string>;
  ops: Record<FilterOp, string>;
  buckets: Record<Bucket, string>;
  fiscalYearStart: string;
  /** People whose records this person may filter by. */
  people: Option[];
  /** Everyone in the company, to email a report to (each sees only their own slice). */
  members: Option[];
}

export interface ReportFilter { field: string; op: FilterOp; value?: unknown }
export interface ReportSummary { fn: SummaryFn; field?: string | null }
export interface ReportSpec {
  source: ReportSource;
  columns: string[];
  filters: ReportFilter[];
  dateRange: { field?: string | null; preset: Preset; start?: string | null; end?: string | null };
  groupBy: string[];
  summaries: ReportSummary[];
  sort?: { key: string; desc: boolean } | null;
  chart: BuilderChart;
  limit?: number;
}

export interface RunOut {
  report: Report;
  matched: number;
  truncated: boolean;
  /** The filters in words, and the columns left out because this person's role hides them. */
  filters?: string[];
  hidden?: string[];
}

export interface SavedReport {
  id: string;
  name: string;
  description: string;
  folder: string;
  visibility: Visibility;
  spec: ReportSpec;
  owner: { id: string; name: string };
  mine: boolean;
  canEdit: boolean;
  pinned: boolean;
  schedule: { frequency: Frequency; recipients: string[]; attach: Attach; nextDueAt: string | null; lastSentAt: string | null; lastProblem: string | null } | null;
  updatedAt: string;
}

export const VISIBILITY_LABELS: Record<Visibility, string> = {
  private: "Only me",
  team: "My team",
  company: "Everyone in the company",
};

export const FREQUENCY_LABELS: Record<Frequency, string> = {
  daily: "Every day, 9 am",
  weekly: "Every Monday, 9 am",
  monthly: "On the 1st of each month, 9 am",
};

export const ATTACH_LABELS: Record<Attach, string> = {
  none: "No file, just the summary and a link",
  csv: "CSV file, for a spreadsheet",
  pdf: "PDF file",
  both: "CSV and PDF",
};

export const SUMMARY_LABELS: Record<SummaryFn, string> = { count: "Count", sum: "Total", avg: "Average", min: "Lowest", max: "Highest" };

export const CHART_LABELS: Record<BuilderChart, string> = { table: "Table", bar: "Bars", line: "Line", pie: "Pie", funnel: "Funnel" };

/** A new report for a source: its usual columns, all time, as a table. */
export function blankSpec(source: ReportSource, catalog?: Catalog | null): ReportSpec {
  return { source, columns: catalog?.defaults[source] ?? [], filters: [], dateRange: { preset: "all", field: catalog?.dateFields[source] ?? null }, groupBy: [], summaries: [], sort: null, chart: "table" };
}

/** Why the chosen chart cannot be drawn, in words, or null when it can (mirrors the server). */
export function chartProblem(spec: ReportSpec): string | null {
  if (["bar", "line", "pie"].includes(spec.chart) && spec.groupBy.length === 0) return "Group the report by a field to draw a chart.";
  if (spec.chart === "pie" && spec.groupBy.length !== 1) return "A pie shows one grouping only.";
  if (spec.chart === "funnel" && !(spec.groupBy.length === 1 && spec.groupBy[0] === "stage" && (spec.source === "deals" || spec.source === "leads"))) return "A funnel shows deals or leads grouped by stage only.";
  return null;
}

/** Chat report kinds the builder can open (backend crm/report_builder.spec_from_chat). */
export const BUILDABLE_CHAT_KINDS = new Set(["pipeline_by_stage", "sales_by_rep", "leads_by_source", "losses_by_reason", "deals_list", "leads_list"]);
