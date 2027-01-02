"use client";

import * as React from "react";
import { message } from "@/lib/api/client";
import { hrRequest, pull } from "@/lib/stores/hr-server-sync";

/** One person's pay for a month as payroll worked it out (backend/janus_api/hr/payroll.py), in whole rupees. */
export interface PayLine {
  employeeId: string; name: string; paidDays: number; totalDays: number; unpaidDays: number;
  basic: number; hra: number; special: number; gross: number;
  pf: number; esi: number; pt: number; /** Null when it is left to the accountant (old tax regime). */ tds: number | null;
  net: number; claims: number; loan: number; /** What reaches the bank: net pay and claims, less the loan instalment. */ payable: number;
  pan: string | null; uan: string | null; bank: string | null; note: string | null;
}
export interface Payslip extends PayLine { month: string }
export interface PayrollMonth {
  month: string; status: "none" | "draft" | "review" | "approved" | "locked";
  lines: (PayLine & { previousNet: number | null })[];
  withoutPay: string[]; mayApprove: boolean; changedSinceApproval: boolean; posted: boolean;
  steps: { action: string; by: string; at: string; reason: string }[];
}
export type PayrollStep = "start" | "submit" | "return" | "approve" | "lock" | "reopen";
export interface Settlement { month: string; line: PayLine | null; paidInPayroll: boolean; loanOutstanding: number; claimsApproved: number }

/** Provident fund on one person's wages, or on everyone's. */
export interface StatutoryPf { wages: number; employee: number; employer: number; eps: number; edli: number; admin: number }
export interface StatutoryLine {
  employeeId: string; name: string; paidDays: number; totalDays: number; unpaidDays: number; gross: number;
  /** Null when it is not on the person's record. */ uan: string | null; esiNumber: string | null; pan: string | null;
  /** Null when none is deducted. */ pf: StatutoryPf | null;
  esi: number; esiEmployer: number; pt: number; branch: string; /** Null where payroll has no rule for the branch. */ ptState: string | null;
  tds: number | null; grossThisYear: number; tdsThisYear: number;
}
export interface StatutoryFiling {
  key: string; label: string; /** The payroll month it is for. */ month: string; dueOn: string; status: "filed" | "overdue" | "due_soon" | "upcoming"; /** What the month's payroll makes due. */ amount: number;
  filedOn: string | null; acknowledgement: string | null; paid: number | null; filedBy: string | null;
}
/** What a month's payroll owes the government (backend/janus_api/hr/statutory.py), in whole rupees. */
export interface StatutoryMonth {
  month: string; status: PayrollMonth["status"]; lines: StatutoryLine[]; pfTotal: StatutoryPf;
  quarters: { quarter: number; tds: number; monthsLocked: number }[]; filings: StatutoryFiling[];
}
export const recordFiling = (key: string, body: { filedOn: string; acknowledgement: string | null; paid: number | null }) => hrRequest<void>(`statutory/filings/${key}`, { method: "PUT", body: JSON.stringify(body) });
export const removeFiling = (key: string) => hrRequest<void>(`statutory/filings/${key}`, { method: "DELETE" });

export const readPayroll = (month: string) => hrRequest<PayrollMonth>(`payroll/${month}`);
/** Moves a month on, and reads the HR records again: locking one settles claims and loans. */
export async function movePayroll(month: string, step: PayrollStep, reason = "") {
  const next = await hrRequest<PayrollMonth>(`payroll/${month}/${step}`, { method: "POST", body: JSON.stringify({ reason }) });
  await pull().catch(() => undefined);
  return next;
}

/** What a screen shows of something read from the server; `reload` reads it again. */
function useServer<T>(read: (() => Promise<T>) | null, key: string) {
  const [state, setState] = React.useState<{ key: string; data: T | null; error: string }>({ key: "", data: null, error: "" });
  const [turn, setTurn] = React.useState(0);
  const latest = React.useRef(read);
  React.useEffect(() => { latest.current = read; });
  React.useEffect(() => {
    let stopped = false;
    if (!latest.current) return;
    latest.current().then((data) => { if (!stopped) setState({ key, data, error: "" }); }, (error) => { if (!stopped) setState({ key, data: null, error: message(error) }); });
    return () => { stopped = true; };
  }, [key, turn]);
  const current = state.key === key;
  return { data: current ? state.data : null, error: current ? state.error : "", loading: Boolean(read) && !current, reload: () => setTurn((value) => value + 1), set: (data: T) => setState({ key, data, error: "" }) };
}

export const usePayrollMonth = (month: string) => useServer(month ? () => readPayroll(month) : null, month);
export const useStatutoryMonth = (month: string) => useServer(month ? () => hrRequest<StatutoryMonth>(`statutory/${month}`) : null, `statutory:${month}`);
/** The last year's payroll filings: every month locked in Janus, the month just over and this one. */
export const useRecentFilings = () => useServer(() => hrRequest<{ filings: StatutoryFiling[]; lockedMonths: string[] }>("statutory/filings"), "statutory-filings");
/** The signed-in person's own payslips, newest first. `when` changes when a month is locked or opened. */
export const useMyPayslips = (when: string) => useServer(() => hrRequest<Payslip[]>("payslips"), `slips:${when}`);
export const useSettlement = (employeeId: string, lastDay: string) => useServer(employeeId && lastDay ? () => hrRequest<Settlement>(`settlement/${encodeURIComponent(employeeId)}?last_day=${lastDay}`) : null, `${employeeId}:${lastDay}`);
export const useMyAssets = () => useServer(() => hrRequest<{ id: string; name: string; category: string; serial: string }[]>("my-assets"), "my-assets");
