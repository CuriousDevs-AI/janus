import { companyDay, companyTimeToIso, companyWeekday } from "@/lib/format";

/*
 * Calendar days on the company's clock (its timezone in Company profile; India time by default).
 * The names say "ist" from when every company ran on India time; they follow the company's zone.
 */

/** Today as YYYY-MM-DD in the company's timezone. */
export const todayIso = (): string => companyDay();

/**
 * A wall-clock time in the company ("2026-11-30", "15:00") as an exact instant (ISO, UTC).
 * The offset is written into the string, so the result is the same whatever time zone the
 * browser is in. Never subtract the offset by hand: a browser already in that zone would shift twice.
 */
export function istToIso(day: string, time = "10:00"): string {
  return companyTimeToIso(day, time);
}

/** The company's calendar day for an instant, as YYYY-MM-DD, moved by `addDays`. */
export function istDay(at: Date = new Date(), addDays = 0): string {
  return companyDay(at, addDays);
}

/** Day of the week in the company's timezone for an instant: 0 = Sunday … 6 = Saturday. */
export function istWeekday(at: Date = new Date()): number {
  return companyWeekday(at);
}
