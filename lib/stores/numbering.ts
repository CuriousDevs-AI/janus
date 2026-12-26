/**
 * Numbers a screen gives its own records ("PV-2026-0101", "INC-1002"). When two people take the same
 * one, merge-copies.ts gives the later its next number, by the same rule.
 */
type Numbered = { number?: unknown };

const DIGITS = /\d+$/;
const digits = (row: Numbered) => (typeof row.number === "string" ? Number(DIGITS.exec(row.number)?.[0] ?? 0) : 0);

/** One above the highest in the list, never a count, so a removed record's number is not given again to a later one. */
export function nextInSeries(rows: Numbered[], first: number): number {
  return rows.reduce((next, row) => Math.max(next, digits(row) + 1), first);
}

/** The next document number, in the year of the document's date, as the server numbers invoices and bills: the series carries on over the years. */
export function nextNumber(prefix: string, rows: Numbered[], date: string): string {
  return `${prefix}-${date.slice(0, 4)}-${String(nextInSeries(rows, 101)).padStart(4, "0")}`;
}

/** The same kind of number, one above the highest in the list. */
export function renumbered(number: string, rows: Numbered[]): string {
  return number.replace(DIGITS, (old) => String(nextInSeries(rows, 1)).padStart(old.length, "0"));
}
