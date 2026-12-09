/**
 * How Janus writes dates, times, money and numbers: one place, read from the company's profile
 * (Business → Company profile), which reaches the browser with the session (/me → tenant).
 *
 * Until a session is known (sign-in pages, a first paint) the Indian defaults apply: English
 * (India) with lakh and crore grouping, India time, rupees, DD/MM/YYYY.
 *
 * Janus is in English only. The company's language setting chooses the number and date style
 * (en-IN, en-GB, en-US), not a translation.
 *
 * Plain functions, not hooks: the session provider sets the settings before anything inside it
 * renders, and re-renders the app when they change, so lib code and components read the same.
 */

export type DateOrder = "DD/MM/YYYY" | "MM/DD/YYYY" | "YYYY-MM-DD";
export type NumberLocale = "en-IN" | "en-GB" | "en-US";

export interface FormatSettings {
  locale: NumberLocale;
  timeZone: string;
  currency: string;
  dateFormat: DateOrder;
}

/** The choices the company profile offers, and nothing the helpers cannot write. */
export const DATE_FORMATS: { value: DateOrder; label: string; example: string }[] = [
  { value: "DD/MM/YYYY", label: "Day first", example: "30/11/2026 · 30 Nov 2026" },
  { value: "MM/DD/YYYY", label: "Month first", example: "11/30/2026 · Nov 30, 2026" },
  { value: "YYYY-MM-DD", label: "Year first", example: "2026-11-30 · 2026 Nov 30" },
];
export const NUMBER_LOCALES: { value: NumberLocale; label: string; example: string }[] = [
  { value: "en-IN", label: "English (India)", example: "12,34,567.50" },
  { value: "en-GB", label: "English (UK)", example: "1,234,567.50" },
  { value: "en-US", label: "English (US)", example: "1,234,567.50" },
];

export const DEFAULT_FORMAT: FormatSettings = { locale: "en-IN", timeZone: "Asia/Kolkata", currency: "INR", dateFormat: "DD/MM/YYYY" };

let current: FormatSettings = DEFAULT_FORMAT;

function validZone(zone: unknown): zone is string {
  if (typeof zone !== "string" || !zone) return false;
  try { new Intl.DateTimeFormat("en", { timeZone: zone }); return true; } catch { return false; }
}
function validCurrency(code: unknown): code is string {
  if (typeof code !== "string" || !/^[A-Z]{3}$/.test(code)) return false;
  try { new Intl.NumberFormat("en", { style: "currency", currency: code }); return true; } catch { return false; }
}

/** Set from the session's company. Anything missing or unknown falls back to the Indian default. */
export function setFormatSettings(next: Partial<Record<keyof FormatSettings, unknown>> | null | undefined): void {
  const value = next ?? {};
  current = {
    locale: NUMBER_LOCALES.some((item) => item.value === value.locale) ? (value.locale as NumberLocale) : DEFAULT_FORMAT.locale,
    timeZone: validZone(value.timeZone) ? value.timeZone : DEFAULT_FORMAT.timeZone,
    currency: validCurrency(value.currency) ? value.currency : DEFAULT_FORMAT.currency,
    dateFormat: DATE_FORMATS.some((item) => item.value === value.dateFormat) ? (value.dateFormat as DateOrder) : DEFAULT_FORMAT.dateFormat,
  };
}

export function formatSettings(): FormatSettings {
  return current;
}

export type When = string | number | Date | null | undefined;

const DAY_ONLY = /^\d{4}-\d{2}-\d{2}$/;

/**
 * The instant to write, and the zone to read it in. A bare day ("2026-11-30") is a calendar day,
 * not a moment: it is read as that day whatever the company's zone, so it never slips a day.
 */
function resolve(value: When, zone?: string): { date: Date; zone: string } | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string" && DAY_ONLY.test(value)) {
    const [y, m, d] = value.split("-").map(Number);
    return { date: new Date(Date.UTC(y, m - 1, d, 12)), zone: "UTC" };
  }
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : { date, zone: zone ?? current.timeZone };
}

export type DateOptions = Pick<Intl.DateTimeFormatOptions, "day" | "month" | "year" | "weekday" | "dateStyle"> & { timeZone?: string };
export type TimeOptions = Pick<Intl.DateTimeFormatOptions, "hour" | "minute" | "second" | "hour12" | "timeStyle"> & { timeZone?: string };

const DEFAULT_DATE: DateOptions = { day: "numeric", month: "short", year: "numeric" };
const DEFAULT_TIME: TimeOptions = { hour: "numeric", minute: "2-digit" };

function dateFields(options: DateOptions): DateOptions {
  if (options.dateStyle === "full") return { weekday: "long", day: "numeric", month: "long", year: "numeric" };
  if (options.dateStyle === "long") return { day: "numeric", month: "long", year: "numeric" };
  if (options.dateStyle === "medium") return DEFAULT_DATE;
  if (options.dateStyle === "short") return { day: "2-digit", month: "2-digit", year: "numeric" };
  return options.day || options.month || options.year || options.weekday ? options : DEFAULT_DATE;
}

/** The day part, in the company's order. Numeric months follow the pattern exactly (05/11/2026). */
function writeDate(date: Date, zone: string, options: DateOptions): string {
  const fields = dateFields(options);
  const numeric = fields.month === "numeric" || fields.month === "2-digit";
  const intl: Intl.DateTimeFormatOptions = { timeZone: zone };
  if (fields.day) intl.day = numeric ? "2-digit" : fields.day;
  if (fields.month) intl.month = numeric ? "2-digit" : fields.month;
  if (fields.year) intl.year = fields.year;
  if (fields.weekday) intl.weekday = fields.weekday;
  const parts = new Intl.DateTimeFormat(current.locale, intl).formatToParts(date);
  const pick = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value;
  const d = pick("day"), m = pick("month"), y = pick("year"), w = pick("weekday");
  const order = current.dateFormat;
  let body: string;
  if (numeric) body = (order === "MM/DD/YYYY" ? [m, d, y] : order === "YYYY-MM-DD" ? [y, m, d] : [d, m, y]).filter(Boolean).join(order === "YYYY-MM-DD" ? "-" : "/");
  else if (order === "MM/DD/YYYY") body = [[m, d].filter(Boolean).join(" "), y].filter(Boolean).join(d && y ? ", " : " ");
  else body = (order === "YYYY-MM-DD" ? [y, m, d] : [d, m, y]).filter(Boolean).join(" ");
  return w ? (body ? `${w}, ${body}` : w) : body;
}

function timeFields(options: TimeOptions): TimeOptions {
  if (options.timeStyle === "full" || options.timeStyle === "long" || options.timeStyle === "medium") return { hour: "numeric", minute: "2-digit", second: "2-digit", hour12: options.hour12 };
  if (options.timeStyle === "short") return { ...DEFAULT_TIME, hour12: options.hour12 };
  return options.hour || options.minute || options.second ? options : { ...DEFAULT_TIME, hour12: options.hour12 };
}

function writeTime(date: Date, zone: string, options: TimeOptions): string {
  const { hour, minute, second, hour12 } = timeFields(options);
  return new Intl.DateTimeFormat(current.locale, { timeZone: zone, hour, minute, second, hour12 }).format(date);
}

/** A day: 30 Nov 2026 by default; pass Intl-style fields for others ({ day: "numeric", month: "short" }). */
export function formatDate(value: When, options: DateOptions = DEFAULT_DATE, empty = ""): string {
  const at = resolve(value, options.timeZone);
  return at ? writeDate(at.date, at.zone, options) : empty;
}

/** A time of day in the company's zone: 3:45 pm. */
export function formatTime(value: When, options: TimeOptions = DEFAULT_TIME, empty = ""): string {
  const at = resolve(value, options.timeZone);
  return at ? writeTime(at.date, at.zone, options) : empty;
}

/** A moment: 30 Nov 2026, 3:45 pm. Date fields and time fields may be given together, as with Intl. */
export function formatDateTime(value: When, options: DateOptions & TimeOptions = {}, empty = ""): string {
  const at = resolve(value, options.timeZone);
  if (!at) return empty;
  const { hour, minute, second, hour12, timeStyle, ...dateOptions } = options;
  return `${writeDate(at.date, at.zone, dateOptions)}, ${writeTime(at.date, at.zone, { hour, minute, second, hour12, timeStyle })}`;
}

/** "just now", "5m ago", "3h ago", "2d ago" (and "in 5m" ahead); older than a week, the day. A bare
 * day ("2026-12-01") has no time, so it is counted in the company's days: "today", "yesterday", "3d ago". */
export function formatRelative(value: When, now: Date = new Date()): string {
  if (typeof value === "string" && DAY_ONLY.test(value)) return relativeDay(value, now);
  const at = resolve(value);
  if (!at) return "";
  const diffMin = Math.round((now.getTime() - at.date.getTime()) / 60000);
  const ahead = diffMin < 0;
  const minutes = Math.abs(diffMin);
  const say = (n: number, unit: string) => (ahead ? `in ${n}${unit}` : `${n}${unit} ago`);
  if (minutes < 1) return "just now";
  if (minutes < 60) return say(minutes, "m");
  const hours = Math.round(minutes / 60);
  if (hours < 24) return say(hours, "h");
  const days = Math.round(hours / 24);
  if (days < 7) return say(days, "d");
  return formatDate(at.date, { day: "numeric", month: "short", year: at.date.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}

function relativeDay(day: string, now: Date): string {
  const utc = (value: string) => { const [y, m, d] = value.split("-").map(Number); return Date.UTC(y, m - 1, d); };
  const days = Math.round((utc(companyDay(now)) - utc(day)) / 86400000);
  if (days === 0) return "today";
  if (days === 1) return "yesterday";
  if (days === -1) return "tomorrow";
  if (Math.abs(days) < 7) return days > 0 ? `${days}d ago` : `in ${-days}d`;
  return formatDate(day, { day: "numeric", month: "short", year: day.slice(0, 4) === companyDay(now).slice(0, 4) ? undefined : "numeric" });
}

/** A plain number with the company's grouping (12,34,567 for en-IN). */
/** A count, grouped, with its noun, singular for exactly one: "1 claim", "0 claims", "2,018 leads". */
export function plural(count: number, one: string, many = `${one}s`): string {
  return `${formatNumber(count)} ${count === 1 ? one : many}`;
}

export function formatNumber(value: number | string | null | undefined, options: Intl.NumberFormatOptions = {}, empty = ""): string {
  if (value === null || value === undefined || value === "") return empty;
  const n = Number(value);
  return Number.isFinite(n) ? new Intl.NumberFormat(current.locale, options).format(n) : empty;
}

export interface MoneyOptions {
  /** Fixed decimals; "auto" (the default) shows paise only when there are any. */
  decimals?: number | "auto";
  minimumFractionDigits?: number;
  maximumFractionDigits?: number;
  /** Short form for tiles and axes: ₹4.2L and ₹1.3Cr for en-IN, ₹4.2M elsewhere. */
  compact?: boolean;
  /** A record's own currency, when it has one; otherwise the company's. */
  currency?: string;
  signDisplay?: Intl.NumberFormatOptions["signDisplay"];
}

/** The currency's symbol as the company writes it (₹). */
export function currencySymbol(currency = current.currency): string {
  return new Intl.NumberFormat(current.locale, { style: "currency", currency }).formatToParts(0).find((part) => part.type === "currency")?.value ?? currency;
}

/** Money in the company's currency and grouping: ₹12,34,567.50. Display only; the value is never changed. */
export function formatMoney(value: number | string | null | undefined, options: MoneyOptions = {}, empty = ""): string {
  if (value === null || value === undefined || value === "") return empty;
  const n = Number(value);
  if (!Number.isFinite(n)) return empty;
  const currency = options.currency && validCurrency(options.currency) ? options.currency : current.currency;
  if (options.compact) {
    if (current.locale === "en-IN") {
      const abs = Math.abs(n), sign = n < 0 ? "-" : "", symbol = currencySymbol(currency);
      const digits = options.maximumFractionDigits ?? 1;
      const short = (unit: number, suffix: string) => `${sign}${symbol}${Number((abs / unit).toFixed(digits))}${suffix}`;
      if (abs >= 1e7) return short(1e7, "Cr");
      if (abs >= 1e5) return short(1e5, "L");
      if (abs >= 1e3) return short(1e3, "K");
    } else if (Math.abs(n) >= 1e3) {
      return new Intl.NumberFormat(current.locale, { style: "currency", currency, notation: "compact", maximumFractionDigits: options.maximumFractionDigits ?? 1 }).format(n);
    }
  }
  const auto = options.decimals === undefined || options.decimals === "auto";
  const min = options.minimumFractionDigits ?? (auto ? (Number.isInteger(n) ? 0 : 2) : (options.decimals as number));
  const max = Math.max(min, options.maximumFractionDigits ?? (auto ? (Number.isInteger(n) ? 0 : 2) : (options.decimals as number)));
  return new Intl.NumberFormat(current.locale, { style: "currency", currency, minimumFractionDigits: min, maximumFractionDigits: max, signDisplay: options.signDisplay }).format(n);
}

/** Money exactly as the books hold it, for tables a reader ties out: paise only when there are any
 * (₹15,30,799.50; ₹14,47,920), and a loss written −₹39,40,000, never ₹-39,40,000. */
export function formatExactMoney(value: number): string {
  // To the paisa first, so a sum's float residue (…920.0000001) does not print as ".00".
  const paise = Math.round(value * 100) / 100;
  const shown = formatMoney(Math.abs(paise), { decimals: "auto" });
  return paise < 0 ? `−${shown}` : shown;
}

// --- Calendar days in the company's zone -------------------------------------------------------

/** The company's calendar day for an instant, as YYYY-MM-DD, moved by `addDays`. A data key, not display. */
export function companyDay(at: Date = new Date(), addDays = 0): string {
  const day = at.toLocaleDateString("en-CA", { timeZone: current.timeZone });
  if (!addDays) return day;
  const [y, m, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + addDays)).toISOString().slice(0, 10);
}

/** Day of the week in the company's zone: 0 = Sunday … 6 = Saturday. */
export function companyWeekday(at: Date = new Date()): number {
  const name = at.toLocaleDateString("en-US", { timeZone: current.timeZone, weekday: "short" });
  return ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(name);
}

/** The hour (0–23) and minute on the company's clock for an instant. */
export function companyClock(at: Date = new Date()): { hour: number; minute: number } {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: current.timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(at);
  return { hour: Number(parts.find((p) => p.type === "hour")?.value ?? 0), minute: Number(parts.find((p) => p.type === "minute")?.value ?? 0) };
}

/** "HH:MM" on the company's clock, 24-hour: the value a time input holds. */
export function companyTimeValue(at: Date = new Date()): string {
  const { hour, minute } = companyClock(at);
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

/** The company zone's offset from UTC on that day, as "+05:30". */
export function companyOffset(day: string, zone = current.timeZone): string {
  const [y, m, d] = day.split("-").map(Number);
  const probe = new Date(Date.UTC(y, (m || 1) - 1, d || 1, 12));
  const name = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "longOffset" }).formatToParts(probe).find((part) => part.type === "timeZoneName")?.value ?? "GMT";
  const match = /GMT([+-])(\d{2}):?(\d{2})?/.exec(name);
  return match ? `${match[1]}${match[2]}:${match[3] ?? "00"}` : "+00:00";
}

/**
 * A wall-clock time in the company ("2026-11-30", "15:00") as an exact instant (ISO, UTC). The
 * offset is written into the string, so the result is the same whatever zone the browser is in.
 */
export function companyTimeToIso(day: string, time = "10:00"): string {
  return new Date(`${day}T${time}:00${companyOffset(day)}`).toISOString();
}
