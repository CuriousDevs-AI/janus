/** How the Portfolio writes money, days and changes, in the company's style (lib/format). */
import { companyDay, currencySymbol, formatDate, formatDateTime, formatMoney, formatNumber, formatSettings } from "@/lib/format";

/** Rupees the way an Indian owner reads them: ₹12,500 below a lakh, then ₹4.2L and ₹1.3Cr. */
/** Short rupees for a chart axis, one decimal so the ticks line up: ₹4.2L, ₹1.3Cr, ₹12K; a loss −₹45.0L. */
export function axisInr(value: number): string {
  if (value < 0) return `−${axisInr(-value)}`;
  return value >= 1e7 ? `₹${(value / 1e7).toFixed(1)}Cr` : value >= 1e5 ? `₹${(value / 1e5).toFixed(1)}L` : value >= 1e3 ? `₹${Math.round(value / 1e3)}K` : `₹${value}`;
}

export function inr(value: number): string {
  // Lakh and crore are Indian units: other number styles get their own short form (₹4.2M).
  if (formatSettings().locale !== "en-IN") return formatMoney(value, { compact: true, decimals: 0 });
  const symbol = currencySymbol();
  // A loss reads −₹3L, never ₹-3L.
  if (value < 0 && inr(-value) !== `${symbol}0`) return `−${inr(-value)}`;
  // Rounded half up on whole tenths, like the weekly email: ₹1.65L reads ₹1.7L, not toFixed's ₹1.6L.
  const tenths = (unit: number) => String(Math.round(value / (unit / 10)) / 10);
  if (Math.abs(value) >= 1e7) return `${symbol}${tenths(1e7)}Cr`;
  if (Math.abs(value) >= 1e5) { const l = tenths(1e5); return l === "0" ? `${symbol}${formatNumber(Math.round(value))}` : `${symbol}${l}L`; }
  return `${symbol}${formatNumber(Math.round(Math.abs(value) < 0.5 ? 0 : value))}`;
}

/** Rupees to the rupee with the company's grouping (₹1,78,500; −₹39,40,000), for tables a reader
 * ties out against the books; cards keep inr's short form. */
export function inrExact(value: number): string {
  const rounded = Math.round(value);
  const shown = formatMoney(Math.abs(rounded), { decimals: 0 });
  return rounded < 0 ? `−${shown}` : shown;
}

/** What shows in place of a deal-value figure the person's CRM role hides (field-level security). */
export const HIDDEN_FOR_ROLE = "Hidden for your role";

/** A CRM deal-value figure in rupees, or "Hidden for your role" where the company hides it from this person. */
export function dealMoney(item: { dealValueHidden?: boolean }, value: number, format: (value: number) => string = inr): string {
  return item.dealValueHidden ? HIDDEN_FOR_ROLE : format(value);
}

/** 2026-10-26 as 26 Oct 2026, read as that calendar day. */
export const day = (iso: string) => formatDate(iso);

/** A moment as Monday, 2 Nov, 9:00 am on the company's clock. */
export const when = (iso: string) => formatDateTime(iso, { weekday: "long", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

/** Today's date on the company's clock, as 2026-11-02. */
export const todayIst = () => companyDay();

/** The change against the same days before, in words a reader can check against the two figures. */
export function change(current: number, previous: number) {
  if (previous === 0) return current === 0 ? "Same as before" : current > 0 ? "New this period" : "None in the same days before";
  const raw = Math.round(((current - previous) / previous) * 100);
  if (raw === 0) return "Same as before";
  const percent = Math.max(-999, Math.min(999, raw));
  return `${percent > 0 ? "+" : ""}${percent}${Math.abs(raw) > 999 ? "+" : ""}% on the same days before`;
}

export const severityTone = { high: "danger", medium: "warning", low: "neutral" } as const;
export const severityName = { high: "High", medium: "Medium", low: "Low" } as const;
export const healthTone = { red: "danger", amber: "warning", green: "success" } as const;
export const healthName = { red: "Needs you", amber: "Watch", green: "On track" } as const;

/** Whole months, or part of one, from one day to another (ISO days), as TDS interest is charged. */
export function monthsOrPart(from: string, to: string) {
  const a = new Date(`${from}T00:00:00Z`), b = new Date(`${to}T00:00:00Z`);
  const whole = (b.getUTCFullYear() - a.getUTCFullYear()) * 12 + b.getUTCMonth() - a.getUTCMonth() - (b.getUTCDate() < a.getUTCDate() ? 1 : 0);
  return Math.max(1, whole + 1);
}
