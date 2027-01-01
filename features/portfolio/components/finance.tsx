"use client";

import * as React from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, message } from "@/lib/api/client";
import { usePortfolioApi } from "@/features/portfolio/lib/use-portfolio-api";
import { SectionCard } from "@/components/settings/section-ui";
import { Basis, Kpi } from "@/features/portfolio/components/figures";
import { Delta, Waterfall } from "@/features/portfolio/components/market";
import { Section, SectionNav } from "@/features/portfolio/components/section-nav";
import { groupBooks, openIn, payrollFor, salariesRecorded, useRoles, type WithMoney } from "@/features/portfolio/lib/companies";
import { parseStatement } from "@/features/portfolio/lib/bank-csv";
import { parseOpening, type OpeningRow } from "@/features/portfolio/lib/history-csv";
import { change, day, inr, inrExact, todayIst } from "@/features/portfolio/lib/format";
import type { PortfolioBooksAmount, PortfolioIntercompanyLink, PortfolioPeriod } from "@/features/portfolio/types";
import { formatMoney, plural } from "@/lib/format";

const n = (value: string | null | undefined) => Number(value ?? 0);
const sumBooks = (list: WithMoney[], side: "current" | "previous", key: PortfolioBooksAmount) => list.reduce((total, item) => total + n(item.books?.[side][key]), 0);
const margin = (profit: number, sales: number) => sales > 0 ? `${Math.round((profit / sales) * 100)}%` : "—";

/** Money across the companies whose money the person's role includes; `hidden` counts the rest. */
export function Finance({ list, hidden, period, onChanged }: { list: WithMoney[]; hidden: number; period: PortfolioPeriod; onChanged?: () => void }) {
  const [mode, setMode] = React.useState<"group" | "companies">("group");
  // The steps from sales to profit, for the group or for one company.
  const [focus, setFocus] = React.useState<string>("group");
  const sales = sumBooks(list, "current", "netSales");
  const costs = sumBooks(list, "current", "costs");
  const moneyIn = sumBooks(list, "current", "moneyIn");
  const moneyOut = sumBooks(list, "current", "moneyOut");
  const toSuppliers = sumBooks(list, "current", "paidToSuppliers");
  const group = groupBooks(list, "current");
  const groupBefore = groupBooks(list, "previous");
  const { internalSales, internalBills } = group;
  const groupSales = group.sales;
  const groupCosts = group.costs;
  const payroll = list.reduce((total, item) => total + (payrollFor(item, period) ?? 0), 0);
  const recorded = salariesRecorded(list);
  const owed = list.reduce((total, item) => total + n(item.money.receivable), 0);
  const overdue = list.reduce((total, item) => total + n(item.money.overdue), 0);
  const coverage = `${list.length} ${list.length === 1 ? "company" : "companies"}${hidden ? `; ${hidden} more ${hidden === 1 ? "does" : "do"} not share money with your role` : ""}`;
  const one = list.find((item) => item.id === focus);
  const steps = one
    ? { sales: n(one.books?.current.netSales), costs: n(one.books?.current.costs), salaries: payrollFor(one, period), who: one.name }
    : { sales: groupSales, costs: groupCosts, salaries: payroll || null, who: "The group" };
  return <>
    <SectionNav sections={[{ id: "finance-profit", label: "Sales to profit" }, { id: "finance-cash", label: "Cash" }, { id: "finance-opening", label: "Opening balances" }, { id: "finance-salaries", label: "Salaries" }, { id: "finance-gst", label: "GST" }, { id: "finance-tds", label: "TDS" }, { id: "finance-between", label: "Between your companies" }]} />
    <Section id="finance-profit">
    <div role="group" aria-label="Show" className="flex gap-2">
      <Button size="sm" variant={mode === "group" ? "default" : "outline"} aria-pressed={mode === "group"} onClick={() => setMode("group")}>Whole group</Button>
      <Button size="sm" variant={mode === "companies" ? "default" : "outline"} aria-pressed={mode === "companies"} onClick={() => setMode("companies")}>Company by company</Button>
    </div>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Kpi label="Sales" value={inr(groupSales)} detail={`Group, before GST, sales between your companies taken out. ${change(groupSales, groupBefore.sales)}`} delta={<Delta now={groupSales} before={groupBefore.sales} compact />} href={`/portfolio?view=analytics${period.key === "month" ? "" : `&period=${period.key}`}`} />
      {payroll ? <Kpi label="Profit after salaries" value={inr(groupSales - groupCosts - payroll)} detail={`${recorded ? "Salaries posted" : "Estimate"} · ${inr(groupSales - groupCosts)} before ${inr(payroll)} of salaries (margin ${margin(groupSales - groupCosts, groupSales)} before)`} />
        : <Kpi label="Profit before salaries" value={inr(groupSales - groupCosts)} detail={`Margin ${margin(groupSales - groupCosts, groupSales)} · salaries not on record`} />}
      <Kpi label="Money in − money out" value={inr(moneyIn - moneyOut)} detail={`${inr(moneyIn)} from customers; ${inr(moneyOut)} out: ${inr(toSuppliers)} to suppliers, ${inr(moneyOut - toSuppliers)} expenses and petty cash`} href="#finance-cash" />
      <Kpi label="Customers owe" value={inr(owed)} detail={overdue ? `${inr(overdue)} of it past due: open to chase it` : "Nothing past due"} href={overdue ? "/portfolio?view=work&kind=collect" : undefined} />
    </div>
    {mode === "group" && <SectionCard title="From sales to profit" description={`${steps.who}, ${period.label}: sales before GST, less supplier bills, less salaries where they are in HR (an estimate).${one ? " Each company as it recorded them, sales to your other companies included." : ""}`}>
      {list.length > 1 && <div role="group" aria-label="Whose figures" className="mb-3 flex flex-wrap gap-1.5">{[{ id: "group", name: "Whole group" }, ...list].map((item) => <button key={item.id} type="button" aria-pressed={focus === item.id} onClick={() => setFocus(item.id)} className={`rounded-full border px-2.5 py-1 text-xs transition-colors ${focus === item.id ? "border-foreground bg-foreground text-background" : "border-border hover:bg-surface-2"}`}>{item.name}</button>)}</div>}
      <Waterfall sales={steps.sales} costs={steps.costs} salaries={steps.salaries} />
    </SectionCard>}
    {mode === "group" ? <SectionCard title={`The group, ${period.label}`} description={`Added up across ${coverage}.`}>
      <div className="overflow-x-auto"><table className="w-full min-w-[560px] text-left text-sm">
        <thead className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground"><tr><th className="py-2 pr-4">Measure</th><th className="px-3 py-2">All companies</th><th className="px-3 py-2">Between your companies</th><th className="px-3 py-2">Group</th></tr></thead>
        <tbody>
          <tr className="border-b border-border"><td className="py-2.5 pr-4 font-medium">Sales<Basis /></td><td className="px-3 tabular-nums">{inrExact(sales)}</td><td className="px-3 tabular-nums text-muted-foreground">{internalSales ? `−${inrExact(internalSales)}` : inrExact(0)}</td><td className="px-3 font-semibold tabular-nums">{inrExact(groupSales)}</td></tr>
          <tr className="border-b border-border"><td className="py-2.5 pr-4 font-medium">Costs<Basis /></td><td className="px-3 tabular-nums">{inrExact(costs)}</td><td className="px-3 tabular-nums text-muted-foreground">{internalBills ? `−${inrExact(internalBills)}` : inrExact(0)}</td><td className="px-3 font-semibold tabular-nums">{inrExact(groupCosts)}</td></tr>
          <tr className="border-b border-border"><td className="py-2.5 pr-4 font-medium">Profit before salaries<Basis /></td><td className="px-3 tabular-nums">{inrExact(sales - costs)}</td><td className="px-3" /><td className="px-3 font-semibold tabular-nums">{inrExact(groupSales - groupCosts)}</td></tr>
          <tr className="border-b border-border"><td className="py-2.5 pr-4 font-medium">Salaries for the period<Basis estimate={!recorded} title={recorded ? "Salaries posted to the books for every month of the period" : "Monthly salaries on record, scaled to the days in the period; not posted for every month"} /></td><td className="px-3 tabular-nums">{payroll ? inrExact(payroll) : "—"}</td><td className="px-3" /><td className="px-3 tabular-nums">{payroll ? inrExact(payroll) : "—"}</td></tr>
          <tr><td className="py-2.5 pr-4 font-medium">Profit after salaries<Basis estimate={!recorded} /></td><td className="px-3 tabular-nums">{payroll ? inrExact(sales - costs - payroll) : "—"}</td><td className="px-3" /><td className="px-3 font-semibold tabular-nums">{payroll ? inrExact(groupSales - groupCosts - payroll) : "—"}</td></tr>
        </tbody>
      </table></div>
      <p className="mt-3 text-xs text-muted-foreground">{internalSales || internalBills
        ? `Sales between your companies are matched by the company name on the invoice or bill${Math.abs(internalSales - internalBills) > 1 ? `. They do not match: ${inr(internalSales)} sold against ${inr(internalBills)} billed, so one side may be missing a record` : ""}.`
        : "No sales between your companies in this period."} Costs are supplier bills before the GST recorded on them; a bill recorded without its GST counts in full.</p>
    </SectionCard>
    : <SectionCard title="Company by company" description={`From each company's invoices, payments, credit notes and bills, ${period.label}. ${coverage}.`}>
      <ByCompany list={list} period={period} />
    </SectionCard>}
    </Section>
    <Section id="finance-cash"><CashCard list={list} /></Section>
    <Section id="finance-opening"><OpeningCard list={list} /></Section>
    <Section id="finance-salaries"><SalariesCard list={list} /></Section>
    <Section id="finance-gst"><GstCard list={list} /></Section>
    <Section id="finance-tds"><TdsCard list={list} /></Section>
    {list.length > 1 && <Section id="finance-between"><IntercompanyCard onRecorded={onChanged} /></Section>}
  </>;
}

function ByCompany({ list, period }: { list: WithMoney[]; period: PortfolioPeriod }) {
  const { owns } = useRoles();
  const [documents, setDocuments] = React.useState<string | null>(null);
  const rows: [React.ReactNode, (item: WithMoney) => string][] = [
    [<>Sales<Basis /></>, (item) => `${inrExact(n(item.books?.current.netSales))} (${inrExact(n(item.books?.previous.netSales))} before)`],
    [<>Costs<Basis /></>, (item) => inrExact(n(item.books?.current.costs))],
    [<>Profit before salaries<Basis /></>, (item) => inrExact(n(item.books?.current.profitBeforePayroll))],
    ["Margin", (item) => margin(n(item.books?.current.profitBeforePayroll), n(item.books?.current.netSales))],
    [<>Salaries for the period<Basis estimate={!salariesRecorded(list)} /></>, (item) => { const pay = payrollFor(item, period); return pay === null ? "Unknown: no salaries in HR" : `${inrExact(pay)}${item.books?.current.salariesComplete ? " · posted" : " · estimate"}`; }],
    [<>Profit after salaries<Basis estimate={!salariesRecorded(list)} /></>, (item) => { const pay = payrollFor(item, period); return pay === null ? "—" : inrExact(n(item.books?.current.profitBeforePayroll) - pay); }],
    ["Money in", (item) => inrExact(n(item.books?.current.moneyIn))],
    ["Money out", (item) => inrExact(n(item.books?.current.moneyOut))],
    ["Biggest customer", (item) => { const top = item.customers[0]; const total = n(item.books?.current.netSales); return top && n(top.current) > 0 ? `${top.name} · ${total > 0 ? Math.round((n(top.current) / total) * 100) : 0}% of sales` : "—"; }],
    ["Sales to your other companies", (item) => item.intercompany && n(item.intercompany.sales) ? `${inrExact(n(item.intercompany.sales))} · ${item.intercompany.partners.join(", ")}` : "None"],
    ["Customers owe", (item) => inrExact(n(item.money.receivable))],
    ["Past due", (item) => item.money.overdueInvoices ? `${inrExact(n(item.money.overdue))} · ${item.money.overdueInvoices} invoice${item.money.overdueInvoices === 1 ? "" : "s"}` : "None"],
    ["Late 1–30 days", (item) => inrExact(n(item.money.ageing.days0to30))],
    ["Late 31–60 days", (item) => inrExact(n(item.money.ageing.days31to60))],
    ["Late over 60 days", (item) => inrExact(n(item.money.ageing.over60))],
    ["You owe suppliers", (item) => inrExact(n(item.money.payable))],
    ["Bills already late", (item) => n(item.money.payableLate) ? inrExact(n(item.money.payableLate)) : "None"],
    ["Bills due in the next 7 days", (item) => inrExact(Math.max(0, n(item.money.payableDueThisWeek) - n(item.money.payableLate)))],
  ];
  return <>
    <div className="overflow-x-auto"><table className="w-full min-w-[560px] text-left text-sm"><thead className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground"><tr><th className="py-2 pr-4">Measure</th>{list.map((item) => <th key={item.id} className="px-3 py-2">{item.name}</th>)}</tr></thead><tbody>{rows.map(([label, value], index) => <tr key={index} className="border-b border-border last:border-0"><td className="py-2.5 pr-4 font-medium">{label}</td>{list.map((item) => <td key={item.id} className="px-3 py-2.5 tabular-nums">{value(item)}</td>)}</tr>)}</tbody></table></div>
    <div className="mt-3 flex flex-wrap gap-2">
      {list.map((item) => <Button key={`documents-${item.id}`} size="sm" variant="ghost" aria-expanded={documents === item.id} onClick={() => setDocuments(documents === item.id ? null : item.id)}>{documents === item.id ? "Hide" : "See"} {item.name} invoices and bills</Button>)}
      {list.filter(owns).map((item) => <Button key={item.id} size="sm" variant="outline" onClick={() => openIn(item, "/workspace/finance-accounting?workspace=finance-accounting")}>Open {item.name} Finance</Button>)}
    </div>
    {documents && <Registers key={documents} companyId={documents} />}
  </>;
}

type RegisterInvoice = { id: string; number: string; customer: string; customer_company: string; invoice_date: string; due_date: string; taxable_paise: number; total_paise: number; paid_paise: number; credited_paise: number; due_paise: number; opening: boolean };
type RegisterBill = { id: string; number: string; vendor: string; vendor_bill_no: string; bill_date: string; due_date: string; amount_paise: number; gst_paise: number; paid_paise: number; due_paise: number; opening: boolean };
const REGISTER_PAGE = 50;
const rupees = (paise: number) => formatMoney(paise / 100);

/** A company's invoices or bills, last recorded first, so a figure above can be traced to its documents.
 * Read only: anyone who sees the company's money may read them; changes stay in its Finance. */
function Registers({ companyId }: { companyId: string }) {
  const [kind, setKind] = React.useState<"invoices" | "bills">("invoices");
  const [cursors, setCursors] = React.useState<string[]>([]);
  const path = `/portfolio/companies/${companyId}/${kind}?limit=${REGISTER_PAGE}${cursors.length ? `&after_id=${cursors.at(-1)}` : ""}`;
  const page = usePortfolioApi<(RegisterInvoice | RegisterBill)[]>(path);
  const rows = page.data ?? [];
  const show = (next: "invoices" | "bills") => { setKind(next); setCursors([]); };
  const party = (row: RegisterInvoice | RegisterBill) => "vendor" in row ? `${row.vendor}${row.vendor_bill_no ? ` · their no. ${row.vendor_bill_no}` : ""}` : row.customer_company || row.customer;
  return <div className="mt-3 rounded-md border border-border bg-surface-2 p-3 text-xs">
    <div className="mb-2 flex flex-wrap items-center gap-2">
      <Button size="sm" variant={kind === "invoices" ? "default" : "outline"} aria-pressed={kind === "invoices"} onClick={() => show("invoices")}>Invoices</Button>
      <Button size="sm" variant={kind === "bills" ? "default" : "outline"} aria-pressed={kind === "bills"} onClick={() => show("bills")}>Bills</Button>
      <span className="text-muted-foreground">Last recorded first, with GST, payments and what is still owed. Read only.</span>
    </div>
    {page.error ? <p className="text-danger">{page.error}</p>
      : !page.data ? <p className="text-muted-foreground" role="status">Loading {kind}…</p>
      : rows.length === 0 ? <p className="text-muted-foreground">{cursors.length ? `No older ${kind}.` : `No ${kind} yet.`}</p>
      : <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left tabular-nums">
        <thead><tr className="text-muted-foreground"><th className="py-1 pr-2 font-normal">Number</th><th className="pr-2 font-normal">{kind === "invoices" ? "Customer" : "Supplier"}</th><th className="pr-2 font-normal">Dated</th><th className="pr-2 font-normal">Due</th><th className="pr-2 text-right font-normal">Before GST</th><th className="pr-2 text-right font-normal">GST</th><th className="pr-2 text-right font-normal">Total</th>{kind === "invoices" && <th className="pr-2 text-right font-normal">Credit notes</th>}<th className="pr-2 text-right font-normal">Paid</th><th className="text-right font-normal">Still owed</th></tr></thead>
        <tbody>{rows.map((row) => <tr key={row.id} className="border-t border-border">
          <td className="py-1 pr-2 font-medium">{row.number}{row.opening && <span className="ml-1 text-muted-foreground">(opening balance)</span>}</td>
          <td className="pr-2">{party(row)}</td>
          <td className="pr-2">{day("vendor" in row ? row.bill_date : row.invoice_date)}</td>
          <td className="pr-2">{day(row.due_date)}</td>
          <td className="pr-2 text-right">{rupees("vendor" in row ? row.amount_paise - row.gst_paise : row.taxable_paise)}</td>
          <td className="pr-2 text-right">{rupees("vendor" in row ? row.gst_paise : row.total_paise - row.taxable_paise)}</td>
          <td className="pr-2 text-right">{rupees("vendor" in row ? row.amount_paise : row.total_paise)}</td>
          {!("vendor" in row) && <td className="pr-2 text-right">{row.credited_paise ? `−${rupees(row.credited_paise)}` : "—"}</td>}
          <td className="pr-2 text-right">{row.paid_paise ? rupees(row.paid_paise) : "—"}</td>
          <td className="text-right">{row.due_paise > 0 ? rupees(row.due_paise) : !("vendor" in row) && row.credited_paise >= row.total_paise ? "Credited" : "Paid"}</td>
        </tr>)}</tbody>
      </table></div>}
    {(cursors.length > 0 || rows.length === REGISTER_PAGE) && <div className="mt-2 flex gap-2">
      <Button size="sm" variant="ghost" disabled={cursors.length === 0} onClick={() => setCursors(cursors.slice(0, -1))}>Newer</Button>
      <Button size="sm" variant="ghost" disabled={rows.length < REGISTER_PAGE} onClick={() => setCursors([...cursors, rows[rows.length - 1].id])}>Older</Button>
    </div>}
  </div>;
}


/** GST to pay per GSTIN, from the books: GST charged on invoices less GST recorded on supplier
 * bills. Each company has one GSTIN in Janus. TDS is not recorded in Janus, so it is not shown. */
function GstCard({ list }: { list: WithMoney[] }) {
  const withGst = list.filter((item) => item.gst);
  if (withGst.length === 0) return null;
  const pay = (value: string) => n(value) >= 0 ? inr(n(value)) : `${inr(-n(value))} credit`;
  return <SectionCard title="GST to pay" description="From the books: GST charged on invoices, less the GST share of approved credit notes, less GST on supplier bills (input credit) and credit left over from earlier months. GST on bills marked as blocked credit (food, cars, personal use) is not taken. Last month's is what GSTR-3B pays by the 20th. An estimate for your CA: write-offs give no GST back, and reverse charge and credit held for unpaid bills are not counted.">
    <ul className="flex flex-col divide-y divide-border">{withGst.map((item) => {
      const gst = item.gst!;
      const noGst = gst.lastMonth.billsWithoutGst + gst.thisMonth.billsWithoutGst;
      return <li key={item.id} className="flex flex-col gap-1 py-3 first:pt-0 last:pb-0 text-sm">
        <p className="flex flex-wrap items-baseline justify-between gap-2"><span className="font-medium">{item.name}</span><span className="text-xs text-muted-foreground">{gst.gstin ? `GSTIN ${gst.gstin}` : "No GSTIN recorded"}</span></p>
        <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-2">{[gst.lastMonth, gst.thisMonth].map((month, index) => <div key={month.month} className="flex flex-wrap justify-between gap-2"><dt className="text-muted-foreground">{month.label}{index === 1 ? " so far" : ""}</dt><dd className="tabular-nums"><span className="font-medium">{pay(month.payable)}</span> <span className="text-xs text-muted-foreground">({[`${inr(n(month.output))} charged`, n(month.creditNotes) > 0 && `${inr(n(month.creditNotes))} credit notes`, `${inr(n(month.input))} credit`, n(month.carriedIn) > 0 && `${inr(n(month.carriedIn))} carried in`].filter(Boolean).join(" − ")}{n(month.blocked) > 0 ? `; ${inr(n(month.blocked))} blocked, not taken` : ""})</span></dd></div>)}</dl>
        {noGst > 0 && <p className="text-xs text-warning">{plural(noGst, "supplier bill")} {noGst === 1 ? "has" : "have"} no GST recorded, so the credit may be higher and the GST to pay lower.</p>}
      </li>;
    })}</ul>
  </SectionCard>;
}

/** Invoices between your own companies, each with the bill the buying company recorded for it.
 * A missing bill is recorded in one step, so both sides of the group agree. */
function IntercompanyCard({ onRecorded }: { onRecorded?: () => void }) {
  const links = usePortfolioApi<PortfolioIntercompanyLink[]>("/portfolio/intercompany");
  const [busy, setBusy] = React.useState<string | null>(null);
  const record = async (link: PortfolioIntercompanyLink) => {
    setBusy(link.invoice);
    try {
      const made = await api<PortfolioIntercompanyLink>("/portfolio/intercompany/bills", { method: "POST", body: JSON.stringify({ sellerId: link.sellerId, invoice: link.invoice }) });
      toast.success(`Bill ${made.bill} recorded in ${made.buyer}.`); links.reload(); onRecorded?.();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };
  const all = links.data ?? [];
  const missing = all.filter((link) => !link.bill).length;
  if (!links.loading && all.length === 0) return null;
  return <SectionCard title="Between your companies" description={`Invoices one of your companies raised to another since last April, each with the bill the other recorded for it: linked by the invoice number written any way, or else a bill from that company for the same amount within 10 days, marked as probable so you can check it. A bill already there is never recorded twice. ${missing ? `${missing} bill${missing === 1 ? " is" : "s are"} missing, so the group's costs and GST credit are short.` : "Every one has its bill."}`}>
    {links.error ? <p className="text-sm text-danger">{links.error}</p> : <ul className="flex flex-col divide-y divide-border">{all.slice(0, 50).map((link) => <li key={`${link.sellerId}-${link.invoice}`} className="flex flex-wrap items-center gap-3 py-2.5 text-sm first:pt-0 last:pb-0">
      <Badge variant={link.bill ? (link.billProbable ? "outline" : "success") : "warning"}>{link.bill ? (link.billProbable ? "Probably matched" : "Matched") : "Bill missing"}</Badge>
      <span className="min-w-0 flex-1"><span className="font-medium">{link.seller} → {link.buyer}</span> <span className="text-muted-foreground">· {link.invoice} · {day(link.invoiceDate)} · {inr(n(link.amount))} with {inr(n(link.gst))} GST{link.bill ? ` · bill ${link.bill}${link.billProbable ? " (same amount, under another number: check it is this invoice)" : ""}` : ""}</span></span>
      {!link.bill && link.canRecord && <Button size="sm" variant="outline" disabled={busy === link.invoice} onClick={() => void record(link)}>Record the bill in {link.buyer}</Button>}
    </li>)}</ul>}
  </SectionCard>;
}

/** Last month's salaries per company: posted to the books, or a button to post them from HR. */
type PayrollRun = { month: string; label: string; kept: boolean; headcount: number; gross: string; pf: string; esi: string; pt: string; tds: string; net: string; notes: string[]; people: { name: string; paidDays: number; totalDays: number; gross: string; pf: string; esi: string; pt: string; tds: string | null; net: string; note: string | null }[] | null };

/** Exact rupees for payslips: ₹1,50,000, not ₹1.5L. */
const exact = (value: string) => inrExact(Number(value));

/** The month's payroll for one company: totals, notes, and each person's pay where the viewer manages HR. */
function PayrollDetail({ companyId, month }: { companyId: string; month: string }) {
  const run = usePortfolioApi<PayrollRun>(`/portfolio/companies/${companyId}/payroll/${month}`);
  if (run.loading) return <p className="text-xs text-muted-foreground" role="status">Working out the payroll…</p>;
  if (run.error || !run.data) return <p className="text-xs text-danger">{run.error}</p>;
  const r = run.data;
  return <div className="mt-2 w-full rounded-md border border-border bg-surface-2 p-3 text-xs">
    <p className="tabular-nums">{r.headcount} {r.headcount === 1 ? "person" : "people"} · gross {inr(n(r.gross))} · PF {inr(n(r.pf))} · ESI {inr(n(r.esi))} · professional tax {inr(n(r.pt))} · <span className="font-medium">TDS {inr(n(r.tds))}</span> · net pay {inr(n(r.net))}{r.kept ? " · as run" : " · as it would run now"}</p>
    {r.notes.map((note) => <p key={note} className="mt-1 text-warning">{note}</p>)}
    {r.people ? <div className="mt-2 overflow-x-auto"><table className="w-full min-w-[560px] tabular-nums"><thead><tr className="text-left text-muted-foreground"><th className="py-1 pr-2 font-normal">Person</th><th className="pr-2 font-normal">Days</th><th className="pr-2 text-right font-normal">Gross</th><th className="pr-2 text-right font-normal">PF</th><th className="pr-2 text-right font-normal">ESI</th><th className="pr-2 text-right font-normal">Prof. tax</th><th className="pr-2 text-right font-normal">TDS</th><th className="text-right font-normal">Net</th></tr></thead>
      <tbody>{r.people.map((p, index) => <tr key={`${index}-${p.name}`} className="border-t border-border"><td className="py-1 pr-2">{p.name}{p.note && <span className="block text-muted-foreground">{p.note}</span>}</td><td className="pr-2">{p.paidDays}/{p.totalDays}</td><td className="pr-2 text-right">{exact(p.gross)}</td><td className="pr-2 text-right">{exact(p.pf)}</td><td className="pr-2 text-right">{exact(p.esi)}</td><td className="pr-2 text-right">{exact(p.pt)}</td><td className="pr-2 text-right">{p.tds === null ? "CA" : exact(p.tds)}</td><td className="text-right">{exact(p.net)}</td></tr>)}</tbody></table></div>
      : <p className="mt-1 text-muted-foreground">Each person&apos;s pay is shown to people who manage HR in this company.</p>}
  </div>;
}

function SalariesCard({ list }: { list: WithMoney[] }) {
  const { handlesMoney } = useRoles();
  const [posted, setPosted] = React.useState<Record<string, boolean>>({});
  const [open, setOpen] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const shown = list.filter((item) => item.payroll && (item.payroll.posted || n(item.payroll.fromHr) > 0));
  if (shown.length === 0) return null;
  const post = async (item: WithMoney) => {
    setBusy(item.id);
    try { await api(`/portfolio/companies/${item.id}/payroll`, { method: "POST", body: JSON.stringify({ month: item.payroll!.month }) }); setPosted((current) => ({ ...current, [item.id]: true })); toast.success(`${item.payroll!.label} payroll run and posted for ${item.name}. Reload to see profit and TDS with it.`); }
    catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };
  return <SectionCard title="Payroll and salaries in the books" description="Running a finished month works out each person's pay for the days worked and what is deducted from it: provident fund, ESI, professional tax by state, and TDS under the new tax regime, spread over the year so it adds up to the year's tax by March. Posting keeps those payslips and records the salaries and the TDS in the books, once. A calculation, not tax advice: your accountant should confirm special cases.">
    <ul className="flex flex-col divide-y divide-border">{shown.map((item) => { const pay = item.payroll!; const done = pay.posted ?? (posted[item.id] ? pay.fromHr : null); return <li key={item.id} className="flex flex-wrap items-center gap-3 py-2.5 text-sm first:pt-0 last:pb-0">
      <Badge variant={done ? "success" : "warning"}>{done ? "Posted" : "Not posted"}</Badge>
      <span className="min-w-0 flex-1"><span className="font-medium">{item.name}</span> <span className="text-muted-foreground">· {pay.label} · {done ? `${inr(n(done))} posted` : `${inr(n(pay.fromHr))} from HR's salaries today`}</span></span>
      {handlesMoney(item) && <span className="flex items-center gap-2"><Button size="sm" variant="ghost" onClick={() => setOpen(open === item.id ? null : item.id)}>{open === item.id ? "Hide payroll" : "See payroll"}</Button>{!done && <Button size="sm" variant="outline" disabled={busy === item.id} onClick={() => void post(item)}>Run and post {pay.label}</Button>}</span>}
      {open === item.id && <PayrollDetail key={`${item.id}-${done ? "done" : "open"}`} companyId={item.id} month={pay.month} />}
    </li>; })}</ul>
  </SectionCard>;
}

/** Cash in the bank, per company, from bank statements imported here, and how long it lasts. */
function CashCard({ list }: { list: WithMoney[] }) {
  const { handlesMoney } = useRoles();
  const editable = list.filter((item) => handlesMoney(item));
  const [companyId, setCompanyId] = React.useState(editable[0]?.id ?? "");
  const [account, setAccount] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const withCash = list.filter((item) => item.cash);
  const total = withCash.reduce((sum, item) => sum + n(item.cash!.total), 0);
  const upload = async (file: File) => {
    setBusy(true);
    try {
      const parsed = parseStatement(await file.text());
      if (parsed.rows.length === 0) throw new Error("No lines with a date and an amount were found.");
      const result = await api<{ added: number; skipped: number }>(`/portfolio/companies/${companyId}/bank-statement`, { method: "POST", body: JSON.stringify({ account: account.trim() || file.name.replace(/\.csv$/i, ""), rows: parsed.rows.slice(0, 5000) }) });
      toast.success(`${result.added} lines added${result.skipped ? `, ${result.skipped} already there` : ""}${parsed.skipped ? `; ${parsed.skipped} rows without a date or amount left out` : ""}. Reload to see the cash.`);
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };
  return <SectionCard title="Cash in the bank" description="From bank statements imported here; Janus is not connected to your bank. How long the cash lasts uses the statement's last 90 days of money out less money in.">
    {withCash.length > 0 ? <>
      <p className="mb-3 text-sm"><span className="text-2xl font-semibold tabular-nums">{inr(total)}</span> <span className="text-muted-foreground">across {withCash.length} {withCash.length === 1 ? "company" : "companies"}</span></p>
      <ul className="flex flex-col divide-y divide-border">{withCash.map((item) => { const cash = item.cash!; return <li key={item.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-2.5 text-sm first:pt-0 last:pb-0">
        <span className="font-medium">{item.name}</span>
        <span className="tabular-nums">{cash.total ? inr(n(cash.total)) : "Balance not in the statement"}</span>
        <span className="text-muted-foreground">as of {day(cash.asOf)} · {cash.accounts.map((a) => a.account).join(", ")}</span>
        <span className={`ml-auto ${cash.runwayMonths !== null && cash.runwayMonths < 3 ? "font-medium text-danger" : "text-muted-foreground"}`}>{cash.runwayMonths !== null ? `lasts ${cash.runwayMonths > 36 ? "more than 3 years" : `about ${cash.runwayMonths} months`} at ${inr(n(cash.monthlyBurn))} a month` : "more came in than went out"}</span>
      </li>; })}</ul>
    </> : <p className="text-sm text-muted-foreground">No statement imported yet. Download your account statement as CSV from net banking and add it below.</p>}
    {editable.length > 0 && <div className="mt-4 flex flex-wrap items-end gap-2 border-t border-border pt-3">
      <label className="grid gap-1 text-xs text-muted-foreground">Company<select className="h-9 rounded-md border border-input bg-surface-2 px-2 text-sm text-foreground" value={companyId} onChange={(event) => setCompanyId(event.target.value)}>{editable.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="grid gap-1 text-xs text-muted-foreground">Account<input className="h-9 rounded-md border border-input bg-surface-2 px-2 text-sm text-foreground" maxLength={80} placeholder="HDFC current 1234" value={account} onChange={(event) => setAccount(event.target.value)} /></label>
      <label className={`inline-flex h-9 cursor-pointer items-center rounded-md border border-border px-3 text-sm ${busy ? "opacity-50" : ""}`}>Import statement (CSV)<input type="file" accept=".csv,text/csv" className="sr-only" disabled={busy || !companyId} onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ""; if (file) void upload(file); }} /></label>
    </div>}
  </SectionCard>;
}

/** TDS left to deposit: by when, or once past it how late and the interest so far (1.5% for
 * each month or part of a month it is late, under section 201(1A)). */
function lateTds(left: number, dueOn: string) {
  const late = Math.floor((Date.parse(todayIst()) - Date.parse(dueOn)) / 86_400_000);
  if (late <= 0) return `${inr(left)} to deposit by ${day(dueOn)}`;
  return `${inr(left)} not deposited, ${late} day${late === 1 ? "" : "s"} late, interest about ${inr(Math.round(left * 0.015 * Math.ceil(late / 30)))}`;
}

/** Last month's TDS per company: deducted on supplier bills and salaries, against the challan
 * recorded with its TDS payment in Compliance. */
function TdsCard({ list }: { list: WithMoney[] }) {
  const withTds = list.filter((item) => item.tds);
  if (withTds.length === 0) return null;
  return <SectionCard title="TDS to deposit" description="TDS deducted last month from supplier bills (by section) and from salaries posted, against the challan recorded with the month's TDS payment in Compliance. Due by the 7th, or 30 April for March.">
    <ul className="flex flex-col divide-y divide-border">{withTds.map((item) => { const tds = item.tds!; const left = n(tds.toDeposit); return <li key={item.id} className="flex flex-col gap-1 py-3 text-sm first:pt-0 last:pb-0">
      <p className="flex flex-wrap items-baseline justify-between gap-2"><span className="font-medium">{item.name} · {tds.label}</span><span className={`tabular-nums font-medium ${left > 0 ? "text-danger" : "text-success"}`}>{left > 0 ? lateTds(left, tds.dueOn) : n(tds.deducted) > 0 ? "Deposited" : "None deducted"}</span></p>
      <p className="text-xs text-muted-foreground">{inr(n(tds.deducted))} deducted: {inr(n(tds.onBills))} on bills{Object.keys(tds.bySection).length ? ` (${Object.entries(tds.bySection).map(([code, value]) => `${code} ${inr(n(value))}`).join(", ")})` : ""}, {inr(n(tds.onSalaries))} on salaries · {tds.deposited !== null ? `${inr(n(tds.deposited))} deposited` : "no challan recorded yet"}</p>
      {!tds.salariesPosted && <p className="text-xs text-warning">{tds.label} salaries are not posted, so TDS on them is not counted yet.</p>}
    </li>; })}</ul>
  </SectionCard>;
}

/** What customers owed and what was owed to suppliers when a company moved to Janus, from the
 * old system's outstanding reports. They become opening invoices and bills: owed, aged and paid
 * like any other, never sales or costs. */
function OpeningCard({ list }: { list: WithMoney[] }) {
  const { handlesMoney } = useRoles();
  const editable = list.filter((item) => handlesMoney(item) && item.recordsBills);
  const [companyId, setCompanyId] = React.useState(editable[0]?.id ?? "");
  const [asOf, setAsOf] = React.useState("");
  const [rows, setRows] = React.useState<{ customers: OpeningRow[]; suppliers: OpeningRow[] }>({ customers: [], suppliers: [] });
  const [busy, setBusy] = React.useState(false);
  const recorded = usePortfolioApi<OpeningBalance[]>(companyId ? `/portfolio/companies/${companyId}/opening-balances` : null);
  if (editable.length === 0) return null;
  const read = async (file: File, side: "customers" | "suppliers") => {
    try { const parsed = parseOpening(await file.text()); setRows((current) => ({ ...current, [side]: parsed.rows })); toast.success(`${parsed.rows.length} ${side} read${parsed.skipped ? `; ${parsed.skipped} rows left out (totals or blank)` : ""}.`); }
    catch (error) { toast.error(message(error)); }
  };
  const total = (side: OpeningRow[]) => side.reduce((sum, row) => sum + Number(row.amount), 0);
  const save = async () => {
    setBusy(true);
    try {
      const result = await api<{ invoices: number; bills: number }>(`/portfolio/companies/${companyId}/opening-balances`, { method: "POST", body: JSON.stringify({ asOf, customers: rows.customers.map(({ name, amount, dueOn }) => ({ name, amount, dueOn })), suppliers: rows.suppliers.map(({ name, amount, dueOn }) => ({ name, amount, dueOn })) }) });
      toast.success(`${result.invoices} customer and ${result.bills} supplier balances recorded. Reload to see them in what is owed.`);
      setRows({ customers: [], suppliers: [] });
      recorded.reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };
  const upload = (side: "customers" | "suppliers", label: string) => <label className="inline-flex h-9 cursor-pointer items-center rounded-md border border-border px-3 text-sm">{label}<input type="file" accept=".csv,text/csv" className="sr-only" onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ""; if (file) void read(file, side); }} /></label>;
  return <SectionCard title="Opening balances" description="What customers owed you and what you owed suppliers on the day a company moved to Janus, from your old system's outstanding reports (Tally's Bills Receivable and Bills Payable, or Zoho's aged balances) saved as CSV. They are recorded in Finance as opening invoices and bills: owed, aged and paid like any other, but never counted as sales, costs or GST. Recording the same party twice for one day changes nothing.">
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-xs text-muted-foreground">Company<select className="h-9 rounded-md border border-input bg-surface-2 px-2 text-sm text-foreground" value={companyId} onChange={(event) => setCompanyId(event.target.value)}>{editable.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="grid gap-1 text-xs text-muted-foreground">Moved to Janus on<input type="date" className="h-9 rounded-md border border-input bg-surface-2 px-2 text-sm text-foreground" max={new Date().toISOString().slice(0, 10)} value={asOf} onChange={(event) => setAsOf(event.target.value)} /></label>
      {upload("customers", "Customers who owe you (CSV)")}
      {upload("suppliers", "Suppliers you owe (CSV)")}
    </div>
    {(rows.customers.length > 0 || rows.suppliers.length > 0) && <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
      <span>{rows.customers.length} customers owing {inr(total(rows.customers))} · {rows.suppliers.length} suppliers owed {inr(total(rows.suppliers))}</span>
      <Button size="sm" disabled={busy || !asOf || !companyId} onClick={() => void save()}>Record opening balances</Button>
      {!asOf && <span className="text-xs text-warning">Choose the day the company moved to Janus.</span>}
    </div>}
    {recorded.data && recorded.data.length > 0 && <div className="mt-4 grid gap-2">
      <p className="text-xs text-muted-foreground">Recorded for {editable.find((item) => item.id === companyId)?.name}. Correct a wrong name, amount or due day here. A balance can be removed only while nothing has been paid or credited against it; after that, settle it instead. Changes show in what is owed after a reload.</p>
      <ul className="divide-y divide-border rounded-md border border-border">
        {recorded.data.map((row) => <OpeningLine key={row.id} companyId={companyId} row={row} onSaved={recorded.reload} />)}
      </ul>
    </div>}
    {recorded.error && <p className="mt-3 text-xs text-destructive">{recorded.error}</p>}
  </SectionCard>;
}

type OpeningBalance = { id: string; kind: "customer" | "supplier"; name: string; asOf: string; dueOn: string; amount: string; settled: string; removable: boolean };

function OpeningLine({ companyId, row, onSaved }: { companyId: string; row: OpeningBalance; onSaved: () => void }) {
  const [editing, setEditing] = React.useState(false);
  const [name, setName] = React.useState(row.name);
  const [amount, setAmount] = React.useState(row.amount);
  const [dueOn, setDueOn] = React.useState(row.dueOn);
  const [busy, setBusy] = React.useState(false);
  const url = `/portfolio/companies/${companyId}/opening-balances/${row.id}`;
  const settled = Number(row.settled);
  const save = async () => {
    setBusy(true);
    try { await api(url, { method: "PATCH", body: JSON.stringify({ name, amount, dueOn }) }); toast.success("Opening balance corrected."); setEditing(false); onSaved(); }
    catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };
  const remove = async () => {
    if (!window.confirm(`Remove the opening balance for ${row.name}?`)) return;
    setBusy(true);
    try { await api(url, { method: "DELETE" }); toast.success("Opening balance removed."); onSaved(); }
    catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };
  const field = "h-8 rounded-md border border-input bg-surface-2 px-2 text-sm text-foreground";
  return <li className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 text-sm">
    {editing ? <>
      <label className="grid gap-0.5 text-xs text-muted-foreground">Name<input className={field} value={name} maxLength={160} onChange={(event) => setName(event.target.value)} /></label>
      <label className="grid gap-0.5 text-xs text-muted-foreground">Amount (₹)<input className={`${field} w-32`} inputMode="decimal" value={amount} onChange={(event) => setAmount(event.target.value)} />{amount && !/^\d{1,13}(\.\d{1,2})?$/.test(amount) && <span className="text-danger">Enter a valid amount</span>}</label>
      <label className="grid gap-0.5 text-xs text-muted-foreground">Due on<input type="date" className={field} min={row.asOf} value={dueOn} onChange={(event) => setDueOn(event.target.value)} /></label>
      <div className="flex gap-2 self-end">
        <Button size="sm" disabled={busy || name.trim().length < 2 || !/^\d{1,13}(\.\d{1,2})?$/.test(amount) || !dueOn} onClick={() => void save()}>Save</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => { setEditing(false); setName(row.name); setAmount(row.amount); setDueOn(row.dueOn); }}>Cancel</Button>
      </div>
      {settled > 0 && <span className="basis-full text-xs text-muted-foreground">{inr(settled)} is already paid or credited, so the amount cannot go below that.</span>}
    </> : <>
      <span className="min-w-40 flex-1"><span className="font-medium">{row.name}</span> <Badge variant="outline" className="ml-1">{row.kind === "customer" ? "owes you" : "you owe"}</Badge></span>
      <span className="tabular-nums">{inr(Number(row.amount))}</span>
      <span className="text-xs text-muted-foreground">{settled >= Number(row.amount) ? "paid in full · " : settled > 0 ? `${inr(settled)} settled · ` : ""}due {day(row.dueOn)}</span>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => setEditing(true)}>Change</Button>
        {row.removable && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void remove()}>Remove</Button>}
      </div>
    </>}
  </li>;
}
