"use client";

import Link from "next/link";
import { use, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowLeft, Ban, Check, Copy, Download, Eye, FileText, Printer, Receipt, RefreshCw, RotateCcw, Send, ShieldCheck, X,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Quote, QuoteEvent, QuoteVersion } from "@/lib/api/quotes-types";
import { DELIVERY_LABEL, HIDDEN_FOR_ROLE, QUOTE_STATUS, can, formatDay, formatMoment, istToday, rupees } from "@/lib/api/quotes-types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { QuoteEditor } from "./editor";
import { SendDialog } from "./send-dialog";
import { PriceBookPanel } from "@/components/crm/price-book-panel";
import { SignaturePanel } from "./signature-panel";

const EVENT_LABEL: Record<string, string> = {
  created: "Made", edited: "Edited", revised: "Revised", sent: "Sent", viewed: "Opened by the customer",
  accepted: "Accepted", declined: "Declined", expired: "Expired", cancelled: "Cancelled",
  approval_requested: "Approval asked", approved: "Discount approved", approval_rejected: "Discount not approved",
  hsn_corrected: "HSN/SAC added", reminder_sent: "Reminder sent", reminder_skipped: "Reminder not sent",
  reminders_paused: "Reminders paused", reminders_resumed: "Reminders resumed",
  sign_code_sent: "Signing code emailed", sign_code_failed: "Wrong signing code",
  signed: "Signed by the customer", countersigned: "Countersigned",
};
const CHANNEL: Record<string, string> = { email: "by email", whatsapp: "on WhatsApp", manual: "outside Janus" };

type Ask =
  | { kind: "accept" } | { kind: "decline" } | { kind: "cancel" } | { kind: "revise" } | { kind: "approval" }
  | { kind: "decide"; approve: boolean } | { kind: "hsn" } | { kind: "invoice" };

function Line({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <>
      <dt className={strong ? "font-semibold" : "text-muted-foreground"}>{label}</dt>
      <dd className={`text-right tabular-nums ${strong ? "font-semibold" : ""}`}>{value}</dd>
    </>
  );
}

function Summary({ q }: { q: Quote }) {
  if (q.total === undefined) {
    return (
      <section className="space-y-3 border border-border bg-surface p-4">
        <h2 className="text-sm font-semibold">Summary</h2>
        <p className="text-sm text-muted-foreground">{HIDDEN_FOR_ROLE}</p>
      </section>
    );
  }
  const inter = q.igst !== "0.00" || (q.sameState === false && q.cgst === "0.00");
  return (
    <section className="space-y-3 border border-border bg-surface p-4">
      <h2 className="text-sm font-semibold">Summary</h2>
      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm">
        <Line label="Gross" value={rupees(q.gross)} />
        {q.discount && q.discount !== "0.00" && <Line label="Discount" value={`−${rupees(q.discount)}`} />}
        <Line label="Taxable value" value={rupees(q.taxable)} />
        {inter ? <Line label="IGST" value={rupees(q.igst)} /> : (<><Line label="CGST" value={rupees(q.cgst)} /><Line label="SGST" value={rupees(q.sgst)} /></>)}
        <Line label="Total" value={rupees(q.total)} strong />
      </dl>
      {q.taxSummary.length > 0 && (
        <table className="w-full text-right text-xs tabular-nums">
          <thead className="text-muted-foreground"><tr><th className="text-left font-medium">Rate</th><th className="font-medium">Taxable</th>{inter ? <th className="font-medium">IGST</th> : <><th className="font-medium">CGST</th><th className="font-medium">SGST</th></>}</tr></thead>
          <tbody>{q.taxSummary.map((r) => (
            <tr key={r.rate}><td className="text-left">{r.rate}%</td><td>{rupees(r.taxable)}</td>{inter ? <td>{rupees(r.igst)}</td> : <><td>{rupees(r.cgst)}</td><td>{rupees(r.sgst)}</td></>}</tr>
          ))}</tbody>
        </table>
      )}
      <p className="text-xs text-muted-foreground">{q.gstBasis}{q.posLabel ? ` · Place of supply ${q.posLabel}` : ""}</p>
      {Number(q.maxDiscountPct) > 0 && <p className="text-xs text-muted-foreground">Highest discount {Number(q.maxDiscountPct)}% · overall {Number(q.blendedDiscountPct)}%</p>}
    </section>
  );
}

export default function QuotePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const result = useApi<Quote>(`/quotes/${id}`);
  const events = useApi<QuoteEvent[]>(`/quotes/${id}/events`);
  const versions = useApi<QuoteVersion[]>(`/quotes/${id}/versions`);
  const rates = useApi<{ states: Record<string, string> }>("/gst/rates");
  const setup = useApi<{ sellerState: string | null }>(result.data ? `/deals/${result.data.dealId}/quote-setup` : null);
  const [fresh, setFresh] = useState<Quote | null>(null);
  const [sending, setSending] = useState(false);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const [hsn, setHsn] = useState<Record<string, string>>({});
  const [dates, setDates] = useState({ invoice: istToday(), due: istToday() });
  const [validUntil, setValidUntil] = useState("");

  const q = fresh && fresh.id === result.data?.id && fresh.lockVersion >= (result.data?.lockVersion ?? 0) ? fresh : result.data;
  const refresh = (next?: Quote) => { if (next) setFresh(next); result.reload(); events.reload(); versions.reload(); };

  if (result.error && !q) return <div className="p-6"><p role="alert" className="text-sm text-danger">{result.error}</p><Button size="sm" className="mt-3" onClick={result.reload}>Retry</Button></div>;
  if (!q) return <div className="space-y-3 p-6" role="status"><div className="h-6 w-48 animate-pulse bg-surface-3" /><div className="h-40 animate-pulse bg-surface-2" /></div>;

  const meta = QUOTE_STATUS[q.status];
  const editing = can(q, "edit");
  const sendBlocked = q.blockers.length > 0;
  // A deal already won still takes the customer's answer, even after the validity date.
  const dealClosed = q.blockers.some((b) => b.code === "deal_closed");

  async function act(path: string, body: unknown, done: string, method = "POST") {
    setBusy(true);
    try {
      const next = await api<Quote>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
      toast.success(done);
      setAsk(null);
      setText("");
      refresh(next);
      return next;
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function duplicate() {
    const copy = await act(`/quotes/${q!.id}/duplicate`, undefined, "Copied as a new quote");
    if (copy) router.push(`/quotes/${copy.id}`);
  }

  async function invoice() {
    setBusy(true);
    try {
      const made = await api<{ number: string; total_paise: number }>(`/finance/invoices/from-quote/${q!.id}`, { method: "POST", body: JSON.stringify({ invoice_date: dates.invoice, due_date: dates.due }) });
      toast.success(`Invoice ${made.number} raised: ${rupees(made.total_paise / 100)}`);
      setAsk(null);
      refresh();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function fixHsn() {
    for (const [itemId, code] of Object.entries(hsn)) {
      if (!/^\d{4,8}$/.test(code)) continue;
      const ok = await act(`/quotes/${q!.id}/items/${itemId}/hsn`, { hsn: code }, "HSN/SAC added", "PATCH");
      if (!ok) return;
    }
    setHsn({});
  }

  const button = (show: boolean, label: string, icon: React.ReactNode, onClick: () => void, variant: "default" | "secondary" | "ghost" | "destructive" = "secondary", disabled = false) =>
    show ? <Button size="sm" variant={variant} className="gap-1.5" disabled={busy || disabled} onClick={onClick}>{icon}{label}</Button> : null;

  const statusLine =
    q.status === "accepted"
      ? `Accepted ${q.acceptedVia === "esign" ? `and signed electronically by ${q.acceptedByName ?? "the customer"}` : q.acceptedVia === "link" ? `by ${q.acceptedByName ?? "the customer"} via link` : "(recorded by hand)"} · ${formatMoment(q.acceptedAt)}${q.acceptanceIp ? ` · from ${q.acceptanceIp}` : ""}`
      : q.status === "rejected" ? `Declined ${formatMoment(q.declinedAt)}${q.declineReason ? `: ${q.declineReason}` : ""}`
      : q.status === "cancelled" ? `Cancelled ${formatMoment(q.cancelledAt)}${q.cancelReason ? `: ${q.cancelReason}` : ""}`
      : q.status === "expired" ? `Expired ${formatMoment(q.expiredAt)}. Revise it to send again.`
      : q.status === "sent" ? `Sent ${q.sentChannel ? CHANNEL[q.sentChannel] : ""} ${formatMoment(q.sentAt)}${q.delivery ? ` · ${DELIVERY_LABEL[q.delivery] ?? q.delivery}` : ""}${q.viewCount ? ` · opened ${q.viewCount}×, last ${formatMoment(q.lastViewedAt)}` : " · not opened yet"}. Revise to change it.`
      : null;

  return (
    <div className="mx-auto w-full max-w-6xl space-y-4 px-4 pb-28 pt-4 sm:px-6 lg:pb-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <Link href="/quotes" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" /> Quotes</Link>
          <h1 className="flex flex-wrap items-center gap-2 text-xl font-semibold">
            {q.number}{q.version > 1 && <span className="text-sm font-normal text-muted-foreground">Rev {q.version}</span>}
            <Badge variant={meta.tone}>{meta.label}</Badge>
            {q.approval.state === "pending" && <Badge variant="warning">Waiting for approval</Badge>}
            {q.approval.state === "approved" && <Badge variant="success">Discount approved</Badge>}
          </h1>
          <p className="truncate text-sm text-muted-foreground">
            {q.customerCompany || q.customerName}{q.dealName && <> · <Link className="hover:underline" href={`/deals/${q.dealId}`}>{q.dealName}</Link></>}
            {q.validUntil && ` · valid until ${formatDay(q.validUntil)}`}{q.ownerName && ` · ${q.ownerName}`}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" className="gap-1.5" asChild><Link href={`/print/quotes/${q.id}`} target="_blank"><Printer className="size-3.5" /> View</Link></Button>
          <Button size="sm" variant="secondary" className="gap-1.5" asChild><a href={`/print/quotes/${q.id}/pdf`}><Download className="size-3.5" /> PDF</a></Button>
          <Button size="sm" variant="ghost" aria-label="Reload" onClick={() => refresh()}><RefreshCw className="size-3.5" /></Button>
        </div>
      </div>

      {statusLine && <p className="border border-border bg-surface-2 px-3 py-2 text-sm">{statusLine}</p>}
      {q.blockers.length > 0 && (q.status === "draft" || q.status === "sent") && (
        <ul className="space-y-1 border border-warning/40 bg-warning-muted px-3 py-2 text-sm text-warning">
          {q.blockers.map((b) => <li key={b.code}>{b.message}</li>)}
        </ul>
      )}
      {q.status === "accepted" && q.invoiceNumber && (
        <p className="flex items-center gap-1.5 text-sm text-success"><Receipt className="size-4" /> Invoiced as {q.invoiceNumber}</p>
      )}

      <div className="flex flex-wrap gap-2">
        {button(can(q, "send"), q.status === "sent" ? "Send again…" : "Send…", <Send className="size-3.5" />, () => setSending(true), "default", sendBlocked)}
        {button(can(q, "accept"), "Mark accepted", <Check className="size-3.5" />, () => setAsk({ kind: "accept" }), "secondary", q.blockers.some((b) => b.code !== "deal_closed" && !(b.code === "quote_expired" && dealClosed)))}
        {button(can(q, "decline"), "Mark declined", <X className="size-3.5" />, () => setAsk({ kind: "decline" }))}
        {button(can(q, "request_approval"), "Request approval", <ShieldCheck className="size-3.5" />, () => setAsk({ kind: "approval" }), "default")}
        {button(can(q, "approve"), "Approve discount", <Check className="size-3.5" />, () => setAsk({ kind: "decide", approve: true }), "default")}
        {button(can(q, "reject_approval"), "Don't approve", <X className="size-3.5" />, () => setAsk({ kind: "decide", approve: false }))}
        {button(can(q, "revise"), "Revise", <RotateCcw className="size-3.5" />, () => setAsk({ kind: "revise" }))}
        {button(can(q, "refresh"), "Take deal pricing", <RefreshCw className="size-3.5" />, () => void act(`/quotes/${q.id}/refresh`, undefined, "Lines taken from the deal's pricing"), "ghost")}
        {button(can(q, "fix_hsn"), "Fix HSN/SAC", <FileText className="size-3.5" />, () => setAsk({ kind: "hsn" }), "default")}
        {button(can(q, "invoice"), "Raise invoice", <Receipt className="size-3.5" />, () => setAsk({ kind: "invoice" }), "default")}
        {button(can(q, "duplicate"), "Duplicate", <Copy className="size-3.5" />, () => void duplicate(), "ghost")}
        {button(can(q, "cancel"), "Cancel quote", <Ban className="size-3.5" />, () => setAsk({ kind: "cancel" }), "ghost")}
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        <div className="min-w-0">
          {editing ? (
            <QuoteEditor key={`${q.id}-${q.lockVersion}`} quote={q} states={rates.data?.states ?? {}} sellerState={setup.data?.sellerState ?? null} onSaved={(next) => refresh(next)} />
          ) : (
            <section className="border border-border bg-surface">
              <ol className="divide-y divide-border">
                {q.items.map((l, i) => (
                  <li key={l.id} className="flex items-start justify-between gap-3 p-3 text-sm">
                    <div className="min-w-0">
                      <p className="font-medium">{i + 1}. {l.description}{l.kind === "charge" && <span className="ml-1 text-xs font-normal text-muted-foreground">charge</span>}</p>
                      {l.details && <p className="text-xs text-muted-foreground">{l.details}</p>}
                      <p className="text-xs text-muted-foreground">
                        {Number(l.quantity)} {l.unit ?? ""} × {rupees(l.unitPrice)}{l.listPrice && l.listPrice !== l.unitPrice ? ` (book ${rupees(l.listPrice)})` : ""}{l.discount && l.discount !== "0.00" ? ` · less ${rupees(l.discount)}` : ""} · GST {Number(l.gstRate)}% · {l.hsn ? `HSN/SAC ${l.hsn}` : <span className="text-warning">no HSN/SAC</span>}
                      </p>
                    </div>
                    <p className="shrink-0 tabular-nums">{rupees(l.taxable)}</p>
                  </li>
                ))}
              </ol>
              <div className="grid gap-3 border-t border-border p-3 text-xs sm:grid-cols-2">
                <div><p className="font-semibold">Bill to</p><p>{q.billTo.company || q.billTo.name}</p>{q.billTo.address && <p>{q.billTo.address}</p>}<p>GSTIN {q.billTo.gstin || "not recorded"}</p></div>
                {q.shipTo && <div><p className="font-semibold">Ship to</p><p>{q.shipTo.company || q.shipTo.name}</p><p>{[q.shipTo.address, q.shipTo.city, q.shipTo.state].filter(Boolean).join(", ")}</p></div>}
              </div>
            </section>
          )}
        </div>

        <aside className="space-y-4 lg:sticky lg:top-4 lg:self-start">
          <Summary q={q} />
          {(q.status === "accepted" || q.status === "sent") && <SignaturePanel key={`${q.id}-${q.status}-${q.lockVersion}`} quoteId={q.id} status={q.status} />}
          {editing && <PriceBookPanel dealId={q.dealId} />}
          {q.approval.state !== "not_needed" && (
            <section className="space-y-1 border border-border bg-surface p-4 text-sm">
              <h2 className="font-semibold">Discount approval</h2>
              <p className="text-xs text-muted-foreground">
                Discounts above {q.approval.limitPct ? `${Number(q.approval.limitPct)}%` : "the company limit"} need someone with approval rights (not the quote&apos;s owner).
              </p>
              {q.approval.state === "required" && <p className="text-xs">Needed: the highest discount is {Number(q.maxDiscountPct)}%.</p>}
              {q.approval.state === "pending" && <p className="text-xs">Asked by {q.approval.requestedByName} · {formatMoment(q.approval.requestedAt)}{q.approval.note ? ` · “${q.approval.note}”` : ""}</p>}
              {(q.approval.state === "approved" || q.approval.state === "rejected") && (
                <p className="text-xs">{q.approval.state === "approved" ? "Approved" : "Not approved"} by {q.approval.decidedByName} · {formatMoment(q.approval.decidedAt)}{q.approval.note ? ` · “${q.approval.note}”` : ""}</p>
              )}
            </section>
          )}
          {can(q, "reminders") && (
            <section className="flex items-center justify-between gap-3 border border-border bg-surface p-4 text-sm">
              <div>
                <p className="font-medium">Reminders before expiry</p>
                <p className="text-xs text-muted-foreground">{q.remindersSent} of 2 sent · by the channel it went out on</p>
              </div>
              <Switch aria-label="Send reminders" checked={!q.remindersPaused} onCheckedChange={(on) => void act(`/quotes/${q.id}/reminders`, { paused: !on }, on ? "Reminders on" : "Reminders paused", "PATCH")} />
            </section>
          )}
          <section className="space-y-2 border border-border bg-surface p-4">
            <h2 className="text-sm font-semibold">History</h2>
            {events.error && <p className="text-xs text-danger">{events.error}</p>}
            <ol className="space-y-2 text-xs">
              {(events.data ?? []).slice(0, 30).map((e) => (
                <li key={e.id} className="flex gap-2">
                  {e.kind === "viewed" ? <Eye className="mt-0.5 size-3 shrink-0 text-info" /> : <span className="mt-1.5 size-1.5 shrink-0 bg-border-strong" />}
                  <div className="min-w-0">
                    <p>
                      <span className="font-medium">{EVENT_LABEL[e.kind] ?? e.kind}</span>
                      {e.channel && ` ${CHANNEL[e.channel] ?? ""}`}
                      {e.delivery && ` · ${DELIVERY_LABEL[e.delivery] ?? e.delivery}`}
                      {e.version > 1 && ` · rev ${e.version}`}
                    </p>
                    <p className="text-muted-foreground">
                      {formatMoment(e.at)}{e.actorName ? ` · ${e.actorName}` : ""}{e.ip && (e.kind === "accepted" || e.kind === "declined") ? ` · ${e.ip}` : ""}
                      {typeof e.details.reason === "string" && e.details.reason ? ` · ${e.details.reason}` : ""}
                      {typeof e.details.note === "string" && e.details.note ? ` · ${e.details.note}` : ""}
                    </p>
                  </div>
                </li>
              ))}
            </ol>
          </section>
          {(versions.data ?? []).length > 0 && (
            <section className="space-y-2 border border-border bg-surface p-4">
              <h2 className="text-sm font-semibold">Versions</h2>
              <ul className="space-y-1 text-xs">
                {versions.data!.map((v) => (
                  <li key={v.id} className="flex justify-between gap-2">
                    <span>Rev {v.version} · {v.sent ? `sent ${formatDay(v.issuedOn)}` : "draft, never sent"}{v.total ? ` · ${rupees(v.total)}` : ""}</span>
                    {v.sent && <Link className="text-accent hover:underline" href={`/print/quotes/${q.id}?version=${v.version}`} target="_blank">Open</Link>}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </aside>
      </div>

      {/* Phone: the total and the main action stay in reach. */}
      <div className="fixed inset-x-0 bottom-0 z-20 flex items-center gap-3 border-t border-border bg-surface px-4 py-3 lg:hidden">
        <div className="mr-auto min-w-0"><p className="text-[11px] text-muted-foreground">Total incl. GST</p><p className="truncate text-sm font-semibold tabular-nums">{rupees(q.total)}</p></div>
        {can(q, "send") && <Button size="sm" disabled={sendBlocked} onClick={() => setSending(true)}><Send className="size-3.5" /> Send</Button>}
        {can(q, "approve") && <Button size="sm" onClick={() => setAsk({ kind: "decide", approve: true })}>Approve</Button>}
        {can(q, "invoice") && <Button size="sm" onClick={() => setAsk({ kind: "invoice" })}>Invoice</Button>}
      </div>

      {sending && <SendDialog quote={q} onClose={() => setSending(false)} onSent={(next) => refresh(next)} />}

      <Dialog open={ask !== null} onOpenChange={(open) => { if (!open) { setAsk(null); setText(""); } }}>
        <DialogContent className="sm:max-w-md">
          {ask?.kind === "accept" && (<>
            <DialogHeader><DialogTitle>The customer accepted {q.number}?</DialogTitle><DialogDescription>The deal is won at {rupees(q.taxable)} (before GST). Say how they accepted, for the record.</DialogDescription></DialogHeader>
            <Textarea aria-label="How they accepted" rows={2} maxLength={1000} placeholder="Said yes on WhatsApp, signed copy received…" value={text} onChange={(e) => setText(e.target.value)} />
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy || text.trim().length < 3} onClick={() => void act(`/quotes/${q.id}`, { status: "accepted", note: text.trim() }, `${q.number} accepted; deal won`, "PATCH")}>Mark accepted and won</Button></DialogFooter>
          </>)}
          {ask?.kind === "decline" && (<>
            <DialogHeader><DialogTitle>The customer declined {q.number}?</DialogTitle><DialogDescription>Say why, so the team can learn from it.</DialogDescription></DialogHeader>
            <Textarea aria-label="Why they declined" rows={2} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} />
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy || text.trim().length < 3} onClick={() => void act(`/quotes/${q.id}`, { status: "rejected", note: text.trim() }, `${q.number} marked declined`, "PATCH")}>Mark declined</Button></DialogFooter>
          </>)}
          {ask?.kind === "cancel" && (<>
            <DialogHeader><DialogTitle>Cancel {q.number}?</DialogTitle><DialogDescription>The customer&apos;s link stops working. This cannot be undone.</DialogDescription></DialogHeader>
            <Input aria-label="Reason" maxLength={500} placeholder="Reason" value={text} onChange={(e) => setText(e.target.value)} />
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Keep it</Button><Button variant="destructive" disabled={busy || text.trim().length < 3} onClick={() => void act(`/quotes/${q.id}/cancel`, { reason: text.trim() }, `${q.number} cancelled`)}>Cancel quote</Button></DialogFooter>
          </>)}
          {ask?.kind === "revise" && (<>
            <DialogHeader><DialogTitle>Revise {q.number}</DialogTitle><DialogDescription>Makes revision {q.version + 1} as a draft you can change. The customer&apos;s GSTIN and state are read again. What was sent stays on record.</DialogDescription></DialogHeader>
            <div className="space-y-1"><Label htmlFor="rev-valid">New valid-until date (optional)</Label><Input id="rev-valid" type="date" min={istToday()} value={validUntil} onChange={(e) => setValidUntil(e.target.value)} /></div>
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy} onClick={() => void act(`/quotes/${q.id}/revise`, validUntil ? { validUntil } : {}, `Revision ${q.version + 1} ready to edit`)}>Revise</Button></DialogFooter>
          </>)}
          {ask?.kind === "approval" && (<>
            <DialogHeader><DialogTitle>Ask for discount approval</DialogTitle><DialogDescription>The highest discount is {Number(q.maxDiscountPct)}%. People who approve quotes are told.</DialogDescription></DialogHeader>
            <Textarea aria-label="Why this discount" rows={2} maxLength={1000} placeholder="Why this discount (optional)" value={text} onChange={(e) => setText(e.target.value)} />
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy} onClick={() => void act(`/quotes/${q.id}/request-approval`, { note: text.trim() }, "Approval requested")}>Ask</Button></DialogFooter>
          </>)}
          {ask?.kind === "decide" && (<>
            <DialogHeader><DialogTitle>{ask.approve ? "Approve" : "Don't approve"} the discount on {q.number}?</DialogTitle><DialogDescription>Highest discount {Number(q.maxDiscountPct)}%, total {rupees(q.total)}.</DialogDescription></DialogHeader>
            <Textarea aria-label="Note" rows={2} maxLength={500} placeholder={ask.approve ? "Note (optional)" : "Why not (needed)"} value={text} onChange={(e) => setText(e.target.value)} />
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button>
              <Button disabled={busy || (!ask.approve && text.trim().length < 3)} onClick={() => void act(`/quotes/${q.id}/${ask.approve ? "approve" : "reject-approval"}`, ask.approve ? { note: text.trim() } : { reason: text.trim() }, ask.approve ? "Discount approved" : "Sent back to the owner")}>{ask.approve ? "Approve" : "Don't approve"}</Button></DialogFooter>
          </>)}
          {ask?.kind === "hsn" && (<>
            <DialogHeader><DialogTitle>Add HSN/SAC codes</DialogTitle><DialogDescription>The accepted quote keeps its prices; the codes are needed for the tax invoice. Recorded in the history.</DialogDescription></DialogHeader>
            <div className="space-y-2">
              {q.items.filter((l) => !l.hsn).map((l) => (
                <div key={l.id} className="space-y-1"><Label htmlFor={`hsn-${l.id}`} className="text-xs">Line {l.position + 1}: {l.description}</Label>
                  <Input id={`hsn-${l.id}`} inputMode="numeric" maxLength={8} placeholder="4 to 8 digits" value={hsn[l.id] ?? ""} onChange={(e) => setHsn({ ...hsn, [l.id]: e.target.value.replace(/\D/g, "") })} /></div>
              ))}
            </div>
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy || !Object.values(hsn).some((v) => /^\d{4,8}$/.test(v))} onClick={() => void fixHsn()}>Save codes</Button></DialogFooter>
          </>)}
          {ask?.kind === "invoice" && (<>
            <DialogHeader><DialogTitle>Invoice for {q.number}</DialogTitle><DialogDescription>A tax invoice with this quote&apos;s customer, lines, HSN codes and GST: {rupees(q.total)}, to the paisa.</DialogDescription></DialogHeader>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label htmlFor="inv-date">Invoice date</Label><Input id="inv-date" type="date" value={dates.invoice} onChange={(e) => setDates({ ...dates, invoice: e.target.value })} /></div>
              <div className="space-y-1"><Label htmlFor="inv-due">Due date</Label><Input id="inv-due" type="date" min={dates.invoice} value={dates.due} onChange={(e) => setDates({ ...dates, due: e.target.value })} /></div>
            </div>
            <DialogFooter><Button variant="secondary" onClick={() => setAsk(null)}>Cancel</Button><Button disabled={busy || dates.due < dates.invoice} onClick={() => void invoice()}>Raise invoice</Button></DialogFooter>
          </>)}
        </DialogContent>
      </Dialog>
    </div>
  );
}
