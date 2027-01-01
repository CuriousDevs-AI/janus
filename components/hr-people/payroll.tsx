"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Download, FileText, LockKeyhole } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { message } from "@/lib/api/client";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { deducted, deductionsOf, downloadHrFile, earningsOf, extrasOf, payslipMonth, payslipText } from "@/lib/hr/payroll";
import { movePayroll, useMyPayslips, usePayrollMonth, type PayrollStep, type Payslip } from "@/lib/hr/payroll-api";
import { actorDisplayName, canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrHistoryAction, HrModal, HrPanel, HrStats, HrStatus, HrTable, downloadHrCsv, hrCell, hrInputClass, hrMoney } from "@/components/hr-people/operations-ui";
import type { HrDemoRole, HrEmployee, HrPayrollIssue } from "@/lib/types";
import { formatDate, formatDateTime } from "@/lib/format";

const monthLabel = (key: string) => formatDate(`${key}-01`, { month: "long", year: "numeric" });
const signed = (value: number) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${hrMoney(Math.abs(value))}`;
const when = (value: string) => formatDateTime(value, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
/** The last months that are over, newest first: payroll follows India's calendar. */
function monthsOver(count: number) {
  const [year, month] = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }).split("-").map(Number);
  return Array.from({ length: count }, (_, index) => { const date = new Date(Date.UTC(year, month - 2 - index, 1)); return date.toISOString().slice(0, 7); });
}
const stepLabels: Record<string, string> = { start: "started", submit: "sent for approval", return: "sent back to draft", approve: "approved", lock: "locked", reopen: "opened again", posted: "posted" };
const stepDone: Record<PayrollStep, string> = { start: "Payroll started", submit: "Sent for approval", return: "Sent back to draft", approve: "Payroll approved", lock: "Payroll locked. Payslips are published.", reopen: "Payroll opened again. Its payslips are withdrawn." };

interface Exception { id: string; title: string; detail: string; severity: HrPayrollIssue["severity"]; status: HrPayrollIssue["status"]; record: boolean; employeeName: string; amountDelta: number }

export function HrPayrollView({ role, actorId, personal = false }: { role: HrDemoRole; actorId: string; personal?: boolean }) {
  return personal ? <MyPayslips actorId={actorId} /> : <PayrollRuns role={role} actorId={actorId} />;
}

function PayrollRuns({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees, payrollRuns, payrollIssues, updatePayrollIssue } = useHrPeopleStore();
  const log = useHrOperationsStore((state) => state.log);
  const over = monthsOver(12);
  const months = [...new Set([...over, ...payrollRuns.map((item) => item.id.replace(/^pay-/, ""))])].sort().reverse();
  const [key, setKey] = React.useState(over[0]);
  const { data: month, error, loading, reload, set } = usePayrollMonth(key);
  const [slip, setSlip] = React.useState<Payslip | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [reason, setReason] = React.useState<{ title: string; confirm: string; onSubmit: (reason: string) => void } | null>(null);
  const manager = canManageHr(role);
  const actor = actorDisplayName(employees.find((item) => item.id === actorId)?.name);
  const statusOf = (value: string) => payrollRuns.find((item) => item.id === `pay-${value}`)?.status;
  const picker = <select aria-label="Payroll month" className={`${hrInputClass} w-auto`} value={key} onChange={(event) => setKey(event.target.value)}>{months.map((item) => <option key={item} value={item}>{monthLabel(item)}{statusOf(item) ? "" : " · not started"}</option>)}</select>;
  if (!month) return <HrPanel title="Payroll run" actions={picker}><HrEmpty>{loading ? "Working out the month…" : <>{error} <button type="button" className="text-accent underline" onClick={reload}>Try again</button></>}</HrEmpty></HrPanel>;

  const { lines, status } = month;
  const locked = status === "locked";
  const sum = (pick: (line: (typeof lines)[number]) => number) => lines.reduce((total, line) => total + pick(line), 0);
  const gross = sum((line) => line.gross), net = sum((line) => line.net), payable = sum((line) => line.payable);
  const claims = sum((line) => line.claims), loans = sum((line) => line.loan);
  const previousNet = sum((line) => line.previousNet ?? 0);
  const change = previousNet ? ((net - previousNet) / previousNet) * 100 : null;
  const rows = lines.map((line) => {
    const delta = line.net - (line.previousNet ?? 0);
    const pct = line.previousNet ? (delta / line.previousNet) * 100 : null;
    const short = line.totalDays - line.paidDays - line.unpaidDays;
    const flags = [line.previousNet === null && "No payslip last month", line.unpaidDays > 0 && `${line.unpaidDays} ${line.unpaidDays === 1 ? "day" : "days"} without pay`, short > 0 && "Part of the month", line.claims > 0 && `Claims ${hrMoney(line.claims)}`, line.loan > 0 && `Loan −${hrMoney(line.loan)}`, line.tds === null && "TDS left to the accountant"].filter(Boolean) as string[];
    return { line, delta, pct, flags, person: employees.find((item) => item.id === line.employeeId) };
  });
  const exceptions: Exception[] = [
    ...(key === over[0] ? payrollIssues.map((issue): Exception => ({ ...issue, record: true })) : []),
    ...month.withoutPay.map((name): Exception => ({ id: `no-pay-${name}`, title: "No salary on record", detail: "No payslip is made for them. Add their pay in Promotions & changes.", severity: "high", status: "open", record: false, employeeName: name, amountDelta: 0 })),
    ...rows.filter((row) => row.pct !== null && Math.abs(row.pct) >= 10).map((row): Exception => ({ id: `swing-${row.line.employeeId}`, title: `Net pay ${row.pct! > 0 ? "up" : "down"} ${Math.abs(row.pct!).toFixed(0)}% on last month`, detail: row.flags.join(" · "), severity: "low", status: "open", record: false, employeeName: row.line.name, amountDelta: row.delta })),
  ];
  const blockers = exceptions.filter((item) => item.record && item.status === "open");

  async function move(step: PayrollStep, why = "") {
    setBusy(true);
    try {
      set(await movePayroll(key, step, why));
      toast.success(stepDone[step]);
    } catch (failure) {
      toast.error(message(failure));
      reload();
    } finally {
      setBusy(false);
    }
  }
  const ask = (title: string, confirm: string, onSubmit: (value: string) => void) => setReason({ title, confirm, onSubmit });

  function exportCsv() {
    downloadHrCsv(`payroll-register-${key}.csv`, [["Employee ID", "Employee", "Paid days", "Days without pay", "Gross", "PF", "ESI", "Professional tax", "TDS", "Net", "Claims paid", "Loan instalment", "To pay", "Notes"], ...rows.map(({ line, flags }) => [line.employeeId.toUpperCase(), line.name, `${line.paidDays}/${line.totalDays}`, line.unpaidDays, line.gross, line.pf, line.esi, line.pt, line.tds ?? "", line.net, line.claims, line.loan, line.payable, flags.join("; ")]), ["", "Total", "", "", gross, sum((line) => line.pf), sum((line) => line.esi), sum((line) => line.pt), sum((line) => line.tds ?? 0), net, claims, loans, payable, ""]]);
    log({ recordId: `pay-${key}`, actorId, action: "exported_register", reason: "" });
  }

  const says = {
    none: "Not started. These are the figures it would have now.",
    draft: "Draft. Check the register, then send it for approval.",
    review: month.mayApprove ? "Waiting for approval. Check the figures, then approve or send it back." : "Waiting for approval by someone other than the person who sent it.",
    approved: month.changedSinceApproval ? "Pay, leave or claims changed after approval. Send it back and have it approved again." : "Approved. Lock it to publish payslips and settle claims and loans.",
    locked: lines.length ? `Locked. Payslips are published.${month.posted ? " Its salaries are in the books." : ""}` : "This month was locked before Janus kept its payslips. The Owner can open it again and lock it to publish them.",
  }[status];

  return <div className="space-y-5">
    <HrStats items={[{ label: "Gross pay", value: hrMoney(gross), hint: `${lines.length} ${lines.length === 1 ? "person" : "people"} · ${monthLabel(key)}` }, { label: "Net pay", value: hrMoney(net), hint: `Deductions ${hrMoney(gross - net)}` }, { label: "To pay out", value: hrMoney(payable), hint: claims || loans ? `Claims +${hrMoney(claims)} · loans −${hrMoney(loans)}` : "No claims or loan instalments" }, { label: "Net vs last month", value: change === null ? "—" : `${change > 0 ? "+" : ""}${change.toFixed(1)}%`, hint: previousNet ? signed(net - previousNet) : "No locked payroll last month" }]} />
    <HrPanel title="Payroll run" description="From salaries, unpaid leave and absences, approved claims and loans. PF, ESI, professional tax and TDS follow India's rules; have your accountant confirm special cases." actions={<div className="flex flex-wrap items-center gap-2">{picker}{status !== "none" && <HrStatus status={status} />}<Button size="sm" variant="outline" disabled={!lines.length} onClick={exportCsv}><Download className="mr-1 size-3.5" />Export register</Button></div>}>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3 text-sm">
        <p className="flex items-center gap-2 text-muted-foreground">{locked && <LockKeyhole className="size-4 shrink-0" />}{says}</p>
        {manager && <div className="flex flex-wrap gap-2">
          {status === "none" && <Button disabled={busy || !lines.length} onClick={() => move("start")}>Start payroll</Button>}
          {status === "draft" && <Button disabled={busy || !lines.length} onClick={() => move("submit")}>Send for approval</Button>}
          {(status === "review" || status === "approved") && <Button variant="outline" disabled={busy} onClick={() => ask("Send back to draft", "Send back", (text) => void move("return", text))}>Send back</Button>}
          {status === "review" && <Button disabled={busy || !month.mayApprove || blockers.length > 0} title={!month.mayApprove ? "Someone other than the person who sent it must approve" : blockers.length ? "Resolve or defer the open exceptions first" : undefined} onClick={() => move("approve")}>Approve payroll</Button>}
          {status === "approved" && !month.changedSinceApproval && <Button disabled={busy} onClick={() => move("lock")}><LockKeyhole className="mr-1 size-3.5" />Lock payroll</Button>}
          {locked && role === "owner" && !month.posted && <Button variant="outline" disabled={busy} onClick={() => ask("Open locked payroll again", "Open again", (text) => void move("reopen", text))}>Open again</Button>}
        </div>}
      </div>
      <HrTable headings={["Employee", "Paid days", "Gross", "Deductions", "Net", "To pay", "Vs last month", "Notes", ""]}>
        {rows.map(({ line, delta, pct, flags, person }) => <tr key={line.employeeId}><td className={hrCell}><p className="font-medium">{line.name}</p><p className="text-xs text-muted-foreground">{line.employeeId.toUpperCase()}{person ? ` · ${person.department}` : ""}</p></td><td className={hrCell}>{line.paidDays}/{line.totalDays}</td><td className={hrCell}>{hrMoney(line.gross)}</td><td className={hrCell}>{hrMoney(deducted(line))}</td><td className={hrCell}>{hrMoney(line.net)}</td><td className={`${hrCell} font-medium`}>{hrMoney(line.payable)}</td><td className={hrCell}>{line.previousNet !== null ? <><span className={delta === 0 ? "text-muted-foreground" : delta > 0 ? "text-success" : "text-danger"}>{delta === 0 ? "No change" : signed(delta)}</span>{pct !== null && delta !== 0 && <span className="block text-xs text-muted-foreground">{pct > 0 ? "+" : ""}{pct.toFixed(1)}%</span>}</> : <span className="text-muted-foreground">—</span>}</td><td className={`${hrCell} text-xs text-muted-foreground`}>{flags.length ? flags.join(" · ") : "—"}</td><td className={hrCell}><Button size="sm" variant="outline" onClick={() => setSlip({ ...line, month: key })}>Payslip</Button></td></tr>)}
        {!lines.length && <tr><td colSpan={9}><HrEmpty>{locked ? "No payslips are kept for this month." : "Nobody has pay on record for this month. Add monthly pay to your employees first."}</HrEmpty></td></tr>}
      </HrTable>
    </HrPanel>
    <HrPanel title="Exceptions" description="Recorded issues must be resolved or deferred with a reason before approval. The others are for you to check.">
      {exceptions.length ? <ul className="divide-y divide-border">{exceptions.map((item) => <li key={item.id} className="flex flex-wrap items-start justify-between gap-3 px-5 py-3 text-sm"><div className="min-w-0 flex-1"><p className="font-medium">{item.title} <span className="font-normal text-muted-foreground">· {item.employeeName}</span></p><p className="mt-1 text-xs text-muted-foreground">{item.detail}{item.amountDelta ? ` · ${signed(item.amountDelta)}` : ""}</p></div><div className="flex items-center gap-2"><HrStatus status={item.record ? item.status : item.severity === "high" ? "attention" : "info"} />
        {item.record && !locked && manager && (item.status === "open" ? <><Button size="sm" variant="outline" onClick={() => ask(`Defer: ${item.title}`, "Defer", (text) => { updatePayrollIssue(item.id, "deferred"); log({ recordId: `pay-${key}`, actorId, action: "deferred_exception", reason: `${item.title} (${item.employeeName}): ${text}` }); })}>Defer</Button><Button size="sm" onClick={() => { updatePayrollIssue(item.id, "resolved"); log({ recordId: `pay-${key}`, actorId, action: "resolved_exception", reason: `${item.title} (${item.employeeName})` }); }}>Resolve</Button></> : <Button size="sm" variant="outline" onClick={() => { updatePayrollIssue(item.id, "open"); log({ recordId: `pay-${key}`, actorId, action: "reopened_exception", reason: `${item.title} (${item.employeeName})` }); }}>Reopen</Button>)}
      </div></li>)}</ul> : <HrEmpty>No exceptions for this month.</HrEmpty>}
    </HrPanel>
    <HrPanel title="Run history" description="Who sent, approved and locked this month.">{month.steps.length ? <ol className="divide-y divide-border text-sm">{[...month.steps].reverse().map((item) => <li key={item.at} className="px-5 py-2"><HrHistoryAction action={stepLabels[item.action] ?? item.action} reason={item.reason} /><p className="text-xs text-muted-foreground">{item.by} · {when(item.at)}</p></li>)}</ol> : <HrEmpty>No actions recorded yet.</HrEmpty>}</HrPanel>
    {slip && <PayslipDialog slip={slip} employee={employees.find((item) => item.id === slip.employeeId)} published={locked} onClose={() => setSlip(null)} />}
    {reason && <ReasonDialog title={reason.title} confirm={reason.confirm} onClose={() => setReason(null)} onSubmit={(text) => { reason.onSubmit(text); setReason(null); }} />}
    {locked && <p className="text-xs text-muted-foreground">Locked payroll costs appear in <Link href="/workspace/finance-accounting?view=hr-costs" className="text-accent underline">Finance → Payroll & HR Costs</Link> and are included in the Profit & Loss statement. Post them to the books from the Portfolio.</p>}
    <p className="text-[11px] text-muted-foreground">Acting as {actor}.</p>
  </div>;
}

function ReasonDialog({ title, confirm, onSubmit, onClose }: { title: string; confirm: string; onSubmit: (reason: string) => void; onClose: () => void }) {
  const [text, setText] = React.useState("");
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={title} description="A reason is required and is kept in the history.">
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (text.trim().length >= 5) onSubmit(text.trim()); }}>
      <Textarea aria-label="Reason" required minLength={5} maxLength={300} value={text} onChange={(event) => setText(event.target.value)} className="rounded-none" placeholder="e.g. Awaiting bank proof, will pay in the next cycle" />
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={text.trim().length < 5}>{confirm}</Button></div>
    </form>
  </HrModal>;
}

export function PayslipDialog({ slip, employee, published, onClose }: { slip: Payslip; employee?: HrEmployee; published: boolean; onClose: () => void }) {
  const extras = extrasOf(slip);
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={`${payslipMonth(slip.month)} payslip`} description={`${slip.name} · ${slip.employeeId.toUpperCase()}${employee ? ` · ${employee.title}` : ""}`}>
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2"><span className="text-muted-foreground">Paid days {slip.paidDays}/{slip.totalDays}{slip.unpaidDays ? ` · ${slip.unpaidDays} without pay` : ""}</span><HrStatus status={published ? "published" : "review"} /></div>
      <dl className="grid gap-2 border border-border px-3 py-2 text-xs sm:grid-cols-3">{[["PAN", slip.pan], ["UAN", slip.uan], ["Bank", slip.bank]].map(([label, value]) => <div key={label}><dt className="text-muted-foreground">{label}</dt><dd className="mt-0.5 break-words">{value ?? "Not on file"}</dd></div>)}</dl>
      <div className="grid gap-4 sm:grid-cols-2">{([["Earnings", earningsOf(slip), slip.gross, "Gross"], ["Deductions", deductionsOf(slip), deducted(slip), "Total deductions"]] as const).map(([title, items, total, totalLabel]) => <div key={title} className="border border-border"><p className="border-b border-border bg-surface-2 px-3 py-2 text-xs font-semibold">{title}</p><ul className="divide-y divide-border">{items.map((item) => <li key={item.label} className="flex justify-between gap-3 px-3 py-2"><span>{item.label}</span><span>{hrMoney(item.amount)}</span></li>)}</ul><p className="flex justify-between border-t border-border px-3 py-2 font-medium"><span>{totalLabel}</span><span>{hrMoney(total)}</span></p></div>)}</div>
      <p className="flex items-center justify-between border border-border bg-surface-2 px-3 py-3 text-base font-semibold"><span>Net pay</span><span>{hrMoney(slip.net)}</span></p>
      {extras.length > 0 && <ul className="divide-y divide-border border border-border">{extras.map((item) => <li key={item.label} className="flex justify-between px-3 py-2"><span>{item.label}</span><span>{signed(item.amount)}</span></li>)}<li className="flex justify-between bg-surface-2 px-3 py-2 font-semibold"><span>Paid to {published ? "the bank" : "them"}</span><span>{hrMoney(slip.payable)}</span></li></ul>}
      {slip.note && <p className="text-xs text-muted-foreground">{slip.note}</p>}
      {!published && <p className="text-xs text-muted-foreground">Draft figures. The employee gets the payslip when payroll is locked.</p>}
      {employee && <div className="flex justify-end"><Button variant="outline" onClick={() => downloadHrFile(`payslip-${employee.id}-${slip.month}.txt`, payslipText(slip, employee, published))}><FileText className="mr-1 size-3.5" />Download</Button></div>}
    </div>
  </HrModal>;
}

/** Which months are locked, so a page with payslips reads them again when that changes. */
export const lockedMonths = (runs: { id: string; status: string }[]) => runs.filter((item) => item.status === "locked").map((item) => item.id).join();

function MyPayslips({ actorId }: { actorId: string }) {
  const { employees, payrollRuns } = useHrPeopleStore();
  const employee = employees.find((item) => item.id === actorId);
  const { data: slips, error, loading } = useMyPayslips(lockedMonths(payrollRuns));
  const [open, setOpen] = React.useState<Payslip | null>(null);
  if (!employee) return <HrPanel title="My payslips"><HrEmpty>This account is not linked to an employee record. Ask HR to link your account.</HrEmpty></HrPanel>;
  const waiting = payrollRuns.filter((run) => run.status !== "locked");
  return <div className="space-y-5">
    <HrPanel title="My payslips" description="A payslip appears here after payroll for that month is locked.">
      {loading || error ? <HrEmpty>{error || "Loading your payslips…"}</HrEmpty> : slips?.length || waiting.length ? <ul className="divide-y divide-border">{waiting.map((run) => <li key={run.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 text-sm"><div><p className="font-medium">{payslipMonth(run.id.replace(/^pay-/, ""))}</p><p className="text-xs text-muted-foreground">Payroll is under review. Your payslip is not ready yet.</p></div><HrStatus status="review" /></li>)}{slips?.map((slip) => <li key={slip.month} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 text-sm"><div><p className="font-medium">{payslipMonth(slip.month)}</p><p className="text-xs text-muted-foreground">Net pay {hrMoney(slip.net)}</p></div><Button size="sm" variant="outline" onClick={() => setOpen(slip)}>View payslip</Button></li>)}</ul> : <HrEmpty>No payslips yet. They start from the first month HR locks.</HrEmpty>}
    </HrPanel>
    {open && <PayslipDialog slip={open} employee={employee} published onClose={() => setOpen(null)} />}
  </div>;
}
