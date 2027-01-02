"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { message } from "@/lib/api/client";
import { fyOf } from "@/lib/hr/filings";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { canManageHr } from "@/lib/hr/people-access";
import { recordFiling, removeFiling, useRecentFilings, type StatutoryFiling } from "@/lib/hr/payroll-api";
import { HrEmpty, HrField, HrModal, HrPanel, HrStats, HrStatus, hrDate, hrMoney, hrToday } from "@/components/hr-people/operations-ui";
import type { HrDemoRole } from "@/lib/types";
import { formatDate } from "@/lib/format";

const monthLabel = (key: string) => formatDate(`${key}-01`, { month: "long", year: "numeric" });

/** Filings from the company's one register, with recording one and taking it back. `locked`, when given, names each row's month and says which amounts can still change. */
export function FilingRows({ filings, manager, onChange, locked }: { filings: StatutoryFiling[]; manager: boolean; onChange: () => void; locked?: string[] }) {
  const [filing, setFiling] = React.useState<StatutoryFiling | null>(null);
  const [undo, setUndo] = React.useState<StatutoryFiling | null>(null);
  const amount = (item: StatutoryFiling) => !item.amount ? "" : ` · ${locked && !locked.includes(item.month) ? "about " : ""}${hrMoney(item.amount)}`;
  return <><div className="divide-y divide-border">{filings.map((item) => <div key={item.key} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-sm">
    <div className="min-w-0"><p className="font-medium">{item.label}{locked && `, ${monthLabel(item.month)}`}{amount(item)}</p><p className="text-xs text-muted-foreground">{item.filedOn ? [`Filed ${hrDate(item.filedOn)}${item.filedBy ? ` by ${item.filedBy}` : ""}`, item.paid !== null && `paid ${hrMoney(item.paid)}`, item.acknowledgement && `ref. ${item.acknowledgement}`].filter(Boolean).join(" · ") : `Due ${hrDate(item.dueOn)}`}</p></div>
    <div className="flex items-center gap-2"><HrStatus status={item.status} />{manager && (item.status === "filed" ? <Button size="sm" variant="ghost" onClick={() => setUndo(item)}>Undo</Button> : <Button size="sm" variant="outline" onClick={() => setFiling(item)}>Record filing</Button>)}</div>
  </div>)}</div>
  {filing && <FilingDialog filing={filing} onClose={() => setFiling(null)} onDone={() => { setFiling(null); onChange(); }} />}
  {undo && <UndoDialog filing={undo} onClose={() => setUndo(null)} onDone={() => { setUndo(null); onChange(); }} />}</>;
}

/** HR Compliance: every payroll filing of the last year in one list, from the register the Statutory page and the Portfolio show. */
export function HrComplianceView({ role }: { role: HrDemoRole }) {
  const older = useHrPeopleStore((state) => state.complianceItems);
  const { data, error, loading, reload } = useRecentFilings();
  const manager = canManageHr(role);
  const filings = data?.filings ?? [];
  const open = filings.filter((item) => item.status !== "filed");
  const done = filings.filter((item) => item.status === "filed").sort((a, b) => b.filedOn!.localeCompare(a.filedOn!));
  const late = open.filter((item) => item.status === "overdue"), soon = open.filter((item) => item.status === "due_soon");
  const count = (items: StatutoryFiling[]) => `${items.length} ${items.length === 1 ? "filing" : "filings"}`;
  return <div className="space-y-5">
    {data && <HrStats items={[
      { label: "Overdue", value: late.length, hint: late.length ? `Oldest due ${hrDate(late[0].dueOn)}` : "Nothing is late" },
      { label: "Due in 7 days", value: soon.length, hint: soon.length ? `Next on ${hrDate(soon[0].dueOn)}` : "Nothing due this week" },
      { label: "To file", value: open.length, hint: open.length ? "Late, due and upcoming" : "All recorded" },
      { label: "Filed", value: done.length, hint: "Recorded for the last 12 months" },
    ]} />}
    <HrPanel title="HR compliance calendar" description="PF, ESI, professional tax and TDS on salaries, from each month's payroll. Standard due dates; confirm them with your accountant. Record each one after you file it on the government portal." actions={<Link href="/workspace/hr-people?view=statutory" className="text-sm text-accent hover:underline">Amounts and return files</Link>}>
      {!data ? <HrEmpty>{loading ? "Reading the filing register…" : <>{error} <button type="button" className="text-accent underline" onClick={reload}>Try again</button></>}</HrEmpty>
        : open.length ? <FilingRows filings={open} manager={manager} onChange={reload} locked={data.lockedMonths} />
        : <HrEmpty>{done.length ? "Every filing due is recorded as filed." : "Nothing to file yet. Filings appear here once people have pay on record."}</HrEmpty>}
    </HrPanel>
    {data && done.length > 0 && <HrPanel title="Filed" description={`${count(done)} recorded. The Portfolio's compliance calendar shows the same records.`}><FilingRows filings={done} manager={manager} onChange={reload} locked={data.lockedMonths} /></HrPanel>}
    {older.length > 0 && <HrPanel title="Earlier checklist" description="Kept from before filings had one register. These no longer change."><div className="divide-y divide-border">{older.map((item) => <div key={item.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-sm"><div className="min-w-0"><p className="font-medium">{item.title}</p><p className="text-xs text-muted-foreground">{item.jurisdiction} · due {hrDate(item.dueAt)} · Owner: {item.ownerName}</p><p className="mt-1 text-xs text-muted-foreground">{item.detail}</p></div><HrStatus status={item.status} /></div>)}</div></HrPanel>}
    <HrPanel title="Compliance controls" description="How filings and payroll are kept."><dl className="grid gap-3 p-5 text-sm sm:grid-cols-3">{[["Financial year", `${fyOf(hrToday())} (1 Apr – 31 Mar)`], ["Payroll review", "Approved by someone in HR before it is locked"], ["Filing records", "Every record and undo is in the audit log"]].map(([label, value]) => <div key={label} className="border border-border p-3"><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 font-medium">{value}</dd></div>)}</dl></HrPanel>
  </div>;
}

function FilingDialog({ filing, onClose, onDone }: { filing: StatutoryFiling; onClose: () => void; onDone: () => void }) {
  const tds = filing.key.startsWith("tds_");
  const today = hrToday();
  const [day, setDay] = React.useState(today);
  const [reference, setReference] = React.useState("");
  const [paid, setPaid] = React.useState(tds ? "" : String(filing.amount));
  const [busy, setBusy] = React.useState(false);
  const amount = paid.trim() === "" ? null : Number(paid);
  const problem = !day || day > today || day < `${filing.month}-01` ? "Choose the day you filed it, up to today." : amount !== null && (!Number.isInteger(amount) || amount < 0) ? "Enter the amount in whole rupees." : "";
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
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={`Record ${filing.label}`} description={`For ${monthLabel(filing.month)}. Janus does not file it for you: record it once it is done on the government portal.`}>
    <form className="space-y-4" onSubmit={save}>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Filed on"><Input required type="date" min={`${filing.month}-01`} max={today} value={day} onChange={(event) => setDay(event.target.value)} className="rounded-none" /></HrField>
        <HrField label="Amount paid (₹) · optional"><Input type="number" min={0} step={1} inputMode="numeric" value={paid} onChange={(event) => setPaid(event.target.value)} className="rounded-none" /></HrField>
        <HrField label="Challan or reference number · optional"><Input maxLength={60} value={reference} onChange={(event) => setReference(event.target.value)} className="rounded-none" /></HrField>
      </div>
      {tds && <p className="text-xs text-muted-foreground">{hrMoney(filing.amount)} is the TDS on salaries. If TDS on supplier bills was deposited too, enter the total: this record covers the company&apos;s whole TDS for the month.</p>}
      {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={busy || Boolean(problem)}>Record filing</Button></div>
    </form>
  </HrModal>;
}

function UndoDialog({ filing, onClose, onDone }: { filing: StatutoryFiling; onClose: () => void; onDone: () => void }) {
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
  return <HrModal open onOpenChange={(value) => !value && onClose()} title={`Undo ${filing.label}?`} description={`Its date, amount and reference for ${monthLabel(filing.month)} are removed, here and in the Portfolio. The audit log keeps that you did this.`}>
    <div className="flex justify-end gap-2"><Button variant="outline" onClick={onClose}>Cancel</Button><Button disabled={busy} onClick={remove}>Undo filing</Button></div>
  </HrModal>;
}
