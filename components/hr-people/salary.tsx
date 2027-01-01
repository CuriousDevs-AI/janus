"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { whenSaved } from "@/lib/stores/hr-server-sync";
import { message } from "@/lib/api/client";
import { hrFileUrl, uploadHrFile } from "@/lib/hr/files";
import { deducted, deductionsOf, downloadHrFile, earningsOf, payslipText } from "@/lib/hr/payroll";
import { useMyPayslips, type Payslip } from "@/lib/hr/payroll-api";
import { HrExpensesView } from "@/components/hr-people/expenses";
import { PayslipDialog, lockedMonths } from "@/components/hr-people/payroll";
import { canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrModal, HrPanel, HrSample, HrStats, HrStatus, HrTable, downloadHrCsv, hrCell, hrInputClass, hrMoney, hrToday } from "@/components/hr-people/operations-ui";
import type { HrDemoRole, HrEmployee, HrTaxDeclaration } from "@/lib/types";
import { formatDate } from "@/lib/format";

const monthLabel = (key: string) => formatDate(`${key}-01`, { month: "long", year: "numeric" });
const keyOf = (year: number, month: number) => `${year}-${String(month).padStart(2, "0")}`;
/** Indian financial year: April to March. */
const fyOf = (date: string) => { const year = Number(date.slice(0, 4)); return Number(date.slice(5, 7)) >= 4 ? year : year - 1; };
const fyMonths = (fy: number) => [...Array.from({ length: 9 }, (_, index) => keyOf(fy, index + 4)), ...Array.from({ length: 3 }, (_, index) => keyOf(fy + 1, index + 1))];
const fyLabel = (fy: number) => `Apr ${fy} – Mar ${fy + 1}`;

interface Row { key: string; slip: Payslip | null }

export function HrSalaryView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees, payrollRuns } = useHrPeopleStore();
  const params = useSearchParams();
  const [tab, setTab] = React.useState<"payslips" | "ytd" | "reimbursements" | "tax">(params.get("tab") === "reimbursements" ? "reimbursements" : params.get("tab") === "tax" ? "tax" : "payslips");
  const employee = employees.find((item) => item.id === actorId);
  const { data: slips, error: slipsError, loading } = useMyPayslips(lockedMonths(payrollRuns));
  const years = [...new Set([...(slips ?? []).map((slip) => fyOf(`${slip.month}-01`)), fyOf(hrToday())])].sort((a, b) => b - a);
  const [fy, setFy] = React.useState(years[0]);
  const [open, setOpen] = React.useState<Payslip | null>(null);
  if (!employee) return <HrPanel title="Salary"><HrEmpty>This account is not linked to an employee record. Ask HR to link your account.</HrEmpty></HrPanel>;

  const rows: Row[] = fyMonths(fy).flatMap((key): Row[] => {
    const slip = slips?.find((item) => item.month === key);
    if (slip) return [{ key, slip }];
    return payrollRuns.some((item) => item.id === `pay-${key}` && item.status !== "locked") ? [{ key, slip: null }] : [];
  }).reverse();
  const published = rows.flatMap((item) => (item.slip ? [item.slip] : []));
  const total = (pick: (slip: Payslip) => number) => published.reduce((sum, slip) => sum + pick(slip), 0);
  const components = (kind: typeof earningsOf) => { const map = new Map<string, number>(); published.forEach((slip) => kind(slip).forEach((part) => map.set(part.label, (map.get(part.label) ?? 0) + part.amount))); return [...map]; };

  function exportYtd() {
    downloadHrCsv(`ytd-statement-${fy}-${fy + 1}.csv`, [["Month", "Paid days", "Gross", "Deductions", "Net"], ...published.map((slip) => [monthLabel(slip.month), `${slip.paidDays}/${slip.totalDays}`, slip.gross, deducted(slip), slip.net]), ["Total", "", total((slip) => slip.gross), total(deducted), total((slip) => slip.net)]]);
  }

  return <div className="space-y-5">
    <div role="tablist" aria-label="Salary" className="flex w-fit flex-wrap gap-1 border border-border bg-surface-2 p-1">{([["payslips", "Payslips"], ["ytd", "Year to date"], ["reimbursements", "Reimbursements"], ["tax", "Tax declaration"]] as const).map(([key, label]) => <button key={key} id={`sal-tab-${key}`} role="tab" aria-selected={tab === key} aria-controls="sal-panel" onClick={() => setTab(key)} className={`px-5 py-2 text-sm ${tab === key ? "bg-accent text-white" : "text-muted-foreground"}`}>{label}</button>)}</div>
    <div id="sal-panel" role="tabpanel" aria-labelledby={`sal-tab-${tab}`} className="space-y-5">
      {tab !== "reimbursements" && <div className="flex flex-wrap items-center justify-between gap-3"><label className="flex items-center gap-2 text-sm text-muted-foreground">Financial year<select className={`${hrInputClass} w-auto`} value={fy} onChange={(event) => setFy(Number(event.target.value))}>{years.map((item) => <option key={item} value={item}>{fyLabel(item)}</option>)}</select></label>{tab === "ytd" && <Button size="sm" variant="outline" disabled={!published.length} onClick={exportYtd}><Download className="mr-1 size-3.5" />Download statement</Button>}</div>}
      {tab === "payslips" && <HrPanel title="Payslips" description="A payslip appears here after payroll for that month is locked.">
        {rows.length ? <HrTable headings={["Month", "Paid days", "Net pay", "Status", ""]}>{rows.map((row) => <tr key={row.key}><td className={`${hrCell} font-medium`}>{monthLabel(row.key)}</td><td className={hrCell}>{row.slip ? `${row.slip.paidDays}/${row.slip.totalDays}` : "—"}</td><td className={hrCell}>{row.slip ? hrMoney(row.slip.net) : "—"}</td><td className={hrCell}>{row.slip ? <HrStatus status="published" /> : <><HrStatus status="review" /><p className="mt-1 text-[11px] text-muted-foreground">Payroll is under review</p></>}</td><td className={hrCell}><div className="flex gap-2">{row.slip && <><Button size="sm" variant="outline" onClick={() => setOpen(row.slip)}>View</Button><Button size="sm" variant="ghost" aria-label={`Download payslip for ${monthLabel(row.key)}`} onClick={() => downloadHrFile(`payslip-${employee.id}-${row.key}.txt`, payslipText(row.slip!, employee, true))}><Download className="size-3.5" /></Button></>}</div></td></tr>)}</HrTable> : <HrEmpty>{loading ? "Loading your payslips…" : slipsError || "No payslips in this financial year. They start from the first month HR locks."}</HrEmpty>}
      </HrPanel>}
      {tab === "ytd" && <>
        <HrStats items={[{ label: "Gross earned", value: hrMoney(total((slip) => slip.gross)), hint: `${published.length} ${published.length === 1 ? "month" : "months"} published` }, { label: "Deductions", value: hrMoney(total(deducted)), hint: fyLabel(fy) }, { label: "Net pay", value: hrMoney(total((slip) => slip.net)), hint: "Year to date" }, { label: "Average net a month", value: published.length ? hrMoney(Math.round(total((slip) => slip.net) / published.length)) : "—", hint: "Published months" }]} />
        {published.length ? <div className="grid gap-5 lg:grid-cols-2">
          <HrPanel title="Earnings"><HrTable headings={["Component", "Year to date"]}>{components(earningsOf).map(([label, amount]) => <tr key={label}><td className={hrCell}>{label}</td><td className={hrCell}>{hrMoney(amount)}</td></tr>)}</HrTable></HrPanel>
          <HrPanel title="Deductions"><HrTable headings={["Component", "Year to date"]}>{components(deductionsOf).map(([label, amount]) => <tr key={label}><td className={hrCell}>{label}</td><td className={hrCell}>{hrMoney(amount)}</td></tr>)}</HrTable></HrPanel>
        </div> : <HrPanel title="Year to date"><HrEmpty>Your statement is ready once a month&apos;s payroll is published.</HrEmpty></HrPanel>}
        <p className="text-xs text-muted-foreground">Figures from payroll. PF, ESI, professional tax and TDS follow the current India rules; this isn&apos;t a Form 16.</p>
      </>}
      {tab === "reimbursements" && <HrExpensesView role={role} actorId={actorId} personal />}
      {tab === "tax" && <TaxDeclarationTab key={fy} employee={employee} slip={slips?.[0]} role={role} actorId={actorId} fy={fy} />}
    </div>
    {open && <PayslipDialog slip={open} employee={employee} published onClose={() => setOpen(null)} />}
  </div>;
}

type TaxRegime = HrTaxDeclaration["regime"];
interface TaxSection { id: string; label: string; section: string; limit: number | null; note: string }

const taxSections: TaxSection[] = [
  { id: "80c", label: "Section 80C investments", section: "80C", limit: 150000, note: "PPF, ELSS, LIC, NSC, home loan principal, tuition fees, Sukanya Samriddhi" },
  { id: "80d", label: "Medical insurance", section: "80D", limit: 25000, note: "Health insurance premium for self, spouse and children. ₹50,000 for senior citizens" },
  { id: "80ccd", label: "NPS (additional)", section: "80CCD(1B)", limit: 50000, note: "National Pension System contribution, over and above 80C" },
  { id: "hra", label: "HRA exemption", section: "HRA", limit: null, note: "Monthly rent paid, landlord details. Computed as min(actual HRA, 50%/40% of basic, rent − 10% basic)" },
  { id: "24b", label: "Home loan interest", section: "24(b)", limit: 200000, note: "Interest on housing loan under Section 24(b)" },
  { id: "lta", label: "Leave Travel Allowance", section: "LTA", limit: null, note: "Domestic travel, twice in a block of 4 years, as per company policy" },
];
/** Taken from salary income by itself: nobody declares it. */
const standardDeduction: Record<TaxRegime, number> = { new: 75000, old: 50000 };
const declared = (item: HrTaxDeclaration) => item.regime === "old" ? Object.values(item.amounts).reduce((sum, value) => sum + value, 0) : 0;
const sampleDeclarations = (fy: number): HrTaxDeclaration[] => [
  { id: "sample-1", employeeId: "sample-1", employeeName: "Riya Kapoor", year: fy, regime: "old", amounts: { "80c": 120000, "80d": 18000 }, proofs: {}, status: "submitted" },
  { id: "sample-2", employeeId: "sample-2", employeeName: "Arjun Mehta", year: fy, regime: "new", amounts: {}, proofs: {}, status: "verified" },
];

function TaxDeclarationTab({ employee, slip, role, actorId, fy }: { employee: HrEmployee; slip: Payslip | undefined; role: HrDemoRole; actorId: string; fy: number }) {
  const { employees, updateEmployee } = useHrPeopleStore();
  const { taxDeclarations, put, log } = useHrOperationsStore();
  const hr = canManageHr(role);
  const id = `decl-${fy}-${employee.id}`;
  const saved = taxDeclarations.find((item) => item.id === id);
  const [draft, setDraft] = React.useState<HrTaxDeclaration | null>(null);
  const mine: HrTaxDeclaration = draft ?? saved ?? { id, employeeId: employee.id, employeeName: employee.name, year: fy, regime: employee.taxRegime ?? "new", amounts: {}, proofs: {}, status: "draft" };
  const { regime, status } = mine;
  const open = status === "draft" || status === "rejected";
  const [uploading, setUploading] = React.useState("");
  const [viewing, setViewing] = React.useState<HrTaxDeclaration | null>(null);
  const team = taxDeclarations.filter((item) => item.year === fy && item.status !== "draft");
  const sample = !taxDeclarations.some((item) => item.status !== "draft");
  const queue = sample ? sampleDeclarations(fy) : team;
  const sections = regime === "old" ? taxSections : [];
  const claimed = sections.filter((sec) => mine.amounts[sec.id] > 0);

  function save(next: HrTaxDeclaration, done: string) {
    put("taxDeclarations", next);
    setDraft(null);
    void whenSaved("tax_declaration", next.id, () => toast.success(done));
  }
  async function addProof(section: TaxSection, file: File) {
    setUploading(section.id);
    try {
      const kept = await uploadHrFile("tax_declaration", id, employee.id, file);
      const now = useHrOperationsStore.getState().taxDeclarations.find((item) => item.id === id) ?? mine;
      save({ ...now, amounts: mine.amounts, regime, proofs: { ...now.proofs, [section.id]: { key: kept.key, name: kept.name } } }, `Proof kept for ${section.label}`);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setUploading("");
    }
  }
  function decide(item: HrTaxDeclaration, next: "verified" | "rejected") {
    put("taxDeclarations", { ...item, status: next });
    void whenSaved("tax_declaration", item.id, () => {
      // Payroll works TDS out by the regime on the employee's record.
      if (next === "verified" && employees.find((person) => person.id === item.employeeId)?.taxRegime !== item.regime) updateEmployee(item.employeeId, { taxRegime: item.regime });
      log({ recordId: item.id, actorId, action: next === "verified" ? "tax_declaration_verified" : "tax_declaration_sent_back", reason: item.employeeName });
      toast.success(next === "verified" ? `${item.employeeName}'s declaration verified` : `${item.employeeName}'s declaration sent back`);
    });
    setViewing(null);
  }

  return <>
    {slip && <HrPanel title="My salary structure" description="Monthly breakdown from your latest payslip">
      <div className="grid gap-5 p-5 lg:grid-cols-2">
        <div><h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Earnings</h3><div className="divide-y divide-border border border-border">{earningsOf(slip).map((e) => <div key={e.label} className="flex items-center justify-between px-4 py-2 text-sm"><span>{e.label}</span><span className="font-medium">{hrMoney(e.amount)}</span></div>)}<div className="flex items-center justify-between bg-surface-2 px-4 py-2 text-sm font-semibold"><span>Gross</span><span>{hrMoney(slip.gross)}</span></div></div></div>
        <div><h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Deductions</h3><div className="divide-y divide-border border border-border">{deductionsOf(slip).map((d) => <div key={d.label} className="flex items-center justify-between px-4 py-2 text-sm"><span>{d.label}</span><span className="font-medium">{hrMoney(d.amount)}</span></div>)}<div className="flex items-center justify-between bg-surface-2 px-4 py-2 text-sm font-semibold"><span>Total deductions</span><span>{hrMoney(deducted(slip))}</span></div></div></div>
      </div>
      <div className="border-t border-border px-5 py-3"><div className="flex items-center justify-between text-sm"><span className="font-medium">Net take-home</span><span className="text-lg font-bold">{hrMoney(slip.net)}</span></div></div>
    </HrPanel>}

    <HrPanel title="Tax Declaration (Form 12BB)" description={`FY ${fy}–${fy + 1} · ${{ draft: "Choose your tax regime and declare what you plan to claim, then submit it.", submitted: "With HR for verification.", verified: "Verified by HR.", rejected: "Sent back. Change it and submit again." }[status]}`} actions={<div className="flex items-center gap-2"><HrStatus status={status} /><select aria-label="Tax regime" className={`${hrInputClass} w-auto`} disabled={!open} value={regime} onChange={(e) => setDraft({ ...mine, regime: e.target.value as TaxRegime })}><option value="new">New Tax Regime</option><option value="old">Old Tax Regime</option></select></div>}>
      <div className="border-b border-border bg-surface-2 px-5 py-3 text-xs text-muted-foreground">{regime === "new" ? "Under the New Tax Regime, 80C, 80D, HRA, LTA and home loan interest are not available, so there is nothing to declare. Payroll takes the standard deduction of ₹75,000 by itself. If you have large investments, compare the Old Regime." : "Under the Old Tax Regime, the standard deduction is ₹50,000. Payroll leaves TDS under this regime to your company's accountant, who uses this declaration."}</div>
      <div className="divide-y divide-border">{sections.map((sec) => {
        const val = mine.amounts[sec.id] ?? 0;
        const over = sec.limit && val > sec.limit;
        return <div key={sec.id} className="flex flex-wrap items-center gap-4 px-5 py-3">
          <div className="min-w-0 flex-1"><p className="text-sm font-medium">{sec.label} <span className="text-xs text-muted-foreground">({sec.section})</span></p><p className="mt-0.5 text-xs text-muted-foreground">{sec.note}</p></div>
          <div className="flex items-center gap-2">
            {sec.limit && <span className="text-xs text-muted-foreground">Limit {hrMoney(sec.limit)}</span>}
            <Input type="number" min={0} max={10000000} aria-label={`${sec.label}, amount declared`} disabled={!open} value={val || ""} onChange={(e) => setDraft({ ...mine, amounts: { ...mine.amounts, [sec.id]: Math.max(0, Number(e.target.value) || 0) } })} className="h-8 w-32 rounded-none text-right" placeholder="₹0" />
          </div>
          {over && <p className="w-full text-xs text-danger">Exceeds the limit of {hrMoney(sec.limit!)}. The excess won&apos;t reduce your tax.</p>}
        </div>;
      })}</div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-5 py-3">
        <div><p className="text-sm font-semibold">Total declared: {hrMoney(declared(mine))}</p><p className="text-xs text-muted-foreground">Standard deduction of {hrMoney(standardDeduction[regime])} applies besides this.</p></div>
        {open && <div className="flex gap-2"><Button size="sm" variant="outline" disabled={!draft} onClick={() => save({ ...mine, status: "draft" }, "Declaration saved as draft")}>Save draft</Button><Button size="sm" onClick={() => save({ ...mine, status: "submitted" }, "Tax declaration submitted to HR for verification")}>Submit declaration</Button></div>}
      </div>
    </HrPanel>

    <HrPanel title="Investment proof submission" description="Upload a proof for each section you declared, usually in January or February. HR can open them.">
      {claimed.length ? <div className="divide-y divide-border">{claimed.map((sec) => { const proof = mine.proofs[sec.id]; return <div key={sec.id} className="flex flex-wrap items-center gap-3 px-5 py-3">
        <div className="min-w-0 flex-1"><p className="text-sm font-medium">{sec.label}</p><p className="text-xs text-muted-foreground">Declared: {hrMoney(mine.amounts[sec.id])}</p></div>
        <div className="flex flex-wrap items-center gap-2">
          {proof && <a className="text-xs text-accent underline" href={hrFileUrl(proof.key)} target="_blank" rel="noreferrer">{proof.name}</a>}
          {status !== "verified" && <Input type="file" aria-label={`Proof for ${sec.label}`} accept="image/*,.pdf" disabled={Boolean(uploading)} className="h-8 w-52 rounded-none text-xs" onChange={(event) => { const file = event.target.files?.[0]; if (file) void addProof(sec, file); event.target.value = ""; }} />}
          <span className="text-xs text-muted-foreground">{uploading === sec.id ? "Uploading…" : proof ? "Uploaded" : "No proof yet"}</span>
        </div>
      </div>; })}</div> : <div className="p-5"><HrEmpty>{regime === "new" ? "The New Tax Regime needs no proofs." : "No sections have declared amounts. Add amounts above first."}</HrEmpty></div>}
    </HrPanel>

    {hr && <HrPanel title="Team declarations" description="Everyone's declarations for this financial year, for you to verify.">
      {sample && <HrSample>These declarations are made up, to show how the queue looks. Your people&apos;s declarations replace them.</HrSample>}
      {queue.length ? <HrTable headings={["Employee", "Regime", "Total declared", "Proofs", "Status", "Actions"]}>{queue.map((item) => <tr key={item.id}>
        <td className={`${hrCell} font-medium`}>{item.employeeName}</td>
        <td className={hrCell}>{item.regime === "old" ? "Old" : "New"}</td>
        <td className={hrCell}>{hrMoney(declared(item))}</td>
        <td className={hrCell}>{Object.keys(item.proofs).length || "—"}</td>
        <td className={hrCell}><HrStatus status={item.status} /></td>
        <td className={hrCell}>{sample ? "—" : <Button size="sm" variant="outline" onClick={() => setViewing(item)}>Open</Button>}</td>
      </tr>)}</HrTable> : <HrEmpty>Nobody has submitted a declaration for this year yet.</HrEmpty>}
    </HrPanel>}
    {viewing && <HrModal open onOpenChange={(value) => !value && setViewing(null)} title={`${viewing.employeeName}'s declaration`} description={`FY ${fy}–${fy + 1} · ${viewing.regime === "old" ? "Old" : "New"} Tax Regime`}>
      <div className="space-y-4 text-sm">
        {declared(viewing) > 0 ? <ul className="divide-y divide-border border border-border">{taxSections.filter((sec) => viewing.amounts[sec.id] > 0).map((sec) => <li key={sec.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"><span>{sec.label}</span><span className="flex items-center gap-3">{viewing.proofs[sec.id] ? <a className="text-xs text-accent underline" href={hrFileUrl(viewing.proofs[sec.id].key)} target="_blank" rel="noreferrer">{viewing.proofs[sec.id].name}</a> : <span className="text-xs text-muted-foreground">No proof</span>}<strong>{hrMoney(viewing.amounts[sec.id])}</strong></span></li>)}</ul> : <p className="text-muted-foreground">Nothing is claimed under this regime.</p>}
        <p className="text-xs text-muted-foreground">Verifying also sets this tax regime on the employee&apos;s record, which payroll uses from the next month it locks.</p>
        {viewing.status === "submitted" && (viewing.employeeId === actorId && role !== "owner" ? <p className="text-xs text-muted-foreground">Another HR admin verifies yours.</p> : <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => decide(viewing, "rejected")}>Send back</Button><Button onClick={() => decide(viewing, "verified")}>Verify</Button></div>)}
      </div>
    </HrModal>}

    <HrPanel title="Tax declaration reference" description="Standard deductions under the Indian Income Tax Act.">
      <div className="divide-y divide-border">{([
        { section: "Standard Deduction", limit: "₹75,000 / ₹50,000", note: "New regime / old regime. Taken by itself, nothing to declare" },
        { section: "Section 80C", limit: "₹1,50,000", note: "PPF, ELSS, LIC, NSC, home loan principal, tuition fees, Sukanya Samriddhi" },
        { section: "Section 80D", limit: "₹25,000", note: "Medical insurance premium. ₹50,000 for senior citizens. Additional ₹25,000 for parents" },
        { section: "Section 80CCD(1B)", limit: "₹50,000", note: "NPS additional deduction over and above 80C" },
        { section: "HRA Exemption", limit: "As per rules", note: "Min of: actual HRA, 50%/40% of basic, rent paid minus 10% of basic" },
        { section: "LTA", limit: "As per policy", note: "Leave Travel Allowance for domestic travel, twice in a block of 4 years" },
        { section: "Home Loan Interest (24b)", limit: "₹2,00,000", note: "Interest on housing loan under Section 24(b)" },
      ] as const).map((item) => <div key={item.section} className="flex flex-wrap items-start justify-between gap-3 px-5 py-3">
        <div className="min-w-0 flex-1"><p className="text-sm font-medium">{item.section}</p><p className="mt-0.5 text-xs text-muted-foreground">{item.note}</p></div>
        <span className="whitespace-nowrap text-sm font-semibold">{item.limit}</span>
      </div>)}</div>
      <div className="border-t border-border px-5 py-3"><p className="text-xs text-muted-foreground">Old vs New Tax Regime: Under the New Tax Regime (default from FY 2023-24), most deductions under 80C, 80D, HRA etc. are not available, but tax slabs are lower. The standard deduction is ₹75,000 under the new regime and ₹50,000 under the old.</p></div>
    </HrPanel>
  </>;
}
