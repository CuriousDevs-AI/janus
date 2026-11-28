/** Today as YYYY-MM-DD in India time. */
export const todayIso = (): string =>
  new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

/**
 * A wall-clock time in India ("2026-11-30", "15:00") as an exact instant (ISO, UTC).
 * The offset is written into the string, so the result is the same whatever time zone the
 * browser is in. Never subtract 5:30 by hand: a browser already in India time would shift twice.
 */
export function istToIso(day: string, time = "10:00"): string {
  return new Date(`${day}T${time}:00+05:30`).toISOString();
}

/** India's calendar day for an instant, as YYYY-MM-DD, moved by `addDays`. */
export function istDay(at: Date = new Date(), addDays = 0): string {
  const day = at.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  if (!addDays) return day;
  const [y, m, d] = day.split("-").map(Number);
  const next = new Date(Date.UTC(y, m - 1, d + addDays));
  return next.toISOString().slice(0, 10);
}

/** Day of the week in India for an instant: 0 = Sunday … 6 = Saturday. */
export function istWeekday(at: Date = new Date()): number {
  const name = at.toLocaleDateString("en-US", { timeZone: "Asia/Kolkata", weekday: "short" });
  return ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(name);
}
