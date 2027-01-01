"use client";
import * as React from "react";
import { toast } from "sonner";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { whenSaved } from "@/lib/stores/hr-server-sync";
import { payslipMonth } from "@/lib/hr/payroll";
import { canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrField, HrModal, HrPanel, HrSample, HrStats, HrStatus, HrTable, hrCell, hrDate, hrInputClass, hrMoney, hrToday } from "@/components/hr-people/operations-ui";
import type { HrDemoRole, HrLoan } from "@/lib/types";

const typeLabels: Record<HrLoan["type"], string> = { salary_advance: "Salary Advance", festival_advance: "Festival Advance", emergency_loan: "Emergency Loan", personal_loan: "Personal Loan" };
const loanTypes = Object.keys(typeLabels) as HrLoan["type"][];

function seedLoans(): HrLoan[] {
  return [
    { id: "loan-001", employeeId: "emp-004", employeeName: "Riya Kapoor", type: "salary_advance", amount: 52000, reason: "Urgent family medical expense", repaymentMonths: 2, status: "repaying", approvedBy: "emp-002", approvedAt: "2026-09-20", monthlyEmi: 26000, totalRepaid: 26000, requestedAt: "2026-09-18" },
    { id: "loan-002", employeeId: "emp-005", employeeName: "Neha Verma", type: "festival_advance", amount: 20000, reason: "Diwali expenses", repaymentMonths: 4, status: "disbursed", approvedBy: "emp-002", approvedAt: "2026-10-10", monthlyEmi: 5000, totalRepaid: 0, requestedAt: "2026-10-08" },
    { id: "loan-003", employeeId: "emp-003", employeeName: "Arjun Mehta", type: "personal_loan", amount: 200000, reason: "Home renovation", repaymentMonths: 12, status: "pending", approvedBy: null, approvedAt: null, monthlyEmi: 16667, totalRepaid: 0, requestedAt: "2026-11-15" },
  ];
}

/** Payroll takes the first instalment from the month after the loan was given. */
function nextEmi(loan: HrLoan): string {
  const [year, month] = (loan.approvedAt ?? hrToday()).split("-").map(Number);
  const first = month === 12 ? `${year + 1}-01` : `${year}-${String(month + 1).padStart(2, "0")}`;
  const now = hrToday().slice(0, 7);
  return payslipMonth(first > now ? first : now);
}

export function HrLoansView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees } = useHrPeopleStore();
  const { loans: saved, put, log } = useHrOperationsStore();
  const sample = !saved.length;
  const loans = sample ? seedLoans() : saved;
  const [requesting, setRequesting] = React.useState(false);
  const [rejecting, setRejecting] = React.useState<HrLoan | null>(null);
  const [schedule, setSchedule] = React.useState<HrLoan | null>(null);
  const isHr = canManageHr(role);
  const actor = employees.find((item) => item.id === actorId);

  function decide(loan: HrLoan, change: Partial<HrLoan>, action: string, reason: string, done: string) {
    put("loans", { ...loan, ...change });
    void whenSaved("loan", loan.id, () => { log({ recordId: loan.id, actorId, action, reason }); toast.success(done); });
  }
  const approve = (loan: HrLoan) => decide(loan, { status: "disbursed", approvedBy: actorId, approvedAt: hrToday() }, "approved", `${typeLabels[loan.type]} of ${hrMoney(loan.amount)}`, `${typeLabels[loan.type]} for ${loan.employeeName} approved. Pay it out now: its instalments start with ${nextEmi({ ...loan, approvedAt: hrToday() })}.`);
  function reject(loan: HrLoan, reason: string) {
    decide(loan, { status: "rejected", rejectedReason: reason }, "rejected", reason, "Request rejected.");
    setRejecting(null);
  }
  function addLoan(loan: HrLoan) {
    put("loans", loan);
    setRequesting(false);
    void whenSaved("loan", loan.id, () => toast.success("Loan request submitted. HR will review it."));
  }
  const dialogs = <>
    {requesting && actor && <RequestDialog actor={actor} loans={saved} onClose={() => setRequesting(false)} onSubmit={addLoan} />}
    {rejecting && <RejectDialog loan={rejecting} onClose={() => setRejecting(null)} onSubmit={reject} />}
    {schedule && <ScheduleDialog loan={schedule} onClose={() => setSchedule(null)} />}
  </>;
  const request = actor ? <Button size="sm" onClick={() => setRequesting(true)}><Plus className="mr-1 size-3.5" />Request loan</Button> : undefined;

  /* ---------- Employee view ---------- */
  if (!isHr) {
    const active = sample ? loans.slice(0, 1) : loans.filter((item) => item.employeeId === actorId);
    return <div className="space-y-5">
      {sample && <HrSample>This is how a loan looks here. You have no loans; your own requests replace it.</HrSample>}
      <HrPanel title="My Loans & Advances" description="Interest-free loans deducted as EMIs from your payslip." actions={request}>
        {active.length ? <HrTable headings={["Type", "Amount", "Outstanding", "Monthly EMI", "Next deduction", "Status"]}>{active.map((loan) => <tr key={loan.id}>
          <td className={`${hrCell} font-medium`}>{typeLabels[loan.type]}</td>
          <td className={hrCell}>{hrMoney(loan.amount)}</td>
          <td className={hrCell}>{hrMoney(loan.amount - loan.totalRepaid)}</td>
          <td className={hrCell}>{hrMoney(loan.monthlyEmi)}</td>
          <td className={hrCell}>{["repaying", "disbursed"].includes(loan.status) ? `${nextEmi(loan)} payslip` : "—"}</td>
          <td className={hrCell}><div className="flex items-center gap-2"><HrStatus status={loan.status} />{loan.rejectedReason && <span className="text-xs text-muted-foreground">{loan.rejectedReason}</span>}{["repaying", "disbursed"].includes(loan.status) && <Button size="sm" variant="ghost" onClick={() => setSchedule(loan)}>Schedule</Button>}</div></td>
        </tr>)}</HrTable> : <HrEmpty>{actor ? "No loans yet. Use Request loan to apply for one." : "This account is not linked to an employee record."}</HrEmpty>}
      </HrPanel>
      <p className="text-xs text-muted-foreground">Payroll takes one instalment a month, from the month after the loan is given.</p>
      {dialogs}
    </div>;
  }

  /* ---------- HR / Manager view ---------- */
  const pending = loans.filter((item) => item.status === "pending");
  const activeLoansList = loans.filter((item) => ["approved", "disbursed", "repaying"].includes(item.status));
  const totalDisbursed = loans.filter((item) => item.status !== "pending" && item.status !== "rejected").reduce((sum, item) => sum + item.amount, 0);
  const totalOutstanding = activeLoansList.reduce((sum, item) => sum + (item.amount - item.totalRepaid), 0);

  return <div className="space-y-5">
    {sample && <HrSample>These loans are made up, to show how the page looks. Your people&apos;s requests replace them.</HrSample>}
    <HrStats items={[{ label: "Total disbursed", value: hrMoney(totalDisbursed), hint: "All time" }, { label: "Outstanding", value: hrMoney(totalOutstanding), hint: "Active loans" }, { label: "Active loans", value: activeLoansList.length, hint: "Approved / disbursed / repaying" }, { label: "Pending requests", value: pending.length, hint: "Awaiting approval" }]} />

    {pending.length > 0 && <HrPanel title="Approval queue" description="Pending loan and advance requests.">
      <HrTable headings={["Employee", "Type", "Amount", "Repayment", "Reason", "Actions"]}>{pending.map((loan) => <tr key={loan.id}>
        <td className={`${hrCell} font-medium`}>{loan.employeeName}</td>
        <td className={hrCell}>{typeLabels[loan.type]}</td>
        <td className={hrCell}>{hrMoney(loan.amount)}</td>
        <td className={hrCell}>{loan.repaymentMonths} months ({hrMoney(loan.monthlyEmi)}/mo)</td>
        <td className={`${hrCell} max-w-[200px] truncate`}>{loan.reason}</td>
        <td className={hrCell}>{sample ? "—" : loan.employeeId === actorId && role !== "owner" ? <span className="text-xs text-muted-foreground">Another HR admin decides yours</span> : <div className="flex gap-1"><Button size="sm" onClick={() => approve(loan)}>Approve</Button><Button size="sm" variant="outline" onClick={() => setRejecting(loan)}>Reject</Button></div>}</td>
      </tr>)}</HrTable>
    </HrPanel>}

    <HrPanel title="All loans" description="Every loan and salary advance across the organisation." actions={request}>
      {loans.length ? <HrTable headings={["Employee", "Type", "Principal", "Outstanding", "EMI", "Status", "Requested"]}>{loans.map((loan) => <tr key={loan.id}>
        <td className={`${hrCell} font-medium`}>{loan.employeeName}</td>
        <td className={hrCell}>{typeLabels[loan.type]}</td>
        <td className={hrCell}>{hrMoney(loan.amount)}</td>
        <td className={hrCell}>{hrMoney(loan.amount - loan.totalRepaid)}</td>
        <td className={hrCell}>{hrMoney(loan.monthlyEmi)}</td>
        <td className={hrCell}><div className="flex items-center gap-2"><HrStatus status={loan.status} />{["repaying", "disbursed"].includes(loan.status) && <Button size="sm" variant="ghost" onClick={() => setSchedule(loan)}>Schedule</Button>}</div></td>
        <td className={hrCell}>{hrDate(loan.requestedAt)}</td>
      </tr>)}</HrTable> : <HrEmpty>No loan records yet.</HrEmpty>}
    </HrPanel>
    <p className="text-xs text-muted-foreground">Payroll takes one instalment a month, from the month after the loan is given, and adds it to what is repaid when the month is locked. Approving records that you pay the money out; nothing is transferred from here.</p>
    {dialogs}
  </div>;
}

/* ---------- Request dialog ---------- */
function RequestDialog({ actor, loans, onClose, onSubmit }: { actor: { id: string; name: string; salaryMonthly: number }; loans: HrLoan[]; onClose: () => void; onSubmit: (loan: HrLoan) => void }) {
  const [type, setType] = React.useState<HrLoan["type"]>("salary_advance");
  const [amount, setAmount] = React.useState("");
  const [reason, setReason] = React.useState("");
  const [months, setMonths] = React.useState("3");
  const value = Number(amount);
  const repay = Math.max(1, Math.min(24, Math.round(Number(months))));
  const salary = actor.salaryMonthly;
  const maxMap: Record<HrLoan["type"], number> = { salary_advance: salary, festival_advance: 25000, emergency_loan: salary * 3, personal_loan: salary * 6 };
  const max = maxMap[type];
  const hasActive = loans.some((item) => item.employeeId === actor.id && item.type === type && !["closed", "rejected"].includes(item.status));
  const error = hasActive ? `You already have an active ${typeLabels[type]}.` : !amount || !Number.isFinite(value) || value <= 0 ? "Enter a valid amount." : value > max ? `Maximum for ${typeLabels[type]} is ${hrMoney(max)}.` : reason.trim().length < 5 ? "Provide a reason (at least 5 characters)." : "";
  const showError = Boolean(error) && (amount !== "" || reason !== "");
  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (error) return;
    const emi = Math.ceil(value / repay);
    onSubmit({ id: `loan-${crypto.randomUUID()}`, employeeId: actor.id, employeeName: actor.name, type, amount: value, reason: reason.trim(), repaymentMonths: repay, status: "pending", approvedBy: null, approvedAt: null, monthlyEmi: emi, totalRepaid: 0, requestedAt: hrToday() });
  }
  return <HrModal open onOpenChange={(open) => !open && onClose()} title="Request a loan or advance" description={`Maximum depends on your salary and loan type. Interest-free.`}>
    <form className="space-y-4" onSubmit={submit}>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Loan type"><select className={hrInputClass} value={type} onChange={(event) => setType(event.target.value as HrLoan["type"])}>{loanTypes.map((item) => <option key={item} value={item}>{typeLabels[item]}</option>)}</select></HrField>
        <HrField label={`Amount (max ${hrMoney(max)})`}><Input type="number" min={1} max={max} step={1} value={amount} onChange={(event) => setAmount(event.target.value)} className="rounded-none" /></HrField>
      </div>
      <HrField label="Repayment months (1-24)"><Input type="number" min={1} max={24} step={1} value={months} onChange={(event) => setMonths(event.target.value)} className="rounded-none" /></HrField>
      <HrField label="Reason"><Textarea required maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} className="rounded-none" placeholder="e.g. Medical emergency for a family member" /></HrField>
      {showError && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={Boolean(error)}>Submit</Button></div>
    </form>
  </HrModal>;
}

/* ---------- Reject dialog ---------- */
function RejectDialog({ loan, onClose, onSubmit }: { loan: HrLoan; onClose: () => void; onSubmit: (loan: HrLoan, reason: string) => void }) {
  const [reason, setReason] = React.useState("");
  return <HrModal open onOpenChange={(open) => !open && onClose()} title={`Reject ${loan.employeeName}'s request`} description={`${typeLabels[loan.type]} · ${hrMoney(loan.amount)}`}>
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (reason.trim().length >= 5) onSubmit(loan, reason.trim()); }}>
      <Textarea aria-label="Reason for rejection" required maxLength={300} value={reason} onChange={(event) => setReason(event.target.value)} className="rounded-none" placeholder="Reason visible to the employee" />
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={reason.trim().length < 5}>Reject</Button></div>
    </form>
  </HrModal>;
}

/* ---------- Repayment schedule dialog ---------- */
function ScheduleDialog({ loan, onClose }: { loan: HrLoan; onClose: () => void }) {
  const outstanding = loan.amount - loan.totalRepaid;
  const monthsPaid = loan.status === "closed" ? loan.repaymentMonths : loan.monthlyEmi > 0 ? Math.floor(loan.totalRepaid / loan.monthlyEmi) : 0;
  const rows: { month: number; emi: number; balance: number }[] = [];
  let balance = loan.amount;
  for (let i = 1; i <= loan.repaymentMonths; i++) {
    const emi = i === loan.repaymentMonths ? balance : Math.min(balance, loan.monthlyEmi);
    balance = Math.max(0, balance - emi);
    rows.push({ month: i, emi, balance });
  }
  return <HrModal open onOpenChange={(open) => !open && onClose()} title="Repayment schedule" description={`${typeLabels[loan.type]} · ${hrMoney(loan.amount)} over ${loan.repaymentMonths} months`}>
    <div className="space-y-3">
      <div className="flex flex-wrap gap-4 text-sm"><span>Outstanding: <strong>{hrMoney(outstanding)}</strong></span><span>Months paid: <strong>{monthsPaid}</strong></span></div>
      <HrTable headings={["Month", "EMI", "Cumulative paid", "Balance"]}>{rows.map((row) => <tr key={row.month} className={row.month <= monthsPaid ? "bg-surface-2" : undefined}>
        <td className={hrCell}>{row.month}{row.month <= monthsPaid ? " (paid)" : ""}</td>
        <td className={hrCell}>{hrMoney(row.emi)}</td>
        <td className={hrCell}>{hrMoney(loan.amount - row.balance)}</td>
        <td className={hrCell}>{hrMoney(row.balance)}</td>
      </tr>)}</HrTable>
      <p className="text-xs text-muted-foreground">Interest-free. EMIs are deducted from monthly payslips.</p>
    </div>
  </HrModal>;
}
