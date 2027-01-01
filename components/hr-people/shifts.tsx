"use client";
import * as React from "react";
import { toast } from "sonner";
import { Plus } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { whenSaved } from "@/lib/stores/hr-server-sync";
import { canManageHr } from "@/lib/hr/people-access";
import { HrEmpty, HrField, HrModal, HrPanel, HrSample, HrStats, HrStatus, HrTable, hrCell, hrDate, hrInputClass, hrToday } from "@/components/hr-people/operations-ui";
import type { HrDemoRole, HrEmployee, HrRosterRow, HrShift, HrShiftSwap } from "@/lib/types";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const colors: Record<string, string> = { morning: "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300", day: "bg-accent-muted text-accent", evening: "bg-purple-100 text-purple-800 dark:bg-purple-900/30 dark:text-purple-300", night: "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200", off: "bg-surface-2 text-muted-foreground" };

/** The shifts a company starts with, until HR changes them. */
function usualShifts(): HrShift[] {
  return [
    { id: "morning", name: "Morning", start: "06:00", end: "14:00", grace: 15, overtimeAfter: 8, color: "morning" },
    { id: "day", name: "Day / General", start: "09:00", end: "18:00", grace: 10, overtimeAfter: 9, color: "day" },
    { id: "evening", name: "Evening", start: "14:00", end: "22:00", grace: 15, overtimeAfter: 8, color: "evening" },
    { id: "night", name: "Night", start: "22:00", end: "06:00", grace: 15, overtimeAfter: 8, color: "night" },
  ];
}

const sampleRoster = (ids: string[]): HrRosterRow[] => ids.map((id, i) => ({ id, days: DAYS.map((_, d) => ((d + i) % 7 === 6 ? null : ["day", "day", "morning", "evening", "night"][i % 5])) }));
function sampleSwaps(people: HrEmployee[]): HrShiftSwap[] {
  if (people.length < 4) return [];
  const swap = (id: string, a: number, b: number, shiftFrom: string, shiftTo: string, status: HrShiftSwap["status"]): HrShiftSwap => ({ id, employeeId: people[a].id, fromName: people[a].name, toId: people[b].id, toName: people[b].name, date: hrToday(), shiftFrom, shiftTo, status, requestedAt: hrToday() });
  return [swap("swap-1", 2, 3, "morning", "day", "pending"), swap("swap-2", 0, 1, "day", "evening", "approved")];
}

/** Monday first. */
const weekday = (day: string) => (new Date(`${day}T12:00:00`).getDay() + 6) % 7;
function weekOf(day: string): string[] {
  const monday = new Date(`${day}T12:00:00`);
  monday.setDate(monday.getDate() - weekday(day));
  return DAYS.map((_, i) => { const next = new Date(monday); next.setDate(monday.getDate() + i); return next.toLocaleDateString("en-CA"); });
}
const OFF = "off";
/** Someone's shift on a date: their week in the roster, unless an approved swap changes that one day. */
function shiftOn(personId: string, date: string, roster: HrRosterRow[], swaps: HrShiftSwap[]): { id: string; swapped: boolean } {
  const swap = swaps.find((item) => item.status === "approved" && item.date === date && (item.employeeId === personId || item.toId === personId));
  if (swap) return { id: swap.employeeId === personId ? swap.shiftTo : swap.shiftFrom, swapped: true };
  return { id: roster.find((row) => row.id === personId)?.days[weekday(date)] ?? OFF, swapped: false };
}

export function HrShiftsView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const employees = useHrPeopleStore((s) => s.employees).filter((e) => e.status !== "archived");
  const { shifts: ownShifts, roster: saved, shiftSwaps, put, saveShifts, log } = useHrOperationsStore();
  const shifts = ownShifts?.length ? ownShifts : usualShifts();
  const sample = !saved.length;
  const roster = sample ? sampleRoster(employees.map((e) => e.id)) : saved;
  const swaps = sample && !shiftSwaps.length ? sampleSwaps(employees) : shiftSwaps;
  const sampleSwap = swaps !== shiftSwaps;
  const week = weekOf(hrToday());
  const me = employees.find((item) => item.id === actorId);
  const [asking, setAsking] = React.useState(false);
  const [editing, setEditing] = React.useState<HrShift | null>(null);
  const [adding, setAdding] = React.useState(false);
  const [tab, setTab] = React.useState<"roster" | "shifts" | "swaps">("roster");
  const hr = canManageHr(role);

  const nightCount = roster.reduce((sum, row) => sum + row.days.filter((day) => day === "night").length, 0);
  const assigned = roster.filter((row) => row.days.some(Boolean)).length;
  const team = new Set(employees.filter((e) => hr || e.managerId === actorId).map((e) => e.id));
  const canDecide = (swap: HrShiftSwap) => !sampleSwap && swap.status === "pending" && team.has(swap.employeeId) && (swap.employeeId !== actorId || role === "owner");
  const pending = swaps.filter((s) => s.status === "pending").length;
  const shiftName = (id: string) => (id === OFF ? "Off" : shifts.find((item) => item.id === id)?.name ?? "A removed shift");

  function assignShift(empId: string, day: number) {
    if (!hr || sample) return;
    const row = saved.find((item) => item.id === empId) ?? { id: empId, days: DAYS.map(() => null) };
    const choices = [...shifts.map((item) => item.id), null];
    const next = choices[(choices.indexOf(row.days[day] ?? null) + 1) % choices.length];
    put("roster", { ...row, days: DAYS.map((_, i) => (i === day ? next : row.days[i] ?? null)) });
  }
  function startRoster(rows: HrRosterRow[]) {
    for (const row of rows) put("roster", row);
    if (rows.length) void whenSaved("roster", rows[rows.length - 1].id, () => toast.success("Roster saved. Click a cell to change a shift."));
  }

  function decideSwap(swap: HrShiftSwap, status: "approved" | "rejected") {
    put("shiftSwaps", { ...swap, status });
    void whenSaved("shift_swap", swap.id, () => { log({ recordId: swap.id, actorId, action: status, reason: `${swap.fromName} and ${swap.toName}, ${hrDate(swap.date)}` }); toast.success(status === "approved" ? `Swap approved for ${hrDate(swap.date)}` : "Swap rejected"); });
  }

  function saveShift(def: HrShift) {
    saveShifts(shifts.some((item) => item.id === def.id) ? shifts.map((item) => (item.id === def.id ? def : item)) : [...shifts, def]);
    setEditing(null); setAdding(false);
    toast.success("Shift saved");
  }

  return <div className="space-y-5">
    {sample && <HrSample><span className="flex flex-wrap items-center justify-between gap-2"><span>{hr ? "This roster is made up. Start with one of these and change it, and your own replaces it." : "This roster is made up, to show how the page looks. HR has not made one yet."}</span>{hr && employees.length > 0 && <span className="flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={() => startRoster(employees.map((e) => ({ id: e.id, days: DAYS.map((_, d) => (d < 5 ? "day" : null)) })))}>Day shift for everyone</Button><Button size="sm" variant="outline" onClick={() => startRoster(roster)}>Use this roster</Button></span>}</span></HrSample>}
    <HrStats items={[{ label: "Shifts defined", value: shifts.length, hint: "Active shift patterns" }, { label: "On roster", value: assigned, hint: `of ${employees.length} employees` }, { label: "Swap requests", value: pending, hint: pending ? "Pending approval" : "No pending" }, { label: "Night shift", value: nightCount, hint: "Assignments in a week" }]} />

    <div className="flex gap-1 border-b border-border">{(["roster", "shifts", "swaps"] as const).map((t) => <button key={t} type="button" onClick={() => setTab(t)} className={`px-4 py-2 text-sm capitalize ${tab === t ? "border-b-2 border-accent font-medium" : "text-muted-foreground"}`}>{t === "swaps" ? `Swaps${pending ? ` (${pending})` : ""}` : t}</button>)}</div>

    {tab === "roster" && <HrPanel title="Weekly roster" description={`${hr && !sample ? "Click a cell to change a shift. " : ""}The same every week; ↔ marks a day swapped this week.`}>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[700px] text-sm"><thead className="border-b border-border bg-surface-2"><tr><th className="px-4 py-2 text-left text-xs font-medium text-muted-foreground">Employee</th>{DAYS.map((d, i) => <th key={d} className="px-2 py-2 text-center text-xs font-medium text-muted-foreground">{d} {Number(week[i].slice(8))}</th>)}</tr></thead>
        <tbody className="divide-y divide-border">{employees.map((emp) => <tr key={emp.id}>
          <td className="px-4 py-2"><p className="font-medium text-sm">{emp.name}</p><p className="text-xs text-muted-foreground">{emp.department}</p></td>
          {DAYS.map((_, d) => {
            const now = shiftOn(emp.id, week[d], roster, sampleSwap ? [] : swaps);
            const shift = shifts.find((s) => s.id === now.id);
            const c = shift ? colors[shift.color] ?? colors.day : colors.off;
            const editable = hr && !sample;
            return <td key={d} className="px-1 py-1 text-center">
              <button type="button" disabled={!editable} onClick={() => assignShift(emp.id, d)} aria-label={`${emp.name}, ${DAYS[d]}: ${shift?.name ?? "Off"}${now.swapped ? ", swapped this week" : ""}`} className={`w-full px-2 py-1.5 text-xs font-medium ${c} ${editable ? "cursor-pointer hover:opacity-80" : ""}`}>{shift ? shift.name.split(/[\s/]/)[0] : "Off"}{now.swapped ? " ↔" : ""}</button>
            </td>;
          })}
        </tr>)}</tbody></table>
      </div>
      <div className="flex flex-wrap gap-3 border-t border-border px-5 py-3 text-[10px] text-muted-foreground">{shifts.map((s) => <span key={s.id} className="flex items-center gap-1.5"><i className={`inline-block size-2.5 ${colors[s.color]?.split(" ")[0] ?? "bg-accent-muted"}`} />{s.name} ({s.start}–{s.end})</span>)}<span className="flex items-center gap-1.5"><i className="size-2.5 bg-surface-2 border border-border" />Weekly off</span></div>
    </HrPanel>}

    {tab === "shifts" && <HrPanel title="Shift definitions" description="Define working shifts with start/end times, grace period and overtime rules." actions={hr ? <Button size="sm" onClick={() => { setAdding(true); setEditing({ id: `shift-${crypto.randomUUID().slice(0, 6)}`, name: "", start: "09:00", end: "18:00", grace: 10, overtimeAfter: 9, color: "day" }); }}><Plus className="mr-1 size-3.5" />Add shift</Button> : undefined}>
      {shifts.length ? <HrTable headings={["Shift", "Hours", "Grace", "OT after", "Assigned", ""]}>
        {shifts.map((s) => { const count = new Set(roster.filter((row) => row.days.includes(s.id)).map((row) => row.id)).size; return <tr key={s.id}>
          <td className={hrCell}><div className="flex items-center gap-2"><i className={`size-3 ${colors[s.color]?.split(" ")[0] ?? "bg-accent-muted"}`} /><span className="font-medium">{s.name}</span></div></td>
          <td className={hrCell}>{s.start} – {s.end}</td>
          <td className={hrCell}>{s.grace} min</td>
          <td className={hrCell}>{s.overtimeAfter}h</td>
          <td className={hrCell}><Badge variant="neutral">{count} {count === 1 ? "employee" : "employees"}</Badge></td>
          <td className={hrCell}>{hr && <Button size="sm" variant="outline" onClick={() => setEditing(s)}>Edit</Button>}</td>
        </tr>; })}
      </HrTable> : <HrEmpty>No shifts defined yet.</HrEmpty>}
    </HrPanel>}

    {tab === "swaps" && <HrPanel title="Shift swap requests" description="Ask to swap one day with a colleague. Your manager or HR approves it." actions={!sample && me ? <Button size="sm" onClick={() => setAsking(true)}><Plus className="mr-1 size-3.5" />Ask for a swap</Button> : undefined}>
      {swaps.length ? <HrTable headings={["From", "To", "Date", "Swap", "Status", ""]}>
        {swaps.map((s) => <tr key={s.id}>
          <td className={hrCell}><p className="font-medium">{s.fromName}</p><p className="text-xs text-muted-foreground">{shiftName(s.shiftFrom)}</p></td>
          <td className={hrCell}><p className="font-medium">{s.toName}</p><p className="text-xs text-muted-foreground">{shiftName(s.shiftTo)}</p></td>
          <td className={hrCell}>{hrDate(s.date)}</td>
          <td className={hrCell}><span className="text-xs">{shiftName(s.shiftFrom)} ↔ {shiftName(s.shiftTo)}</span></td>
          <td className={hrCell}><HrStatus status={s.status} /></td>
          <td className={hrCell}>{canDecide(s) && <div className="flex gap-1"><Button size="sm" onClick={() => decideSwap(s, "approved")}>Approve</Button><Button size="sm" variant="outline" onClick={() => decideSwap(s, "rejected")}>Reject</Button></div>}</td>
        </tr>)}
      </HrTable> : <HrEmpty>No swap requests.</HrEmpty>}
    </HrPanel>}

    {asking && me && <SwapDialog me={me} people={employees} shiftOf={(id, date) => shiftOn(id, date, roster, swaps).id} nameOf={shiftName} onClose={() => setAsking(false)} onAsk={(swap) => { put("shiftSwaps", swap); setAsking(false); void whenSaved("shift_swap", swap.id, () => toast.success("Swap request sent")); }} />}
    {(editing || adding) && editing && <ShiftDialog def={editing} onSave={saveShift} onClose={() => { setEditing(null); setAdding(false); }} />}
  </div>;
}

function ShiftDialog({ def, onSave, onClose }: { def: HrShift; onSave: (s: HrShift) => void; onClose: () => void }) {
  const [name, setName] = React.useState(def.name);
  const [start, setStart] = React.useState(def.start);
  const [end, setEnd] = React.useState(def.end);
  const [grace, setGrace] = React.useState(String(def.grace));
  const [ot, setOt] = React.useState(String(def.overtimeAfter));
  const [color, setColor] = React.useState(def.color);
  const error = !name.trim() ? "Name is required" : "";

  return <HrModal open onOpenChange={(open) => !open && onClose()} title={def.name ? `Edit ${def.name}` : "New shift"} description="Define working hours, grace period and overtime threshold.">
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!error) onSave({ ...def, name: name.trim(), start, end, grace: Number(grace) || 10, overtimeAfter: Number(ot) || 8, color }); }}>
      <HrField label="Shift name"><Input required maxLength={40} value={name} onChange={(e) => setName(e.target.value)} className="rounded-none" placeholder="e.g. Night" /></HrField>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Start time"><Input type="time" value={start} onChange={(e) => setStart(e.target.value)} className="rounded-none" /></HrField>
        <HrField label="End time"><Input type="time" value={end} onChange={(e) => setEnd(e.target.value)} className="rounded-none" /></HrField>
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        <HrField label="Grace (minutes)"><Input type="number" min={0} max={60} value={grace} onChange={(e) => setGrace(e.target.value)} className="rounded-none" /></HrField>
        <HrField label="OT after (hours)"><Input type="number" min={1} max={24} step={0.5} value={ot} onChange={(e) => setOt(e.target.value)} className="rounded-none" /></HrField>
        <HrField label="Color"><select className={hrInputClass} value={color} onChange={(e) => setColor(e.target.value)}>{Object.keys(colors).filter((c) => c !== "off").map((c) => <option key={c} value={c}>{c}</option>)}</select></HrField>
      </div>
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={Boolean(error)}>{def.name ? "Save" : "Add shift"}</Button></div>
    </form>
  </HrModal>;
}

function SwapDialog({ me, people, shiftOf, nameOf, onAsk, onClose }: { me: HrEmployee; people: HrEmployee[]; shiftOf: (id: string, date: string) => string; nameOf: (id: string) => string; onAsk: (swap: HrShiftSwap) => void; onClose: () => void }) {
  const others = people.filter((item) => item.id !== me.id);
  const [toId, setToId] = React.useState(others[0]?.id ?? "");
  const [date, setDate] = React.useState(hrToday());
  const other = others.find((item) => item.id === toId);
  const mine = date ? shiftOf(me.id, date) : OFF;
  const theirs = other && date ? shiftOf(other.id, date) : OFF;
  const error = !other ? "There is no colleague to swap with." : !date || date < hrToday() ? "Choose today or a later day." : mine === theirs ? "You both have the same shift that day." : "";
  return <HrModal open onOpenChange={(open) => !open && onClose()} title="Ask for a shift swap" description="For one day. Agree it with your colleague first.">
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (!error && other) onAsk({ id: `swap-${crypto.randomUUID()}`, employeeId: me.id, fromName: me.name, toId: other.id, toName: other.name, date, shiftFrom: mine, shiftTo: theirs, status: "pending", requestedAt: hrToday() }); }}>
      <div className="grid gap-4 sm:grid-cols-2">
        <HrField label="Colleague"><select className={hrInputClass} value={toId} onChange={(event) => setToId(event.target.value)}>{others.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></HrField>
        <HrField label="Date"><Input type="date" min={hrToday()} value={date} onChange={(event) => setDate(event.target.value)} className="rounded-none" /></HrField>
      </div>
      {other && <p className="border border-border p-3 text-sm">You: {nameOf(mine)} → <strong>{nameOf(theirs)}</strong><br />{other.name}: {nameOf(theirs)} → <strong>{nameOf(mine)}</strong></p>}
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button disabled={Boolean(error)}>Ask for the swap</Button></div>
    </form>
  </HrModal>;
}
