/** A period's salaries, from the books or estimated from HR: plain functions, safe for server pages too. */

import type { PortfolioCompany } from "@/features/portfolio/types";

/** How many calendar months the period's days come to, for scaling a monthly figure such as payroll:
 * a whole month is exactly 1 (November's salaries are one month's payroll, not 30 / 30.44 of it), and
 * part of a month is its share of that month's days. The server works it out the same way
 * (portfolio/periods.py months_in), so the chat and the attention lines agree. */
export function monthsIn(period: { start: string; end: string }) {
  const end = Date.parse(`${period.end}T00:00:00Z`);
  let day = new Date(`${period.start}T00:00:00Z`);
  let total = 0;
  while (day.getTime() <= end) {
    const lastOfMonth = new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth() + 1, 0));
    const last = Math.min(end, lastOfMonth.getTime());
    total += ((last - day.getTime()) / 864e5 + 1) / lastOfMonth.getUTCDate();
    day = new Date(last + 864e5);
  }
  return total;
}

/** Payroll for the period: the salaries posted to the books where every month of it is posted,
 * otherwise an estimate from the monthly salaries in HR. Null when the company has no employee
 * records or no salaries on them: unknown, not zero. */
export const payrollFor = (item: PortfolioCompany, period: { start: string; end: string }) =>
  item.books?.current.salariesComplete ? Number(item.books.current.salariesPosted)
    : (item.people?.headcount ?? 0) > 0 && Number(item.people?.monthlyPayroll ?? 0) > 0 ? Number(item.people!.monthlyPayroll) * monthsIn(period) : null;
