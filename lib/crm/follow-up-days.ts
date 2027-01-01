/** A suggested follow-up day (YYYY-MM-DD) that is a Sunday moves to the Monday after it. */
export function notSunday(day: string): string {
  const date = new Date(`${day}T00:00:00Z`);
  if (date.getUTCDay() === 0) date.setUTCDate(date.getUTCDate() + 1);
  return date.toISOString().slice(0, 10);
}
