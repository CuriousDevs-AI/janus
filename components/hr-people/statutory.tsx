"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { message } from "@/lib/api/client";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { downloadHrFile, monthsOver } from "@/lib/hr/payroll";
import { recordFiling, removeFiling, useStatutoryMonth, type StatutoryFiling } from "@/lib/hr/payroll-api";
import { ecrText, esiRows as esiSheet } from "@/lib/hr/statutory-files";
import { canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrField, HrModal, HrPanel, HrStats, HrStatus, HrTable, hrCell, hrInputClass, hrMoney, hrDate, hrToday, downloadHrCsv } from "@/components/hr-people/operations-ui";
import type { HrDemoRole } from "@/lib/types";
import { formatDate } from "@/lib/format";

const tabs = ["pf", "esi", "pt", "tds"] as const;
type Tab = (typeof tabs)[number];
const tabLabels: Record<Tab, string> = { pf: "Provident Fund", esi: "ESI", pt: "Professional Tax", tds: "TDS" };
const quarterNames = ["Q1 (Apr–Jun)", "Q2 (Jul–Sep)", "Q3 (Oct–Dec)", "Q4 (Jan–Mar)"];
const monthLabel = (key: string) => formatDate(`${key}-01`, { month: "long", year: "numeric" });
const names = (people: { name: string }[]) => people.length > 4 ? `${people.slice(0, 4).map((item) => item.name).join(", ")} and ${people.length - 4} more` : people.map((item) => item.name).join(", ");
const missing = <span className="font-sans text-warning">Not on file</span>;

/** What each month's payroll owes the government, from the same payslips as the Payroll page, and the company's filing register. */
export function HrStatutoryView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const payrollRuns = useHrPeopleStore((state) => state.payrollRuns);
  const log = useHrOperationsStore((state) => state.log);
  const [tab, setTab] = React.useState<Tab>("pf");
  const over = monthsOver(12);
  const months = [...new Set([...over, ...payrollRuns.map((item) => item.id.replace(/^pay-/, ""))])].sort().reverse();
  const [month, setMonth] = React.useState(over[0]);
  const { data, error, loading, reload } = useStatutoryMonth(month);
  const [filing, setFiling] = React.useState<StatutoryFiling | null>(null);
  const [undo, setUndo] = React.useState<StatutoryFiling | null>(null);
  const manager = canManageHr(role);
  const picker = <div className="w-48"><select aria-label="Payroll month" className={hrInputClass} value={month} onChange={(event) => setMonth(event.target.value)}>{months.map((item) => <option key={item} value={item}>{monthLabel(item)}</option>)}</select></div>;
  if (!data) return <HrPanel title="PF, ESI, professional tax and TDS" actions={picker}><HrEmpty>{loading ? "Reading the month's payroll…" : <>{error} <button type="button" className="text-accent underline" onClick={reload}>Try again</button></>}</HrEmpty></HrPanel>;

  const { lines, pfTotal, filings, quarters } = data;
  const locked = data.status === "locked";
  const sum = (pick: (line: (typeof lines)[number]) => number) => lines.reduce((total, line) => total + pick(line), 0);
  const pfRows = lines.filter((line) => line.pf);
  const pfDue = pfTotal.employee + pfTotal.employer + pfTotal.eps + pfTotal.edli + pfTotal.admin;
  const esiRows = lines.filter((line) => line.esi > 0);
  const esiEmployee = sum((line) => line.esi), esiEmployer = sum((line) => line.esiEmployer);
  const ptTotal = sum((line) => line.pt);
  const tdsMonth = sum((line) => line.tds ?? 0);
  const noUan = pfRows.filter((line) => !line.uan), noIp = esiRows.filter((line) => !line.esiNumber), noPan = lines.filter((line) => !line.pan);
  const noRule = [...new Set(lines.filter((line) => !line.ptState).map((line) => line.branch || "No branch"))];
  const done = filings.filter((item) => item.status === "filed").length, late = filings.filter((item) => item.status === "overdue").length;
  const wait = locked ? undefined : "Lock this month's payroll first, so the return matches the payslips";

  function exportEcr() {
    downloadHrFile(`ecr-${month}.txt`, ecrText(lines));
    log({ recordId: `pay-${month}`, actorId, action: "exported_ecr", reason: "" });
    if (noUan.length) toast.warning(`Left out, with no UAN: ${names(noUan)}`);
  }
  function exportEsi() {
    downloadHrCsv(`esi-return-${month}.csv`, esiSheet(lines));
    log({ recordId: `pay-${month}`, actorId, action: "exported_esi_return", reason: "" });
    if (noIp.length) toast.warning(`Left out, with no ESI insurance number: ${names(noIp)}`);
  }

  return <div className="space-y-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p className="text-sm text-muted-foreground">{locked ? "From the payslips locked for this month." : <>Payroll for this month is not locked, so these figures can still change. <Link href="/workspace/hr-people?view=payroll" className="text-accent hover:underline">Open Payroll</Link></>}</p>
      {picker}
    </div>
    <HrStats items={[
      { label: "PF liability", value: hrMoney(pfDue), hint: `${pfRows.length} ${pfRows.length === 1 ? "employee" : "employees"} · ${monthLabel(month)}` },
      { label: "ESI liability", value: hrMoney(esiEmployee + esiEmployer), hint: `${esiRows.length} eligible (salary up to ${hrMoney(21000)})` },
      { label: "TDS this month", value: hrMoney(tdsMonth), hint: "Deducted from salaries" },
      { label: "Filings recorded", value: filings.length ? `${done} of ${filings.length}` : "—", hint: late ? `${late} overdue` : filings.length ? "None overdue" : "Nothing due for this month" },
    ]} />

    <HrPanel title="Filing calendar" description={`Standard due dates for ${monthLabel(month)}; confirm them with your accountant. Record each one after you file it on the government portal. The Portfolio's compliance calendar shows the same records.`}>
      {filings.length ? <div className="divide-y divide-border">{filings.map((item) => <div key={item.key} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-sm">
        <div className="min-w-0"><p className="font-medium">{item.label} · {hrMoney(item.amount)}</p><p className="text-xs text-muted-foreground">{item.filedOn ? [`Filed ${hrDate(item.filedOn)}${item.filedBy ? ` by ${item.filedBy}` : ""}`, item.paid !== null && `paid ${hrMoney(item.paid)}`, item.acknowledgement && `ref. ${item.acknowledgement}`].filter(Boolean).join(" · ") : `Due ${hrDate(item.dueOn)}`}</p></div>
        <div className="flex items-center gap-2"><HrStatus status={item.status} />{manager && (item.status === "filed" ? <Button size="sm" variant="ghost" onClick={() => setUndo(item)}>Undo</Button> : <Button size="sm" variant="outline" onClick={() => setFiling(item)}>Record filing</Button>)}</div>
      </div>)}</div> : <HrEmpty>This month&apos;s payroll has no PF, ESI, professional tax or TDS to file.</HrEmpty>}
    </HrPanel>

    <div className="flex gap-1 overflow-x-auto border-b border-border">{tabs.map((t) => <button key={t} type="button" onClick={() => setTab(t)} className={`whitespace-nowrap px-4 py-2.5 text-sm font-medium ${tab === t ? "border-b-2 border-accent text-foreground" : "text-muted-foreground hover:text-foreground"}`}>{tabLabels[t]}</button>)}</div>

    {tab === "pf" && <HrPanel title="Provident Fund" description="On basic pay up to ₹15,000 a month. Employee 12%. Employer 12%, of which 8.33% goes to the pension scheme (EPS), plus EDLI 0.5% and admin 0.5% (at least ₹500 for the company)." actions={manager ? <Button size="sm" variant="outline" disabled={!locked || pfRows.length === noUan.length} title={wait} onClick={exportEcr}><Download className="mr-1 size-3.5" />ECR file</Button> : undefined}>
      {pfRows.length ? <HrTable headings={["Employee", "UAN", "PF wages", "EE PF (12%)", "ER PF (3.67%)", "EPS (8.33%)", "EDLI", "Admin", "Total"]}>
        {pfRows.map(({ pf, ...r }) => <tr key={r.employeeId}><td className={hrCell}>{r.name}</td><td className={`${hrCell} font-mono text-xs`}>{r.uan ?? missing}</td><td className={hrCell}>{hrMoney(pf!.wages)}</td><td className={hrCell}>{hrMoney(pf!.employee)}</td><td className={hrCell}>{hrMoney(pf!.employer)}</td><td className={hrCell}>{hrMoney(pf!.eps)}</td><td className={hrCell}>{hrMoney(pf!.edli)}</td><td className={hrCell}>{hrMoney(pf!.admin)}</td><td className={`${hrCell} font-medium`}>{hrMoney(pf!.employee + pf!.employer + pf!.eps + pf!.edli + pf!.admin)}</td></tr>)}
        <tr className="bg-surface-2 font-medium"><td className={hrCell}>Challan ({pfRows.length})</td><td className={hrCell} /><td className={hrCell}>{hrMoney(pfTotal.wages)}</td><td className={hrCell}>{hrMoney(pfTotal.employee)}</td><td className={hrCell}>{hrMoney(pfTotal.employer)}</td><td className={hrCell}>{hrMoney(pfTotal.eps)}</td><td className={hrCell}>{hrMoney(pfTotal.edli)}</td><td className={hrCell}>{hrMoney(pfTotal.admin)}</td><td className={hrCell}>{hrMoney(pfDue)}</td></tr>
      </HrTable> : <HrEmpty>No provident fund was deducted this month.</HrEmpty>}
      <Missing people={noUan} what="UAN" />
      <div className="border-t border-border px-5 py-3 text-xs text-muted-foreground">Challan amount for {monthLabel(month)}: <strong className="text-foreground">{hrMoney(pfDue)}</strong>. EDLI and admin are charged on the total wages, so they can differ by a few rupees from the rows. {locked ? "Upload the ECR file to the EPFO Unified Portal." : "The ECR file is ready once the month is locked."}</div>
    </HrPanel>}

    {tab === "esi" && <HrPanel title="ESI Contributions" description="ESI applies to employees on a salary of up to ₹21,000 a month. Employee 0.75%, employer 3.25%." actions={manager ? <Button size="sm" variant="outline" disabled={!locked || esiRows.length === noIp.length} title={wait} onClick={exportEsi}><Download className="mr-1 size-3.5" />ESI return</Button> : undefined}>
      {esiRows.length ? <HrTable headings={["Employee", "IP Number", "Gross", "EE ESI (0.75%)", "ER ESI (3.25%)", "Total"]}>
        {esiRows.map((r) => <tr key={r.employeeId}><td className={hrCell}>{r.name}</td><td className={`${hrCell} font-mono text-xs`}>{r.esiNumber ?? missing}</td><td className={hrCell}>{hrMoney(r.gross)}</td><td className={hrCell}>{hrMoney(r.esi)}</td><td className={hrCell}>{hrMoney(r.esiEmployer)}</td><td className={`${hrCell} font-medium`}>{hrMoney(r.esi + r.esiEmployer)}</td></tr>)}
        <tr className="bg-surface-2 font-medium"><td className={hrCell}>Total ({esiRows.length})</td><td className={hrCell} /><td className={hrCell}>{hrMoney(esiRows.reduce((total, r) => total + r.gross, 0))}</td><td className={hrCell}>{hrMoney(esiEmployee)}</td><td className={hrCell}>{hrMoney(esiEmployer)}</td><td className={hrCell}>{hrMoney(esiEmployee + esiEmployer)}</td></tr>
      </HrTable> : <HrEmpty>No employees eligible for ESI (all earn above ₹21,000/month).</HrEmpty>}
      <Missing people={noIp} what="ESI insurance number" />
      <div className="border-t border-border px-5 py-3 text-xs text-muted-foreground">Challan amount: <strong className="text-foreground">{hrMoney(esiEmployee + esiEmployer)}</strong>. File on the ESIC portal by the 15th of next month.{!locked && " The return is ready once the month is locked."}</div>
    </HrPanel>}

    {tab === "pt" && <HrPanel title="Professional Tax" description="Charged by the state of each person's branch. Payroll has the rules for Karnataka and Maharashtra.">
      {lines.length ? <HrTable headings={["Employee", "Gross Salary", "State", "Monthly PT"]}>
        {lines.map((r) => <tr key={r.employeeId}><td className={hrCell}>{r.name}</td><td className={hrCell}>{hrMoney(r.gross)}</td><td className={hrCell}>{r.ptState ?? <span className="text-muted-foreground">No rule for {r.branch || "a blank branch"}</span>}</td><td className={`${hrCell} font-medium`}>{r.pt ? hrMoney(r.pt) : "—"}</td></tr>)}
        <tr className="bg-surface-2 font-medium"><td className={hrCell}>Total ({lines.filter((r) => r.pt > 0).length} liable)</td><td className={hrCell} /><td className={hrCell} /><td className={hrCell}>{hrMoney(ptTotal)}</td></tr>
      </HrTable> : <HrEmpty>No one has pay for this month.</HrEmpty>}
      <div className="border-t border-border px-5 py-3 text-xs text-muted-foreground">Professional tax for {monthLabel(month)}: <strong className="text-foreground">{hrMoney(ptTotal)}</strong>.{noRule.length > 0 && ` Nothing is deducted for ${noRule.join(", ")}: check with your accountant whether that state charges it.`}</div>
    </HrPanel>}

    {tab === "tds" && <HrPanel title="TDS (Tax Deducted at Source)" description="From each payslip: new tax regime, standard deduction ₹75,000, no tax up to ₹12 lakh of taxable income (section 87A), 4% cess.">
      {lines.length ? <HrTable headings={["Employee", "PAN", "Gross this month", "Gross this year", "TDS this year", "Monthly TDS"]}>
        {lines.map((r) => <tr key={r.employeeId}><td className={hrCell}>{r.name}</td><td className={`${hrCell} font-mono text-xs`}>{r.pan ?? missing}</td><td className={hrCell}>{hrMoney(r.gross)}</td><td className={hrCell}>{hrMoney(r.grossThisYear)}</td><td className={hrCell}>{hrMoney(r.tdsThisYear)}</td><td className={`${hrCell} font-medium`}>{r.tds === null ? "Left to accountant" : r.tds ? hrMoney(r.tds) : "Nil"}</td></tr>)}
        <tr className="bg-surface-2 font-medium"><td className={hrCell}>Total</td><td className={hrCell} /><td className={hrCell}>{hrMoney(sum((r) => r.gross))}</td><td className={hrCell}>{hrMoney(sum((r) => r.grossThisYear))}</td><td className={hrCell}>{hrMoney(sum((r) => r.tdsThisYear))}</td><td className={hrCell}>{hrMoney(tdsMonth)}</td></tr>
      </HrTable> : <HrEmpty>No one has pay for this month.</HrEmpty>}
      <Missing people={noPan} what="PAN" />
      <div className="border-t border-border px-5 py-3">
        <p className="text-xs text-muted-foreground">TDS on salaries to deposit: <strong className="text-foreground">{hrMoney(tdsMonth)}</strong>. Due by the 7th of next month (30 April for March). This year&apos;s figures count the months locked in Janus, and this one.</p>
        <div className="mt-3"><p className="mb-2 text-xs font-semibold">Form 24Q quarterly summary</p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">{quarters.map((q) => <div key={q.quarter} className="border border-border p-3"><p className="text-xs text-muted-foreground">{quarterNames[q.quarter - 1]}</p><p className="mt-1 text-sm font-semibold">{q.monthsLocked ? hrMoney(q.tds) : "—"}</p><p className="mt-0.5 text-xs text-muted-foreground">{q.monthsLocked} of 3 months locked</p></div>)}</div>
        </div>
      </div>
    </HrPanel>}

    {filing && <FilingDialog filing={filing} month={month} onClose={() => setFiling(null)} onDone={() => { setFiling(null); reload(); }} />}
    {undo && <UndoDialog filing={undo} month={month} onClose={() => setUndo(null)} onDone={() => { setUndo(null); reload(); }} />}
  </div>;
}

function Missing({ people, what }: { people: { name: string }[]; what: string }) {
  return people.length ? <p className="border-t border-border px-5 py-3 text-xs text-warning">No {what} on file for {names(people)}. Add it in Employees, under Edit.</p> : null;
}

function FilingDialog({ filing, month, onClose, onDone }: { filing: StatutoryFiling; month: string; onClose: () => void; onDone: () => void }) {
  const tds = filing.key.startsWith("tds_");
  const today = hrToday();
  const [day, setDay] = React.useState(today);
  const [reference, setReference] = React.useState("");
  const [paid, setPaid] = React.useState(tds ? "" : String(filing.amount));
  const [busy, setBusy] = React.useState(false);
  const amount = paid.trim() === "" ? null : Number(paid);
  const problem = !day || day > today || day < `${month}-01` ? "Choose the day you filed it, up to today." : amount !== null && (!Number.isInteger(amount) || amount < 0) ? "Enter the amount in whole rupees." : "";
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (problem) return;
    setBusy(true);
    try {
      await recordFiling(filing.key, { filedOn: day, acknowledgement: reference.trim() || null, paid: amount });
      toast.success(`${filing.label} recorded as filed`);
      onDone();
    } catch (failure) {
      toast.error(message(failure));
      setBusy(false);
    }
  }
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={`Record ${filing.label}`} description={`For ${monthLabel(month)}. Janus does not file it for you: record it once it is done on the government portal.`}>
    <form className="space-y-4" onSubmit={save}>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Filed on"><Input required type="date" min={`${month}-01`} max={today} value={day} onChange={(event) => setDay(event.target.value)} className="rounded-none" /></HrField>
        <HrField label="Amount paid (₹) · optional"><Input type="number" min={0} step={1} inputMode="numeric" value={paid} onChange={(event) => setPaid(event.target.value)} className="rounded-none" /></HrField>
        <HrField label="Challan or reference number · optional"><Input maxLength={60} value={reference} onChange={(event) => setReference(event.target.value)} className="rounded-none" /></HrField>
      </div>
      {tds && <p className="text-xs text-muted-foreground">{hrMoney(filing.amount)} is the TDS on salaries. If TDS on supplier bills was deposited too, enter the total: this record covers the company&apos;s whole TDS for the month.</p>}
      {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={busy || Boolean(problem)}>Record filing</Button></div>
    </form>
  </HrModal>;
}

function UndoDialog({ filing, month, onClose, onDone }: { filing: StatutoryFiling; month: string; onClose: () => void; onDone: () => void }) {
  const [busy, setBusy] = React.useState(false);
  async function remove() {
    setBusy(true);
    try {
      await removeFiling(filing.key);
      toast.success(`${filing.label} is no longer recorded as filed`);
      onDone();
    } catch (failure) {
      toast.error(message(failure));
      setBusy(false);
    }
  }
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={`Undo ${filing.label}?`} description={`Its date, amount and reference for ${monthLabel(month)} are removed, here and in the Portfolio. The audit log keeps that you did this.`}>
    <div className="flex justify-end gap-2"><Button variant="outline" onClick={onClose}>Cancel</Button><Button disabled={busy} onClick={remove}>Undo filing</Button></div>
  </HrModal>;
}
