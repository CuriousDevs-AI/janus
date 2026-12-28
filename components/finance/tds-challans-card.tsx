"use client";

import * as React from "react";
import { toast } from "sonner";
import { useSession } from "@/components/auth/session-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { challanRows, type ChallanRow, type ChallanStatus } from "@/lib/finance/government-numbers";
import { formatDate, formatMoney } from "@/lib/format";
import { can } from "@/lib/permissions";
import { useFinanceStore } from "@/lib/stores/finance-store";
import { todayIso } from "@/lib/today";

const money = (value: number) => formatMoney(value, { decimals: Number.isInteger(value) ? 0 : 2 });
const monthLabel = (month: string) => formatDate(`${month}-01`, { month: "long", year: "numeric" });
const LABELS: Record<ChallanStatus, { text: string; variant: "success" | "warning" | "danger" | "neutral" }> = {
  deposited: { text: "Deposited", variant: "success" },
  "part deposited": { text: "Part deposited", variant: "warning" },
  due: { text: "Due", variant: "neutral" },
  // Janus only knows what was recorded here: the tax may well have been paid.
  overdue: { text: "Not recorded, past due", variant: "danger" },
};

/** TDS deducted per month and section, with the bank challans people recorded for it. */
export function TdsChallansCard({ me }: { me: string }) {
  const canChange = can(useSession(), "billing:manage");
  const bills = useFinanceStore((state) => state.bills);
  const deposits = useFinanceStore((state) => state.tdsDeposits);
  const rows = challanRows(bills, deposits, todayIso());
  const [editing, setEditing] = React.useState<string | null>(null);
  const keyOf = (row: ChallanRow) => `${row.month}|${row.section}`;
  const open = rows.find((row) => keyOf(row) === editing);

  return (
    <Card>
      <CardHeader><CardTitle className="text-base">TDS challans</CardTitle><p className="text-xs text-muted-foreground">TDS is due by the 7th of the next month, and by 30 April for March. Pay it on the income tax portal or at your bank, then record the challan here. Janus does not pay or check it.</p></CardHeader>
      <CardContent className="overflow-x-auto p-0">
        <table className="w-full min-w-[760px] text-sm">
          <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Period</th><th className="px-4 py-2">Section</th><th className="px-4 py-2 text-right">Deducted</th><th className="px-4 py-2 text-right">Deposited</th><th className="px-4 py-2">Due</th><th className="px-4 py-2">BSR code / challan</th><th className="px-4 py-2">Status</th>{canChange && <th className="px-4 py-2"><span className="sr-only">Actions</span></th>}</tr></thead>
          <tbody>
            {rows.length === 0 ? <tr><td colSpan={8} className="px-4 py-6 text-center text-muted-foreground">No TDS deducted yet.</td></tr> : null}
            {rows.map((row) => <tr key={keyOf(row)} className="border-b border-border last:border-0">
              <td className="px-4 py-3 font-medium">{monthLabel(row.month)}</td>
              <td className="px-4 py-3">{row.section}</td>
              <td className="px-4 py-3 text-right tabular-nums">{money(row.deducted)}</td>
              <td className="px-4 py-3 text-right tabular-nums">{row.deposits.length ? money(row.deposited) : "—"}</td>
              <td className="px-4 py-3 text-muted-foreground">{formatDate(row.dueDate)}</td>
              <td className="px-4 py-3 text-xs">{row.deposits.length ? row.deposits.map((deposit) => <span key={deposit.id} className="block"><span className="font-mono">{deposit.bsrCode} / {deposit.challanNo}</span> <span className="text-muted-foreground">{formatDate(deposit.depositDate)}</span></span>) : "—"}</td>
              <td className="px-4 py-3"><Badge variant={LABELS[row.status].variant}>{row.status === "overdue" && row.deposits.length ? "Part recorded, past due" : LABELS[row.status].text}</Badge></td>
              {canChange && <td className="px-4 py-3"><Button size="sm" variant="secondary" aria-label={`${row.status === "deposited" ? "View" : "Record"} deposit, ${monthLabel(row.month)}, ${row.section}`} onClick={() => setEditing(keyOf(row))}>{row.status === "deposited" ? "View" : "Record deposit"}</Button></td>}
            </tr>)}
          </tbody>
        </table>
      </CardContent>
      {open && <DepositDialog key={editing} row={open} me={me} onClose={() => setEditing(null)} />}
    </Card>
  );
}

function DepositDialog({ row, me, onClose }: { row: ChallanRow; me: string; onClose: () => void }) {
  const { recordTdsDeposit, removeTdsDeposit } = useFinanceStore.getState();
  const left = Math.max(0, Math.round((row.deducted - row.deposited) * 100) / 100);
  const [values, setValues] = React.useState({ amount: left ? String(left) : "", depositDate: "", bsrCode: "", challanNo: "" });
  const [error, setError] = React.useState("");
  const [removing, setRemoving] = React.useState<string | null>(null);
  const field = (key: keyof typeof values) => ({ id: `tds-${key}`, value: values[key], onChange: (event: React.ChangeEvent<HTMLInputElement>) => setValues({ ...values, [key]: event.target.value }) });
  function save(event: React.FormEvent) {
    event.preventDefault();
    const problem = recordTdsDeposit({ month: row.month, section: row.section, amount: Number(values.amount), depositDate: values.depositDate, bsrCode: values.bsrCode.trim(), challanNo: values.challanNo.trim() }, me);
    if (problem) return setError(problem);
    toast.success("Deposit recorded");
    onClose();
  }
  function remove(id: string) {
    if (removing !== id) return setRemoving(id);
    removeTdsDeposit(id, me);
    toast.success("Deposit removed");
    onClose();
  }
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={save} className="grid gap-4">
          <DialogHeader><DialogTitle>TDS deposit</DialogTitle><DialogDescription>{monthLabel(row.month)}, {row.section}. {money(row.deducted)} deducted, {money(row.deposited)} recorded as deposited.</DialogDescription></DialogHeader>
          {row.deposits.length > 0 && <ul className="divide-y divide-border border border-border text-sm">{row.deposits.map((deposit) => <li key={deposit.id} className="flex items-center justify-between gap-3 px-3 py-2">
            <span>{money(deposit.amount)} on {formatDate(deposit.depositDate)}<span className="block text-xs text-muted-foreground">BSR {deposit.bsrCode}, challan {deposit.challanNo}, recorded by {deposit.recordedBy}</span></span>
            <Button type="button" size="sm" variant="secondary" aria-label={removing === deposit.id ? `Yes, remove challan ${deposit.challanNo}` : `Remove challan ${deposit.challanNo}`} onClick={() => remove(deposit.id)}>{removing === deposit.id ? "Yes, remove" : "Remove"}</Button>
          </li>)}</ul>}
          {left > 0 && <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5"><Label htmlFor="tds-amount">Tax deposited (₹)</Label><Input {...field("amount")} type="number" min={0} step="0.01" /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="tds-depositDate">Deposit date</Label><Input {...field("depositDate")} type="date" min={`${row.month}-01`} max={todayIso()} /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="tds-bsrCode">BSR code</Label><Input {...field("bsrCode")} inputMode="numeric" autoComplete="off" placeholder="7 digits" /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="tds-challanNo">Challan number</Label><Input {...field("challanNo")} inputMode="numeric" autoComplete="off" placeholder="5 digits" /></div>
            <p className="text-xs text-muted-foreground sm:col-span-2">Copy these from the challan receipt. Leave out interest and late fees.</p>
          </div>}
          {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
          <DialogFooter><Button type="button" variant="secondary" onClick={onClose}>{left > 0 ? "Cancel" : "Close"}</Button>{left > 0 && <Button type="submit">Record deposit</Button>}</DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
