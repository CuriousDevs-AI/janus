"use client";

import * as React from "react";
import { toast } from "sonner";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { exitChecklist, lifecycleEvent, lifecycleId, useHrLifecycleStore, type HrClearanceOwner, type HrExitRecord } from "@/lib/stores/hr-lifecycle-store";
import { actorDisplayName, canManageHr } from "@/lib/hr/people-access";
import { downloadHrCsv, HrEmpty, HrField, HrModal, HrPanel, HrStats, HrStatus, hrDate, hrInputClass, hrMoney, hrToday } from "@/components/hr-people/operations-ui";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { whenSaved } from "@/lib/stores/hr-server-sync";
import { leaveBalance, limitedTypes } from "@/lib/hr/leave";
import { downloadHrFile, payslipMonth } from "@/lib/hr/payroll";
import { useSettlement } from "@/lib/hr/payroll-api";
import type { HrDemoRole, HrEmployee } from "@/lib/types";
import { formatDateTime } from "@/lib/format";

const DAY = 86400000;
const at = (day: string) => new Date(`${day}T12:00:00`).getTime();
const ownerLabels: Record<HrClearanceOwner, string> = { manager: "Manager", hr: "HR", finance: "Finance", it: "IT", operations: "Operations", employee: "Employee" };
const dateTime = (value: string) => formatDateTime(value, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

/** Which exit tasks a preview role may tick off. HR and the owner can close any task. */
function canActOnTask(role: HrDemoRole, owner: HrClearanceOwner) {
  if (canManageHr(role)) return true;
  if (role === "reporting_manager") return owner === "manager" || owner === "operations";
  if (role === "payroll_admin") return owner === "finance";
  return false;
}

export function HrOffboardingView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees, updateEmployee } = useHrPeopleStore();
  const { exits, addExit, updateExit, updateExitTask } = useHrLifecycleStore();
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  const [starting, setStarting] = React.useState(false);
  const manager = canManageHr(role);
  const actorName = actorDisplayName(employees.find((item) => item.id === actorId)?.name);
  const visible = exits.filter((exit) => manager || role === "payroll_admin" || employees.find((item) => item.id === exit.employeeId)?.managerId === actorId);
  const selected = visible.find((exit) => exit.id === selectedId) ?? visible.find((exit) => !["completed", "cancelled"].includes(exit.status)) ?? visible[0];
  const open = visible.filter((exit) => !["completed", "cancelled"].includes(exit.status));
  const tasks = open.flatMap((exit) => exit.tasks);
  const nextDay = open.map((exit) => exit.lastWorkingDay).sort()[0];

  function finish(exit: HrExitRecord) {
    updateExit(exit.id, { status: "completed", events: [lifecycleEvent(actorName, "Exit completed. Employee record archived."), ...exit.events] });
    updateEmployee(exit.employeeId, { status: "archived" });
    toast.success("Exit completed and employee archived");
  }
  function cancel(exit: HrExitRecord) {
    updateExit(exit.id, { status: "cancelled", events: [lifecycleEvent(actorName, "Exit cancelled. Employee returned to active."), ...exit.events] });
    updateEmployee(exit.employeeId, { status: "active" });
    toast.success("Exit cancelled");
  }

  return <div className="space-y-5">
    <HrStats items={[{ label: "Open exits", value: open.length, hint: "Employees serving notice" }, { label: "Clearance tasks done", value: tasks.length ? `${Math.round((tasks.filter((task) => task.done).length / tasks.length) * 100)}%` : "—", hint: `${tasks.filter((task) => !task.done).length} still open` }, { label: "Next last working day", value: nextDay ? hrDate(nextDay) : "—", hint: nextDay ? "Earliest among open exits" : "No open exits" }, { label: "Completed", value: visible.filter((exit) => exit.status === "completed").length, hint: "Archived after exit" }]} />
    <div className="grid gap-4 xl:grid-cols-[320px_1fr]">
      <HrPanel title="Exit cases" actions={manager ? <Button size="sm" onClick={() => setStarting(true)}>Start exit</Button> : undefined}>
        {visible.length ? <ul className="divide-y divide-border">{visible.map((exit) => { const person = employees.find((item) => item.id === exit.employeeId); const done = exit.tasks.filter((task) => task.done).length; return <li key={exit.id}><button type="button" onClick={() => setSelectedId(exit.id)} aria-current={selected?.id === exit.id} className={`w-full px-5 py-3 text-left hover:bg-surface-2 ${selected?.id === exit.id ? "bg-surface-2" : ""}`}><div className="flex items-center justify-between gap-2"><span className="text-sm font-medium">{person?.name ?? exit.employeeId}</span><HrStatus status={exit.status} /></div><p className="mt-1 text-xs text-muted-foreground">Last day {hrDate(exit.lastWorkingDay)} · {done}/{exit.tasks.length} tasks</p></button></li>; })}</ul> : <HrEmpty>No exit cases{manager ? ". Use Start exit when someone resigns." : " are assigned to your role."}</HrEmpty>}
      </HrPanel>
      {selected ? <ExitDetail key={selected.id} exit={selected} role={role} actorName={actorName} manager={manager} onTask={(taskId, done, note) => updateExitTask(selected.id, taskId, done, note, actorName)} onFinish={() => finish(selected)} onCancel={() => cancel(selected)} onLastDay={(day) => updateExit(selected.id, { lastWorkingDay: day, events: [lifecycleEvent(actorName, `Last working day changed to ${hrDate(day)}.`), ...selected.events] })} /> : <HrPanel title="Exit case"><HrEmpty>Select an exit case to see its clearance checklist.</HrEmpty></HrPanel>}
    </div>
    {starting && <StartExitDialog onClose={() => setStarting(false)} onStart={(record) => { addExit(record); updateEmployee(record.employeeId, { status: "notice" }); setSelectedId(record.id); setStarting(false); toast.success("Exit started with the standard clearance checklist"); }} actorName={actorName} />}
  </div>;
}

function ExitDetail({ exit, role, actorName, manager, onTask, onFinish, onCancel, onLastDay }: { exit: HrExitRecord; role: HrDemoRole; actorName: string; manager: boolean; onTask: (taskId: string, done: boolean, note: string) => void; onFinish: () => void; onCancel: () => void; onLastDay: (day: string) => void }) {
  const employee = useHrPeopleStore((state) => state.employees.find((item) => item.id === exit.employeeId));
  const [notes, setNotes] = React.useState<Record<string, string>>({});
  const closed = ["completed", "cancelled"].includes(exit.status);
  const done = exit.tasks.filter((task) => task.done).length;
  const allDone = done === exit.tasks.length;
  return <HrPanel title={employee?.name ?? exit.employeeId} description={`${employee?.title ?? ""} · ${employee?.department ?? ""} · Requested ${hrDate(exit.requestedAt)}`} actions={<HrStatus status={exit.status} />}>
    <div className="space-y-5 p-5">
      <div className="grid gap-3 sm:grid-cols-2"><div className="border border-border p-3"><p className="text-[11px] text-muted-foreground">Reason</p><p className="mt-1 text-sm">{exit.reason || "Not recorded"}</p></div><div className="border border-border p-3"><p className="text-[11px] text-muted-foreground">Last working day</p>{manager && !closed ? <Input aria-label="Last working day" type="date" className="mt-1 h-8 rounded-none" min={exit.requestedAt} value={exit.lastWorkingDay} onChange={(event) => event.target.value && onLastDay(event.target.value)} /> : <p className="mt-1 text-sm">{hrDate(exit.lastWorkingDay)}</p>}</div></div>
      <div><div className="mb-2 flex items-center justify-between text-xs text-muted-foreground"><span>Clearance progress</span><span>{done} of {exit.tasks.length}</span></div><div className="h-2 bg-surface-2" role="progressbar" aria-valuemin={0} aria-valuemax={exit.tasks.length} aria-valuenow={done} aria-label="Clearance progress"><div className="h-2 bg-accent" style={{ width: `${(done / exit.tasks.length) * 100}%` }} /></div></div>
      <ul className="divide-y divide-border border border-border">{exit.tasks.map((task) => { const allowed = !closed && canActOnTask(role, task.owner); const note = notes[task.id] ?? task.note; return <li key={task.id} className="space-y-2 px-4 py-3">
        <label className="flex items-start gap-3 text-sm"><input type="checkbox" className="mt-1" checked={task.done} disabled={!allowed} onChange={(event) => onTask(task.id, event.target.checked, note)} /><span className="flex-1"><span className={task.done ? "text-muted-foreground line-through" : ""}>{task.title}</span><span className="ml-2 border border-border px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted-foreground">{ownerLabels[task.owner]}</span>{task.completedAt && <span className="mt-0.5 block text-xs text-muted-foreground">Done {dateTime(task.completedAt)}</span>}</span></label>
        {(allowed || task.note) && <Textarea aria-label={`Note for ${task.title}`} rows={1} disabled={!allowed} placeholder="Add a note for the record" value={note} onChange={(event) => setNotes({ ...notes, [task.id]: event.target.value })} onBlur={() => notes[task.id] !== undefined && notes[task.id] !== task.note && onTask(task.id, task.done, notes[task.id])} className="ml-7 min-h-9 w-[calc(100%-1.75rem)] rounded-none text-xs" />}
        {!allowed && !closed && <p className="ml-7 text-[11px] text-muted-foreground">Only {ownerLabels[task.owner]} or HR can update this task.</p>}
      </li>; })}</ul>
      {manager && !closed && <div className="flex flex-wrap justify-end gap-2"><Button variant="outline" onClick={onCancel}>Cancel exit</Button><Button onClick={onFinish} disabled={!allDone}>{allDone ? "Complete exit and archive" : "Finish all tasks to complete"}</Button></div>}
      {manager && !closed && employee && <FnfSettlement employee={employee} exit={exit} />}
      {manager && <ExitInterviewPanel exitId={exit.id} />}
      <div><h3 className="mb-2 text-sm font-semibold">Activity</h3><ol className="divide-y divide-border border border-border text-sm">{exit.events.map((event) => <li key={event.id} className="px-4 py-2"><p>{event.text}</p><p className="text-xs text-muted-foreground">{event.actor} · {dateTime(event.at)}</p></li>)}{!exit.events.length && <li className="px-4 py-3 text-xs text-muted-foreground">No activity yet.</li>}</ol><p className="mt-2 text-[11px] text-muted-foreground">Acting as {actorName}.</p></div>
    </div>
  </HrPanel>;
}

function StartExitDialog({ onClose, onStart, actorName }: { onClose: () => void; onStart: (record: HrExitRecord) => void; actorName: string }) {
  const { employees } = useHrPeopleStore();
  const exits = useHrLifecycleStore((state) => state.exits);
  const eligible = employees.filter((item) => item.status !== "archived" && item.status !== "notice" && !exits.some((exit) => exit.employeeId === item.id && !["completed", "cancelled"].includes(exit.status)));
  const [employeeId, setEmployeeId] = React.useState(eligible[0]?.id ?? "");
  const [lastDay, setLastDay] = React.useState("");
  const [reason, setReason] = React.useState("");
  const error = !employeeId ? "Choose an employee." : !lastDay ? "Choose the last working day." : lastDay < hrToday() ? "The last working day cannot be in the past." : "";
  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (error) return;
    onStart({ id: `exit-${lifecycleId()}`, employeeId, requestedAt: hrToday(), lastWorkingDay: lastDay, reason: reason.trim(), status: "requested", tasks: exitChecklist(), events: [lifecycleEvent(actorName, "Exit started with the standard clearance checklist.")] });
  }
  return <HrModal open onOpenChange={(value) => !value && onClose()} title="Start an exit" description="Creates the clearance checklist and moves the employee to notice period.">
    {eligible.length ? <form onSubmit={submit} className="space-y-4">
      <HrField label="Employee"><select className={hrInputClass} value={employeeId} onChange={(event) => setEmployeeId(event.target.value)}>{eligible.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.title}</option>)}</select></HrField>
      <HrField label="Last working day"><Input type="date" min={hrToday()} value={lastDay} onChange={(event) => setLastDay(event.target.value)} className="rounded-none" /></HrField>
      <HrField label="Reason · optional"><Textarea value={reason} maxLength={300} onChange={(event) => setReason(event.target.value)} className="rounded-none" /></HrField>
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={Boolean(error)} title={error || undefined}>Start exit</Button></div>
    </form> : <HrEmpty>Every active employee already has an exit in progress.</HrEmpty>}
  </HrModal>;
}

const NOTICE_DAYS = 30;

function FnfSettlement({ employee, exit }: { employee: HrEmployee; exit: HrExitRecord }) {
  const { leaveRequests } = useHrPeopleStore();
  const { settings, leaveAdjustments } = useHrOperationsStore();
  const lwd = exit.lastWorkingDay;
  const { data: pay, error, loading } = useSettlement(employee.id, lwd);
  const balances = limitedTypes(settings).map((type) => ({ type, left: Math.max(0, leaveBalance(leaveRequests, employee.id, type.id, settings, lwd, undefined, leaveAdjustments, employee.joiningDate).remaining) }));
  const earned = balances.filter(({ type }) => /earned|privilege|annual/i.test(`${type.id} ${type.name}`)).reduce((sum, item) => sum + item.left, 0);
  const [encash, setEncash] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState(String(NOTICE_DAYS));
  const [bonus, setBonus] = React.useState("0");

  const line = pay && !pay.paidInPayroll ? pay.line : null;
  const encashDays = Math.max(0, Number(encash ?? earned) || 0);
  const leaveEncashment = Math.round((employee.salaryMonthly * encashDays) / 30);
  const tenureYears = (at(lwd) - at(employee.joiningDate)) / (365.25 * DAY);
  const gratuity = tenureYears >= 5 ? Math.round((15 / 26) * (employee.salaryMonthly / 2) * Math.round(tenureYears)) : 0;
  const served = Math.max(0, Math.round((at(lwd) - at(exit.requestedAt.slice(0, 10))) / DAY));
  const noticeShort = Math.max(0, (Number(notice) || 0) - served);
  const noticeRecovery = Math.round((employee.salaryMonthly * noticeShort) / 30);

  const payable: [string, number][] = [
    ...(line ? [[`Salary for ${line.paidDays} of ${line.totalDays} days${line.unpaidDays ? ` (${line.unpaidDays} without pay)` : ""}`, line.gross] as [string, number]] : []),
    [`Leave encashment (${encashDays} days)`, leaveEncashment],
    ...(Number(bonus) > 0 ? [["Bonus", Number(bonus)] as [string, number]] : []),
    ...(gratuity ? [[`Gratuity (${Math.round(tenureYears)} years)`, gratuity] as [string, number]] : []),
    ...(pay?.claimsApproved ? [["Approved expense claims", pay.claimsApproved] as [string, number]] : []),
  ];
  const deductions: [string, number][] = [
    ...(line ? ([["Provident fund", line.pf], ["ESI", line.esi], ["Professional tax", line.pt], ["TDS on salary", line.tds ?? 0]] as [string, number][]).filter(([, amount]) => amount > 0) : []),
    [noticeShort ? `Notice period (${noticeShort} days short)` : "Notice period", noticeRecovery],
    ...(pay?.loanOutstanding ? [["Loans still owed", pay.loanOutstanding] as [string, number]] : []),
  ];
  const sum = (rows: [string, number][]) => rows.reduce((total, [, amount]) => total + amount, 0);
  const net = sum(payable) - sum(deductions);
  const notes = [
    pay?.paidInPayroll ? `Salary for ${payslipMonth(pay.month)} is already in a locked payroll, so it is not counted again here.` : pay ? `Salary is what payroll works out for ${payslipMonth(pay.month)} up to the last working day. If you lock that month's payroll it pays the salary, claims and loan instalment, and they leave this statement.` : "",
    "TDS on leave encashment, gratuity and bonus is not worked out here. Check it with your accountant.",
    line && line.tds === null ? "Old tax regime: TDS on the salary is left to your accountant too." : "",
  ].filter(Boolean);

  function download() {
    const row = ([label, amount]: [string, number]) => `  ${label.padEnd(44)}${hrMoney(amount)}`;
    downloadHrFile(`fnf-${employee.id}-${lwd}.txt`, [
      "FULL & FINAL SETTLEMENT STATEMENT", "", `Employee: ${employee.name} (${employee.id.toUpperCase()})`, `Designation: ${employee.title} · ${employee.department}`, `Date of joining: ${hrDate(employee.joiningDate)}`, `Last working day: ${hrDate(lwd)}`, `Service: ${tenureYears.toFixed(1)} years`, "",
      "PAYABLE", ...payable.map(row), row(["Total payable", sum(payable)]), "", "DEDUCTIONS", ...deductions.map(row), row(["Total deductions", sum(deductions)]), "", row([net < 0 ? "TO RECOVER FROM THE EMPLOYEE" : "NET SETTLEMENT", Math.abs(net)]), "", ...notes, "", `Generated on ${hrDate(hrToday())}. Provisional until your company approves it.`,
    ].join("\n"));
    toast.success("F&F statement downloaded");
  }

  const box = (title: string, rows: [string, number][], total: string) => <div className="border border-border">
    <div className="bg-surface-2 px-4 py-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</div>
    <div className="divide-y divide-border">{rows.map(([label, amount]) => <FnfRow key={label} label={label} amount={amount} />)}<div className="flex items-center justify-between bg-surface-2 px-4 py-2 text-sm font-semibold"><span>{total}</span><span>{hrMoney(sum(rows))}</span></div></div>
  </div>;
  return <div className="space-y-3">
    <h3 className="text-sm font-semibold">Full & Final Settlement</h3>
    <p className="text-xs text-muted-foreground">Worked out from payroll, attendance, leave, loans and claims as they stand now.</p>
    <div className="grid gap-4 sm:grid-cols-3">
      <HrField label="Leave days to encash"><Input type="number" min={0} max={365} step={0.5} className="rounded-none" value={encash ?? String(earned)} onChange={(event) => setEncash(event.target.value)} /></HrField>
      <HrField label="Notice period (days)"><Input type="number" min={0} max={365} className="rounded-none" value={notice} onChange={(event) => setNotice(event.target.value)} /></HrField>
      <HrField label="Bonus to pay (₹)"><Input type="number" min={0} className="rounded-none" value={bonus} onChange={(event) => setBonus(event.target.value)} /></HrField>
    </div>
    <p className="text-xs text-muted-foreground">Leave left on the last working day: {balances.map(({ type, left }) => `${type.name} ${left}`).join(" · ") || "none"}. {served} days from the resignation to the last working day.</p>
    {loading ? <p role="status" className="text-sm text-muted-foreground">Working out the final month…</p> : error || !pay ? <p role="alert" className="text-sm text-danger">{error || "The final month could not be worked out."}</p> : <>
      <div className="grid gap-4 lg:grid-cols-2">{box("Payable", payable, "Total payable")}{box("Deductions", deductions, "Total deductions")}</div>
      <div className="flex items-center justify-between border-2 border-accent bg-accent-muted px-4 py-3"><span className="text-sm font-semibold">{net < 0 ? "To recover from the employee" : "Net F&F Amount"}</span><span className="text-lg font-bold">{hrMoney(Math.abs(net))}</span></div>
      <ul className="space-y-1 text-xs text-muted-foreground">{notes.map((text) => <li key={text}>{text}</li>)}<li>{tenureYears >= 5 ? "Gratuity is 15 days of basic pay (half the salary) for each year of service, on 26 working days a month." : "Gratuity starts after 5 years of service."}</li></ul>
      <div className="flex justify-end"><Button size="sm" variant="outline" onClick={download}><Download className="mr-1 size-3.5" />Download F&F statement</Button></div>
    </>}
  </div>;
}

function FnfRow({ label, amount }: { label: string; amount: number }) {
  return <div className="flex items-center justify-between px-4 py-2 text-sm"><span className="text-muted-foreground">{label}</span><span className="font-medium">{amount > 0 ? hrMoney(amount) : "₹0"}</span></div>;
}

const exitReasons = ["Better opportunity", "Compensation", "Work-life balance", "Management", "Relocation", "Personal reasons", "Career growth", "Higher education", "Health", "Other"] as const;

function ExitInterviewPanel({ exitId }: { exitId: string }) {
  const existing = useHrLifecycleStore((state) => state.exitInterviews[exitId]);
  const setExitInterview = useHrLifecycleStore((state) => state.setExitInterview);
  const [reason, setReason] = React.useState(existing?.reason ?? "");
  const [enjoyed, setEnjoyed] = React.useState(existing?.enjoyed ?? "");
  const [improve, setImprove] = React.useState(existing?.improve ?? "");
  const [wouldReturn, setWouldReturn] = React.useState<"yes" | "no" | "maybe">(existing?.wouldReturn ?? "maybe");
  const [rating, setRating] = React.useState(existing?.rating ?? 3);
  const [feedback, setFeedback] = React.useState(existing?.feedback ?? "");
  const saved = Boolean(existing);

  function save() {
    setExitInterview(exitId, { reason, enjoyed: enjoyed.trim(), improve: improve.trim(), wouldReturn, rating, feedback: feedback.trim(), savedAt: new Date().toISOString() });
    void whenSaved("exit_interview", exitId, () => toast.success("Exit interview saved"));
  }

  return <div className="space-y-3">
    <h3 className="text-sm font-semibold">Exit Interview</h3>
    <p className="text-xs text-muted-foreground">{saved ? "Saved. Only HR can read these answers." : "Capture feedback before the employee leaves."}</p>
    <div className="grid gap-4 border border-border p-4">
      <HrField label="Primary reason for leaving">
        <select className={hrInputClass} value={reason} disabled={saved} onChange={(e) => setReason(e.target.value)}>
          <option value="">Choose…</option>
          {exitReasons.map((r) => <option key={r} value={r}>{r}</option>)}
        </select>
      </HrField>
      <HrField label="What did you enjoy most about working here?">
        <Textarea maxLength={500} disabled={saved} value={enjoyed} onChange={(e) => setEnjoyed(e.target.value)} className="rounded-none" placeholder="Team, culture, projects, learning…" />
      </HrField>
      <HrField label="What could we improve?">
        <Textarea maxLength={500} disabled={saved} value={improve} onChange={(e) => setImprove(e.target.value)} className="rounded-none" placeholder="Processes, communication, benefits…" />
      </HrField>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Would you consider returning?">
          <select className={hrInputClass} value={wouldReturn} disabled={saved} onChange={(e) => setWouldReturn(e.target.value as "yes" | "no" | "maybe")}>
            <option value="yes">Yes</option><option value="maybe">Maybe</option><option value="no">No</option>
          </select>
        </HrField>
        <HrField label={`Overall experience: ${rating}/5`}>
          <div className="flex gap-1 py-1">{[1, 2, 3, 4, 5].map((star) => <button key={star} type="button" disabled={saved} onClick={() => setRating(star)} className={`size-8 border text-sm font-semibold ${star <= rating ? "border-accent bg-accent text-white" : "border-border text-muted-foreground"}`}>{star}</button>)}</div>
        </HrField>
      </div>
      <HrField label="Additional feedback (optional)">
        <Textarea maxLength={500} disabled={saved} value={feedback} onChange={(e) => setFeedback(e.target.value)} className="rounded-none" />
      </HrField>
      {!saved && <div className="flex justify-end"><Button size="sm" onClick={save} disabled={!reason}>Save interview</Button></div>}
    </div>
  </div>;
}
