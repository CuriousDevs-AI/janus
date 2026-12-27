"use client";

import * as React from "react";
import { toast } from "sonner";
import { StatTile as Kpi } from "@/components/shared/stat-tile";
import { useSession } from "@/components/auth/session-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isRecorded } from "@/lib/finance/government-numbers";
import { formatDate, formatMoney } from "@/lib/format";
import { can } from "@/lib/permissions";
import { invoiceTotals, useFinanceStore, type EInvoiceStatus, type Invoice } from "@/lib/stores/finance-store";
import { todayIso } from "@/lib/today";

const money = (value: number) => formatMoney(value, { decimals: Number.isInteger(value) ? 0 : 2 });

/** The IRN, acknowledgement and e-way bill numbers people bring over from the government portals. */
export function EInvoicingView({ me }: { me: string }) {
  const canChange = can(useSession(), "billing:manage");
  const invoices = useFinanceStore((state) => state.invoices);
  const statuses = useFinanceStore((state) => state.eInvoiceStatuses);
  const [editing, setEditing] = React.useState<Invoice | null>(null);
  const recorded = new Map(statuses.filter(isRecorded).map((status) => [status.invoiceId, status]));
  const live = invoices.filter((invoice) => !invoice.cancelled);
  const withIrn = live.filter((invoice) => recorded.get(invoice.id)?.irn).length;
  // Numbers an older Janus made up: said once, so nobody relies on one they copied.
  const madeUp = live.filter((invoice) => statuses.some((status) => status.invoiceId === invoice.id && status.irn && !isRecorded(status))).length;

  return (
    <>
      {madeUp > 0 && <Card><CardContent className="p-4 text-sm" role="note"><span className="font-medium">{madeUp === 1 ? "The IRN shown before on 1 invoice was" : `The IRNs shown before on ${madeUp} invoices were`} not real.</span> Janus had filled in sample numbers, which are no longer shown. If you used one, for example on a printed invoice, replace it with the number from the portal.</CardContent></Card>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi label="Total invoices" value={String(live.length)} detail="Not cancelled" />
        <Kpi label="IRN recorded" value={String(withIrn)} detail="From the portal" />
        <Kpi label="No IRN recorded" value={String(live.length - withIrn)} detail="Record it if the invoice needs one" />
        <Kpi label="With e-way bill" value={String(live.filter((invoice) => recorded.get(invoice.id)?.ewayBillNo).length)} detail="Transport document" />
      </div>
      <Card>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[820px] text-sm">
            <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Invoice</th><th className="px-4 py-2">Customer</th><th className="px-4 py-2 text-right">Amount</th><th className="px-4 py-2">IRN</th><th className="px-4 py-2">Acknowledgement</th><th className="px-4 py-2">E-way bill</th><th className="px-4 py-2">Status</th>{canChange && <th className="px-4 py-2"><span className="sr-only">Actions</span></th>}</tr></thead>
            <tbody>
              {live.length === 0 ? <tr><td colSpan={8} className="px-4 py-6 text-center text-muted-foreground">No invoices yet.</td></tr> : null}
              {live.map((invoice) => {
                const status = recorded.get(invoice.id);
                return <tr key={invoice.id} className="border-b border-border last:border-0">
                  <td className="px-4 py-3 font-mono text-xs">{invoice.number}</td>
                  <td className="px-4 py-3">{invoice.customerCompany || invoice.customer}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{money(invoiceTotals(invoice).total)}</td>
                  <td className="max-w-[140px] truncate px-4 py-3 font-mono text-xs" title={status?.irn}>{status?.irn ?? "—"}</td>
                  <td className="px-4 py-3 font-mono text-xs">{status?.ackNo ?? "—"}{status?.ackDate ? <span className="block font-sans text-muted-foreground">{formatDate(status.ackDate)}</span> : null}</td>
                  <td className="px-4 py-3 font-mono text-xs">{status?.ewayBillNo ?? "—"}</td>
                  <td className="px-4 py-3"><Badge variant={status?.irn ? "success" : "neutral"}>{status?.irn ? "IRN recorded" : "No IRN"}</Badge></td>
                  {canChange && <td className="px-4 py-3"><Button size="sm" variant="secondary" aria-label={`${status ? "Edit" : "Record"} numbers for ${invoice.number}`} onClick={() => setEditing(invoice)}>{status ? "Edit" : "Record numbers"}</Button></td>}
                </tr>;
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>
      <Card><CardContent className="p-4 text-sm text-muted-foreground">Janus is not connected to the government portals and does not register invoices. Register the invoice on the e-invoice portal, and make any e-way bill on the e-way bill portal, then record the numbers here. Your accountant can tell you which invoices need them.</CardContent></Card>
      {editing && <EInvoiceDialog invoice={editing} status={recorded.get(editing.id)} me={me} onClose={() => setEditing(null)} />}
    </>
  );
}

function EInvoiceDialog({ invoice, status, me, onClose }: { invoice: Invoice; status?: EInvoiceStatus; me: string; onClose: () => void }) {
  const { recordEInvoice, removeEInvoice } = useFinanceStore.getState();
  const [values, setValues] = React.useState({ irn: status?.irn ?? "", ackNo: status?.ackNo ?? "", ackDate: status?.ackDate ?? "", ewayBillNo: status?.ewayBillNo ?? "" });
  const [error, setError] = React.useState("");
  const [removing, setRemoving] = React.useState(false);
  const field = (key: keyof typeof values) => ({ id: `einv-${key}`, value: values[key], onChange: (event: React.ChangeEvent<HTMLInputElement>) => setValues({ ...values, [key]: event.target.value }) });
  function save(event: React.FormEvent) {
    event.preventDefault();
    const problem = recordEInvoice(invoice.id, values, me);
    if (problem) return setError(problem);
    toast.success(`Numbers recorded for ${invoice.number}`);
    onClose();
  }
  function remove() {
    if (!removing) return setRemoving(true);
    removeEInvoice(invoice.id, me);
    toast.success(`Numbers removed from ${invoice.number}`);
    onClose();
  }
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={save} className="grid gap-4">
          <DialogHeader><DialogTitle>E-invoice numbers</DialogTitle><DialogDescription>{invoice.number}, {invoice.customerCompany || invoice.customer}. Copy them from the portal.</DialogDescription></DialogHeader>
          <div className="grid gap-3">
            <div className="flex flex-col gap-1.5"><Label htmlFor="einv-irn">IRN</Label><Input {...field("irn")} className="font-mono text-xs" autoComplete="off" spellCheck={false} placeholder="64 characters" /></div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5"><Label htmlFor="einv-ackNo">Acknowledgement number</Label><Input {...field("ackNo")} inputMode="numeric" autoComplete="off" placeholder="15 digits" /></div>
              <div className="flex flex-col gap-1.5"><Label htmlFor="einv-ackDate">Acknowledgement date</Label><Input {...field("ackDate")} type="date" min={invoice.date} max={todayIso()} /></div>
            </div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="einv-ewayBillNo">E-way bill number (if there is one)</Label><Input {...field("ewayBillNo")} inputMode="numeric" autoComplete="off" placeholder="12 digits" /></div>
            {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
          </div>
          <DialogFooter>
            {status && <Button type="button" variant="secondary" className="sm:mr-auto" onClick={remove}>{removing ? "Yes, remove them" : "Remove"}</Button>}
            <Button type="button" variant="secondary" onClick={onClose}>Cancel</Button><Button type="submit">Save</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
