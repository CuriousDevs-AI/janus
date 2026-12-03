import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import { currencySymbol, formatDate as formatDateIn, formatDateTime as formatDateTimeIn, formatMoney, formatNumber as formatNumberIn, formatRelative, formatSettings, formatTime as formatTimeIn } from "@/lib/format";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** What a plain object holds under its own key, never what every object inherits ("constructor",
 * "toString"): for keys that come from an address, such as ?view=. */
export function ownValue<T>(record: Record<string, T>, key: string): T | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}

/** Money in the company's currency (rupees); compact by default: ₹4.2L, ₹1.30Cr, ₹12.5K. */
export function formatCurrencyINR(amount: number, compact = true): string {
  if (!compact) return formatMoney(amount);
  // Lakh and crore are Indian units: other number styles get their own short form (₹4.2M).
  if (formatSettings().locale !== "en-IN") return formatMoney(amount, { compact: true });
  const symbol = currencySymbol();
  if (amount >= 10000000) return `${symbol}${(amount / 10000000).toFixed(2)}Cr`;
  if (amount >= 100000) return `${symbol}${(amount / 100000).toFixed(1)}L`;
  if (amount >= 1000) return `${symbol}${(amount / 1000).toFixed(1)}K`;
  // Below a thousand, or a refund: the exact amount, rounded to the paisa (never ₹5.8999999999999995).
  return formatMoney(amount);
}

export function formatNumber(n: number): string {
  return formatNumberIn(n);
}

export function formatRelativeTime(iso: string): string {
  return formatRelative(iso);
}

export function formatDateTime(iso: string): string {
  return formatDateTimeIn(iso, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function formatTime(iso: string): string {
  return formatTimeIn(iso, { hour: "2-digit", minute: "2-digit" });
}

export function formatDate(iso: string): string {
  return formatDateIn(iso);
}

export function initials(name: string): string {
  return name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]?.toUpperCase())
    .join("");
}

export function titleCase(value: string): string {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}
