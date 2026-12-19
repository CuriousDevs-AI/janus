import { currencySymbol, formatMoney, formatNumber, formatSettings } from "@/lib/format";
/** How Sales Analytics writes numbers: the company's grouping (lakh and crore for en-IN), rupees, minutes as h/m, honest dashes. */

export const DASH = "—";
/** Where a money figure is left out because the person's role hides Deal value (field access). */
export const HIDDEN_FOR_ROLE = "Hidden for your role";

/** What a person's or team's pipeline counts, so it reconciles with the Deals board (whole deals,
 * including nobody's); empty when the figures are the company's. `unassigned`: whether the
 * figure counted deals nobody owns, as the API says. */
export function pipelineBasis(scope: "own" | "team" | "company" | undefined, unassigned: boolean | undefined): string {
  const pool = unassigned ? "unassigned deals included" : "unassigned deals not included";
  if (scope === "own") return `Your share of split deals; ${pool}.`;
  if (scope === "team") return `Your team's share of split deals; ${pool}.`;
  return "";
}

export function inr(value: string | number | null | undefined, compact = false): string {
  if (value === null || value === undefined || value === "") return DASH;
  const n = Number(value);
  if (!Number.isFinite(n)) return DASH;
  if (compact && formatSettings().locale !== "en-IN") { if (Math.abs(n) >= 1e5) return formatMoney(n, { compact: true }); }
  else if (compact) {
    if (Math.abs(n) >= 1e7) return `${currencySymbol()}${(n / 1e7).toFixed(2)} Cr`;
    if (Math.abs(n) >= 1e5) return `${currencySymbol()}${(n / 1e5).toFixed(2)} L`;
  }
  // Exact money: whole rupees, or rupees and two paise digits ("₹1,40,687.50"), never one.
  const paise = n % 1 === 0 ? 0 : 2;
  return formatMoney(n, { minimumFractionDigits: paise, maximumFractionDigits: paise });
}

/** An average of money (average deal), in whole rupees: its paise are arithmetic, not a price. */
export function inrAverage(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return DASH;
  return inr(Math.round(Number(value)));
}

export function count(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  return formatNumber(value, { maximumFractionDigits: 1 });
}

export function pct(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : `${value.toFixed(value % 1 === 0 ? 0 : 1)}%`;
}

/** Minutes as "45 min", "3 h 10 min", "2 d 4 h". */
export function minutes(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  if (value < 1) return "< 1 min";
  if (value < 60) return `${Math.round(value)} min`;
  if (value < 60 * 24) { const h = Math.floor(value / 60); const m = Math.round(value % 60); return m ? `${h} h ${m} min` : `${h} h`; }
  const d = Math.floor(value / 1440); const h = Math.round((value % 1440) / 60);
  return h ? `${d} d ${h} h` : `${d} d`;
}

export function days(value: number | null | undefined): string {
  if (value === null || value === undefined) return DASH;
  if (value === 0) return "Same day";
  if (value < 1) return "Under a day";
  return `${value.toFixed(value < 10 && value % 1 !== 0 ? 1 : 0)} ${value === 1 ? "day" : "days"}`;
}

/** Change against the comparison period, as a signed percentage; null when it cannot be said. */
export function change(now: number | null | undefined, before: number | null | undefined): number | null {
  if (now === null || now === undefined || before === null || before === undefined) return null;
  if (before === 0) return now === 0 ? 0 : null;
  return Math.round(((now - before) / Math.abs(before)) * 100);
}
