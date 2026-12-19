/**
 * The Sales Analytics filter bar, kept in the URL so links, bookmarks and emails reproduce it
 * exactly. Presets are turned into dates from the company's own "today" (the API's clock), so a
 * link always means the same days.
 */
import type { Compare } from "@/lib/api/analytics-types";

export type Preset = "today" | "yesterday" | "this_week" | "last_7" | "last_30" | "this_month" | "last_month" | "this_quarter" | "this_fy" | "last_fy" | "custom";

export const PRESETS: { value: Preset; label: string }[] = [
  { value: "today", label: "Today" },
  { value: "yesterday", label: "Yesterday" },
  { value: "this_week", label: "This week" },
  { value: "last_7", label: "Last 7 days" },
  { value: "last_30", label: "Last 30 days" },
  { value: "this_month", label: "This month" },
  { value: "last_month", label: "Last month" },
  { value: "this_quarter", label: "This quarter" },
  { value: "this_fy", label: "This financial year" },
  { value: "last_fy", label: "Last financial year" },
];

export interface AnalyticsFilters {
  from: string;
  to: string;
  cmp: Compare;
  owner: string[];
  source: string[];
  channel: string[];
}

const ISO = /^\d{4}-\d{2}-\d{2}$/;

function parts(iso: string): [number, number, number] {
  const [y, m, d] = iso.split("-").map(Number);
  return [y, m, d];
}
function iso(y: number, m: number, d: number): string {
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.toISOString().slice(0, 10);
}
export function addDays(day: string, n: number): string {
  const [y, m, d] = parts(day);
  return iso(y, m, d + n);
}
function monthEnd(y: number, m: number): string {
  return iso(y, m + 1, 0);
}

/** A preset's first and last day, both included, from the company's today and FY start ("04-01"). */
export function presetRange(preset: Exclude<Preset, "custom">, today: string, fyStart = "04-01"): [string, string] {
  const [y, m, d] = parts(today);
  const fm = Number(fyStart.split("-")[0]) || 4;
  const fyYear = m >= fm ? y : y - 1;
  switch (preset) {
    case "today": return [today, today];
    case "yesterday": { const day = addDays(today, -1); return [day, day]; }
    case "this_week": {
      const weekday = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
      return [addDays(today, -weekday), today];
    }
    case "last_7": return [addDays(today, -6), today];
    case "last_30": return [addDays(today, -29), today];
    case "this_month": return [iso(y, m, 1), today];
    case "last_month": return [iso(y, m - 1, 1), monthEnd(y, m - 1)];
    case "this_quarter": {
      const offset = (m - fm + 12) % 12;
      const startMonth = m - (offset % 3);
      return [iso(y, startMonth, 1), today];
    }
    case "this_fy": return [iso(fyYear, fm, 1), today];
    case "last_fy": return [iso(fyYear - 1, fm, 1), iso(fyYear, fm, 0)];
  }
}

export function presetOf(f: Pick<AnalyticsFilters, "from" | "to">, today: string, fyStart?: string): Preset {
  for (const p of PRESETS) {
    const [a, b] = presetRange(p.value as Exclude<Preset, "custom">, today, fyStart);
    if (a === f.from && b === f.to) return p.value;
  }
  return "custom";
}

function list(value: string | null, pattern: RegExp): string[] {
  return (value ?? "").split(",").map((v) => v.trim()).filter((v) => pattern.test(v)).slice(0, 50);
}

export function readFilters(params: URLSearchParams, today: string): AnalyticsFilters {
  const from = params.get("from");
  const to = params.get("to");
  const [defFrom, defTo] = presetRange("this_month", today);
  const valid = from && to && ISO.test(from) && ISO.test(to) && from <= to;
  const cmp = params.get("cmp");
  return {
    from: valid ? from : defFrom,
    to: valid ? to : defTo,
    cmp: cmp === "last_year" || cmp === "none" ? cmp : "previous",
    owner: list(params.get("owner"), /^(\d+|unassigned)$/),
    source: list(params.get("source"), /^[a-z0-9_-]{1,30}$/),
    channel: list(params.get("channel"), /^(whatsapp|email)$/),
  };
}

/** The query string the API takes for these filters (and the page's own URL). */
export function filterQuery(f: AnalyticsFilters, crmId?: string | null): string {
  const q = new URLSearchParams({ from: f.from, to: f.to, cmp: f.cmp });
  if (f.owner.length) q.set("owner", f.owner.join(","));
  if (f.source.length) q.set("source", f.source.join(","));
  if (f.channel.length) q.set("channel", f.channel.join(","));
  if (crmId) q.set("crm_id", crmId);
  return q.toString();
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function dayLabel(day: string, withYear = true): string {
  const [y, m, d] = parts(day);
  return `${d} ${MONTHS[m - 1]}${withYear ? ` ${y}` : ""}`;
}
export function rangeLabel(from: string, to: string): string {
  if (from === to) return dayLabel(from);
  const sameYear = from.slice(0, 4) === to.slice(0, 4);
  return `${dayLabel(from, !sameYear)} – ${dayLabel(to)}`;
}
export function daysBetween(from: string, to: string): number {
  const [a, b] = [parts(from), parts(to)];
  return Math.round((Date.UTC(b[0], b[1] - 1, b[2]) - Date.UTC(a[0], a[1] - 1, a[2])) / 86400000) + 1;
}
