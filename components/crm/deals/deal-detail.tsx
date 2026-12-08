"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import {
  ArrowLeft, Building2, CalendarClock, CheckCircle2, ClipboardList, Clock, ExternalLink, IndianRupee,
  Inbox, Mail, MessageSquareText, Package, Phone, Plus, RefreshCw, Settings, StickyNote, User, Video,
} from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import { api, message } from "@/lib/api/client";
import { can } from "@/lib/permissions";
import type { Activity, Deal, DealEvent, DealItem, LeadNote } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { ActivityForm } from "@/components/crm/activity-form";
import { CrmDocuments } from "@/components/crm/crm-documents";
import { CustomFieldsCard } from "@/components/crm/custom-fields-card";
import { dealBuiltins, pick, usePageArrangement } from "@/components/crm/layout-details";
import { FieldLock } from "@/components/crm/field-lock";
import { useFieldAccess } from "@/lib/field-access";
import { RelatedRecords } from "@/components/crm/custom-objects/related-records";
import { DealItemsEditor } from "@/components/crm/deal-items";
import { PriceBookPanel } from "@/components/crm/price-book-panel";
import { ContactConversation } from "@/components/chat/contact-conversation";
import { CustomerCalls } from "@/components/calls/customer-call";
import { CallRecordings } from "@/components/calls/call-recordings";
import { DealCredit } from "@/components/deals/deal-credit";
import { DealForm } from "@/components/deals/deal-form";
import { DealQuotes } from "@/components/deals/deal-quotes";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AIRecordPanel } from "@/components/crm/ai-record-panel";
import { lostWords } from "@/lib/lost-reasons";
import { dealStageMeta } from "@/lib/status-meta";
import { TrackedEmails } from "@/components/crm/email-tracking";
import { barColor, usePipelineConfig, type PipelineStage } from "@/lib/hooks/use-pipeline-config";
import { cn, formatCurrencyINR, formatDateTime, formatRelativeTime } from "@/lib/utils";
import { companyDay, companyTimeToIso, formatDate } from "@/lib/format";
import { notesCursor, useOlderNotes } from "@/lib/hooks/use-older-notes";
import { LoadOlderNotes } from "@/components/crm/load-older-notes";
import { formatPhone } from "@/lib/phone";

/** Links inside CRM & Sales keep the workspace. */
const IN_CRM = "workspace=crm-sales";

interface JourneyEvent { action: string; label: string; detail: string; userName: string | null; createdAt: string }

const REQ_STATUS: Record<string, { label: string; icon: typeof Phone; bg: string; border: string; text: string }> = {
  received: { label: "Received", icon: Inbox, bg: "bg-slate-50 dark:bg-slate-950", border: "border-slate-200 dark:border-slate-700", text: "text-slate-600 dark:text-slate-400" },
  evaluating: { label: "Evaluating", icon: Clock, bg: "bg-amber-50 dark:bg-amber-950", border: "border-amber-200 dark:border-amber-700", text: "text-amber-600 dark:text-amber-400" },
  available: { label: "Available", icon: Package, bg: "bg-blue-50 dark:bg-blue-950", border: "border-blue-200 dark:border-blue-700", text: "text-blue-600 dark:text-blue-400" },
  customizing: { label: "Customizing", icon: Settings, bg: "bg-violet-50 dark:bg-violet-950", border: "border-violet-200 dark:border-violet-700", text: "text-violet-600 dark:text-violet-400" },
  fulfilled: { label: "Fulfilled", icon: CheckCircle2, bg: "bg-emerald-50 dark:bg-emerald-950", border: "border-emerald-200 dark:border-emerald-700", text: "text-emerald-600 dark:text-emerald-400" },
};

const JOURNEY_META: Record<string, { icon: typeof Phone; bg: string }> = {
  "lead.captured": { icon: Plus, bg: "bg-accent" },
  "lead.updated": { icon: RefreshCw, bg: "bg-blue-500" },
  "lead.assigned": { icon: User, bg: "bg-slate-500" },
  "lead.followed_up": { icon: CalendarClock, bg: "bg-amber-500" },
  "deal.created": { icon: IndianRupee, bg: "bg-emerald-500" },
  "deal.updated": { icon: RefreshCw, bg: "bg-emerald-500" },
  "activity.created": { icon: ClipboardList, bg: "bg-accent" },
  "activity.completed": { icon: CheckCircle2, bg: "bg-emerald-500" },
  "contact.updated": { icon: User, bg: "bg-slate-400" },
  "contact.note_added": { icon: StickyNote, bg: "bg-slate-400" },
};
const JOURNEY_DEFAULT = { icon: Clock, bg: "bg-muted-foreground" };

const ACTIVITY_ICONS: Record<string, typeof Phone> = { call: Phone, meeting: Video, email: Mail, task: ClipboardList, note: StickyNote };
const ACTIVITY_COLORS: Record<string, string> = { call: "bg-blue-500", meeting: "bg-violet-500", email: "bg-amber-500", task: "bg-cyan-500", note: "bg-slate-400" };
const NOTE_TITLE: Record<string, string> = { deal: "On the deal", lead: "On the lead", customer: "On the customer" };

const todayIst = () => companyDay();
const inDays = (days: number) => companyDay(new Date(), days);
const FOLLOW_UP_CHOICES: [string, () => string | null][] = [
  ["Tomorrow", () => inDays(1)], ["In 3 days", () => inDays(3)], ["Next week", () => inDays(7)], ["No date", () => null],
];

function followUpWords(day: string) {
  const days = Math.round((Date.parse(`${day}T00:00:00Z`) - Date.parse(`${todayIst()}T00:00:00Z`)) / 86_400_000);
  const date = formatDate(day, { day: "numeric", month: "short" });
  return days < 0 ? `${date} · ${-days}d overdue` : days === 0 ? `${date} · today` : days === 1 ? `${date} · tomorrow` : `${date} · in ${days}d`;
}

function stageWord(stage: unknown) {
  const key = String(stage) as keyof typeof dealStageMeta;
  return dealStageMeta[key]?.label ?? String(stage);
}

/** Why the server moved a deal's value by itself (deals.set_amount `reason`), in the words the History shows. */
const VALUE_REASONS: Record<string, string> = { line_items: "the total of the pricing lines" };

/** A value change the server made by itself, not an edit; an edit's change is on its deal.updated. */
const setByServer = (event: DealEvent) => event.action === "deal.amount_changed" && Boolean(event.details.reason);

function DealChanges({ event }: { event: DealEvent }) {
  const d = event.details;
  const lines: string[] = [];
  const day = (v: unknown) => (v ? formatDate(String(v), undefined, "none") : "none");
  if (setByServer(event)) {
    const why = VALUE_REASONS[String(d.reason)];
    lines.push(`Value changed from ${formatCurrencyINR(Number(d.from), false)} to ${formatCurrencyINR(Number(d.to), false)}${why ? `: ${why}` : ""}`);
  }
  if (d.from_stage && d.to_stage && d.from_stage !== d.to_stage) lines.push(`Stage changed from ${stageWord(d.from_stage)} to ${stageWord(d.to_stage)}`);
  if (d.from_name && d.to_name && d.from_name !== d.to_name) lines.push(`Name changed from "${d.from_name}" to "${d.to_name}"`);
  if (d.from_amount && d.to_amount && d.from_amount !== d.to_amount)
    lines.push(`Value changed from ${formatCurrencyINR(Number(d.from_amount), false)} to ${formatCurrencyINR(Number(d.to_amount), false)}${d.amount_from_quote ? `: the accepted quote ${d.amount_from_quote}, before GST` : ""}`);
  if (d.from_expected_close_at !== undefined && d.to_expected_close_at !== undefined && d.from_expected_close_at !== d.to_expected_close_at)
    lines.push(`Expected close changed from ${day(d.from_expected_close_at)} to ${day(d.to_expected_close_at)}`);
  if (d.lost_category || d.lost_reason) lines.push(`Lost reason: ${lostWords(String(d.lost_category || ""), String(d.lost_reason || ""))}`);
  if (event.action === "deal.created") {
    if (d.name) lines.push(`Deal: ${d.name}`);
    if (d.amount) lines.push(`Value: ${formatCurrencyINR(Number(d.amount), false)}`);
    if (d.stage) lines.push(`Stage: ${stageWord(d.stage)}`);
    if (d.expected_close_at) lines.push(`Close date: ${day(d.expected_close_at)}`);
  }
  if (lines.length === 0) return null;
  return <ul className="mt-1 space-y-0.5">{lines.map((line) => <li key={line} className="text-xs text-muted-foreground">• {line}</li>)}</ul>;
}

function eventTitle(event: DealEvent) {
  return event.action === "deal.created" ? "Deal created"
    : setByServer(event) ? "Value changed"
    : event.details.from_stage !== event.details.to_stage ? `Stage: ${stageWord(event.details.from_stage)} → ${stageWord(event.details.to_stage)}`
    : "Deal updated";
}

type Tab = "overview" | "pricing" | "quotes" | "history" | "documents";

/**
 * One deal, everything about it: the full page (/deals/[id]) and the drawer on the Deals board
 * both render this. `variant` changes only the layout; in the drawer, `stages` and `onMove` let the
 * board move the deal (its own rules for won and lost), and `onSaved` closes the drawer.
 */
export function DealDetail({ dealId, variant = "page", stages: boardStages, onMove, onSaved }: {
  dealId: string;
  variant?: "page" | "drawer";
  stages?: PipelineStage[];
  onMove?: (stage: string) => void;
  onSaved?: () => void;
}) {
  const id = encodeURIComponent(dealId);
  const session = useSession();
  const canWrite = can(session, "leads:write");
  const fields = useFieldAccess();
  const valueHidden = fields.hidden("amount");
  // CRM Management → Page Layouts: built-in fields moved into sections or left off the page.
  const arrange = usePageArrangement("deal");
  const drawer = variant === "drawer";

  const result = useApi<Deal>(`/deals/${id}`);
  const spaces = useApi<Array<{ type: string; status: string }>>("/workspaces");
  const financeOn = Boolean(spaces.data?.some((w) => w.type === "finance_accounting" && w.status === "active"));
  const pipeline = usePipelineConfig(true);
  const stages = boardStages ?? pipeline.stages;

  const [eventCursors, setEventCursors] = useState<string[]>([]);
  const history = useApi<DealEvent[]>(result.data ? `/deals/${id}/events?limit=50${eventCursors.length ? `&before_id=${eventCursors.at(-1)}` : ""}` : null);
  // Everyone's tasks on this deal that this person may see (a manager sees the reps'), not only theirs.
  const activities = useApi<Activity[]>(result.data ? `/activities?deal_id=${id}&scope=all&limit=50` : null);
  // The deal's notes, its lead's and its customer's: one store, shown on every record they concern.
  // A page of them (shorter in the drawer); older ones on request.
  const notesPage = drawer ? 10 : 20;
  const notes = useApi<LeadNote[]>(result.data ? `/deals/${id}/notes?limit=${notesPage}` : null);
  const olderNotes = useOlderNotes<LeadNote>(`/deals/${id}/notes`, notesCursor(notes.data, notesPage), notesPage);
  const dealItems = useApi<DealItem[]>(result.data ? `/deals/${id}/items` : null);
  const journey = useApi<JourneyEvent[]>(result.data ? `/contacts/${encodeURIComponent(result.data.customerId)}/journey?limit=50` : null);
  const journeyEvents = useMemo(() => journey.data ?? [], [journey.data]);

  const deal = result.data;
  const [refreshing, setRefreshing] = useState(false);
  const [actOpen, setActOpen] = useState(false);
  const [tab, setTab] = useState<Tab>("overview");
  const [followBody, setFollowBody] = useState("");
  const [followDate, setFollowDate] = useState<string | null>(() => inDays(3));
  const [followSaving, setFollowSaving] = useState(false);
  // Losing a deal from Move stage on the full page: the form below asks why before it is saved.
  const [losing, setLosing] = useState(false);
  const [moving, setMoving] = useState(false);

  async function refresh() {
    setRefreshing(true);
    try {
      await Promise.all([result.reload(), history.reload(), activities.reload(), notes.reload(), journey.reload(), dealItems.reload()]);
    } finally {
      setTimeout(() => setRefreshing(false), 400);
    }
  }

  async function saveFollowUp() {
    if (!deal || followBody.trim().length < 2) return;
    setFollowSaving(true);
    try {
      await api<Activity>("/activities", {
        method: "POST",
        body: JSON.stringify({
          kind: "note",
          subject: "Follow-up note",
          description: followBody.trim(),
          dealId: deal.id,
          contactId: deal.customerId,
          dueAt: followDate ? companyTimeToIso(followDate, "09:00") : null,
          outcome: followDate ? "follow_up" : null,
        }),
      });
      setFollowBody("");
      toast.success(followDate ? `Follow-up saved. Next: ${followUpWords(followDate)}.` : "Note saved");
      notes.reload();
      activities.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setFollowSaving(false);
    }
  }

  // The full page moves a stage itself, as the board does: one click, and Lost asks for the reason.
  async function move(stage: string) {
    if (!deal || moving || deal.stage === stage) return;
    if (stage === "lost") {
      setTab("overview");
      setLosing(true);
      toast.info("Choose why the deal was lost, then save.");
      return;
    }
    setMoving(true);
    try {
      await api<Deal>(`/deals/${deal.id}`, { method: "PUT", body: JSON.stringify({ name: deal.name, amount: deal.amount, stage, expectedCloseAt: deal.expectedCloseAt, lostReason: "", version: deal.version }) });
      toast.success(`Moved to ${stages.find((s) => s.key === stage)?.label ?? stage}`);
      setEventCursors([]);
      await refresh();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setMoving(false);
    }
  }
  const moveTo = onMove ?? ((stage: string) => void move(stage));

  const pipelineStages = stages.filter((s) => s.key !== "lost");
  const currentIdx = pipelineStages.findIndex((s) => s.key === deal?.stage);
  const isLost = deal?.stage === "lost";
  const isWon = deal?.stage === "won";
  // Notes are listed on their own; the activity list is calls, meetings, emails and tasks.
  const tasks = (activities.data ?? []).filter((a) => a.kind !== "note");
  const nextActivity = tasks.find((a) => a.dueAt && !a.completedAt);
  const grid = drawer ? "flex flex-col gap-5" : "grid gap-5 md:grid-cols-5";

  if (!deal) {
    return (
      <div className={drawer ? "p-5" : "mx-auto max-w-5xl p-6"}>
        {!drawer && (
          <Link href={`/deals?${IN_CRM}`} className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
            <ArrowLeft className="size-4" /> Deals
          </Link>
        )}
        {result.error ? <p role="alert" className="mt-6 text-sm text-danger">{result.error}</p> : <p role="status" className="mt-6 text-sm">Loading deal…</p>}
      </div>
    );
  }

  const meta = dealStageMeta[deal.stage] ?? { tone: "neutral" as const, label: deal.stage };

  return (
    <div className={drawer ? "flex flex-col gap-5 p-4" : "mx-auto flex max-w-5xl flex-col gap-5 p-4 sm:p-6"}>
      <div className="flex items-center justify-between gap-2">
        {drawer ? (
          <Link href={`/deals/${deal.id}?${IN_CRM}`} className="flex items-center gap-1 text-xs font-medium text-accent hover:underline">
            <ExternalLink className="size-3" /> Full page
          </Link>
        ) : (
          <Link href={`/deals?${IN_CRM}`} className="group flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground">
            <ArrowLeft className="size-4 transition-transform group-hover:-translate-x-0.5" /> Deals
          </Link>
        )}
        <Button size="sm" variant="secondary" onClick={() => void refresh()} disabled={refreshing} className="gap-1.5">
          <RefreshCw className={cn("size-3.5", refreshing && "animate-spin")} />
          {refreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </div>

      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className={cn("font-semibold", drawer ? "text-lg" : "text-xl")}>{deal.name}</h1>
            <Badge variant={meta.tone}>{meta.label}</Badge>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <Link href={`/customers/${deal.customerId}?${IN_CRM}`} className="flex items-center gap-1 hover:text-accent">
              <Building2 className="size-3.5" />
              {deal.customerName}
              {deal.company && ` · ${deal.company}`}
            </Link>
            {deal.ownerName && <span className="flex items-center gap-1"><User className="size-3.5" />{deal.ownerName}</span>}
            {deal.phone && <span className="flex items-center gap-1 tabular-nums"><Phone className="size-3.5" />{formatPhone(deal.phone)}</span>}
            {deal.leadId && (
              <Link href={`/leads/${deal.leadId}?${IN_CRM}`} className="flex items-center gap-1 hover:text-accent">
                <ExternalLink className="size-3.5" /> Lead #{deal.leadId}
              </Link>
            )}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-6">
            {!valueHidden && !arrange.off("amount") && deal.amount != null && <div>
              <span className="flex items-center gap-1 text-xs text-muted-foreground">Value{fields.readOnly("amount") && <FieldLock label="Deal value" />}</span>
              <p className="flex items-center gap-1 text-xl font-semibold"><IndianRupee className="size-4" />{formatCurrencyINR(Number(deal.amount), false).replace("₹", "").trim()}</p>
            </div>}
            {(isWon || isLost) && deal.closedAt ? (
              <div>
                <span className="text-xs text-muted-foreground">{isWon ? "Won on" : "Lost on"}</span>
                <p className="text-sm font-medium">{formatDate(deal.closedAt)}</p>
              </div>
            ) : deal.expectedCloseAt && !arrange.off("expected_close") && (
              <div>
                <span className="text-xs text-muted-foreground">Expected close</span>
                <p className={cn("text-sm font-medium", deal.expectedCloseAt < todayIst() && !isWon && !isLost && "text-warning")}>
                  {formatDate(deal.expectedCloseAt)}
                  {deal.expectedCloseAt < todayIst() && !isWon && !isLost ? " (overdue)" : ""}
                </p>
              </div>
            )}
            {deal.nextStep && !arrange.off("next_step") && (
              <div className="max-w-xs">
                <span className="text-xs text-muted-foreground">Next step</span>
                <p className="truncate text-sm font-medium">{deal.nextStep}</p>
              </div>
            )}
            {nextActivity && (
              <div>
                <span className="text-xs text-muted-foreground">Next activity</span>
                <p className="flex items-center gap-1 text-sm font-medium text-accent">
                  <CalendarClock className="size-3.5" />
                  {nextActivity.subject}
                  {nextActivity.dueAt && ` · ${formatDate(nextActivity.dueAt, { day: "numeric", month: "short" })}`}
                </p>
              </div>
            )}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {canWrite && (
            <Button size="sm" variant="secondary" onClick={() => setActOpen(true)} className="gap-1.5"><Plus className="size-3.5" /> Log activity</Button>
          )}
          {isWon && financeOn && can(session, "billing:manage") && (
            <Button size="sm" asChild>
              <Link href={`/workspace/finance-accounting?view=invoices&workspace=finance-accounting&deal=${deal.id}`}>Raise invoice</Link>
            </Button>
          )}
        </div>
      </div>

      {/* Pipeline stage bar */}
      {!isLost && (
        <div className="flex gap-1">
          {pipelineStages.map((s, i) => {
            const reached = i <= currentIdx;
            const isCurrent = i === currentIdx;
            return (
              <div key={s.key} className="flex min-w-0 flex-1 flex-col items-center gap-1">
                <div className={cn("h-2 w-full transition-all", reached ? barColor(s.color) : "bg-surface-3", isCurrent && "ring-2 ring-accent/30")} />
                <span className={cn("hidden truncate text-[10px] sm:block", isCurrent ? "font-semibold text-foreground" : "text-muted-foreground")}>{s.label}</span>
              </div>
            );
          })}
        </div>
      )}
      {isLost && deal.lostCategory && (
        <div className="border border-danger/30 bg-danger/5 px-4 py-3">
          <p className="text-sm font-medium text-danger">Deal lost</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{lostWords(deal.lostCategory, deal.lostReason)}</p>
        </div>
      )}

      {/* One-click stage move: the board's own in the drawer, this page's on the full page (both
          ask for a reason when a deal is lost). */}
      {canWrite && !isWon && !isLost && (
        <div>
          <p className="mb-1.5 text-[10px] uppercase tracking-wider text-muted-foreground">Move stage</p>
          <div className="flex flex-wrap gap-1.5">
            {stages.filter((s) => s.key !== deal.stage).map((s) => (
              <button key={s.key} type="button" disabled={moving} onClick={() => moveTo(s.key)} className="inline-flex items-center gap-1.5 border border-border px-2 py-1 text-[11px] font-medium transition-colors hover:bg-surface-2">
                <span className={cn("size-2 rounded-full", s.color)} /> {s.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Tabs */}
      <div className="flex gap-1 overflow-x-auto border-b border-border">
        {(["overview", "pricing", "quotes", "history", "documents"] as const).filter((t) => !valueHidden || (t !== "pricing" && t !== "quotes")).map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            className={cn("shrink-0 border-b-2 px-4 py-2 text-sm font-medium transition-colors", tab === t ? "border-accent text-accent" : "border-transparent text-muted-foreground hover:text-foreground")}
          >
            {t === "overview" ? "Overview" : t === "pricing" ? `Pricing${dealItems.data?.length ? ` (${dealItems.data.length})` : ""}` : t === "quotes" ? "Quotes" : t === "history" ? "History" : "Documents"}
          </button>
        ))}
      </div>

      {tab === "overview" && (
        <div className="flex flex-col gap-5">
          {drawer && <AIRecordPanel kind="deal" id={String(deal.id)} variant="drawer" />}
          <div className={grid}>
            <div className={cn("flex flex-col gap-5", !drawer && "md:col-span-3")}>
              <section className="border border-border bg-surface p-4">
                <h2 className="mb-4 text-sm font-semibold">Deal details</h2>
                {canWrite ? (
                  <DealForm
                    key={`${deal.id}-${deal.version}-${deal.stage}-${losing}`}
                    deal={losing ? { ...deal, stage: "lost" } : deal}
                    amountFromItems={(dealItems.data?.length ?? 0) > 0}
                    onSaved={() => {
                      if (onSaved) return onSaved();
                      setLosing(false);
                      void refresh();
                      setEventCursors([]);
                      toast.success("Deal saved");
                    }}
                  />
                ) : (
                  <dl className="space-y-3 text-sm">
                    {arrange.home("expected_close") && <div><dt className="text-muted-foreground">Expected close</dt><dd>{deal.expectedCloseAt || "Not set"}</dd></div>}
                    {deal.stage === "lost" && (deal.lostCategory || deal.lostReason) && (
                      <div><dt className="text-muted-foreground">Why it was lost</dt><dd>{lostWords(deal.lostCategory, deal.lostReason)}</dd></div>
                    )}
                  </dl>
                )}
                <p className="mt-4 text-xs text-muted-foreground">Created {formatDateTime(deal.createdAt)} · updated {formatDateTime(deal.updatedAt)}</p>
              </section>

              {!fields.hidden("owner") && !arrange.off("owner") && <DealCredit deal={deal} canAssign={can(session, "leads:assign") && !fields.readOnly("owner")} onChanged={() => { result.reload(); history.reload(); }} />}

              {deal.requirement && arrange.home("requirement") && (() => {
                const rs = REQ_STATUS[deal.requirementStatus] ?? REQ_STATUS.received;
                const StatusIcon = rs.icon;
                return (
                  <section className="border border-border bg-surface p-4">
                    <div className="mb-2 flex items-center justify-between">
                      <h2 className="text-sm font-semibold">Requirement</h2>
                      <span className={cn("inline-flex items-center gap-1 border px-2.5 py-0.5 text-[11px] font-semibold", rs.bg, rs.border, rs.text)}>
                        <StatusIcon className="size-3" /> {rs.label}
                      </span>
                    </div>
                    <p className="whitespace-pre-wrap text-sm leading-relaxed text-muted-foreground">{deal.requirement}</p>
                  </section>
                );
              })()}
            </div>

            <div className={cn(!drawer && "md:col-span-2")}>
              {!drawer && <AIRecordPanel kind="deal" id={String(deal.id)} className="mb-5" />}
              <section className="border border-border bg-surface p-4">
                <div className="mb-4 flex items-center justify-between">
                  <h2 className="text-sm font-semibold">Activities</h2>
                  {canWrite && tasks.length > 0 && (
                    <Button size="sm" variant="ghost" onClick={() => setActOpen(true)} className="h-7 gap-1 text-xs"><Plus className="size-3" /> Add</Button>
                  )}
                </div>
                {activities.error && <p className="text-sm text-danger">{activities.error}</p>}
                {!activities.data && !activities.error && <p className="text-sm text-muted-foreground">Loading…</p>}
                {activities.data && tasks.length === 0 && (
                  <div className="py-6 text-center">
                    <ClipboardList className="mx-auto size-8 text-muted-foreground/40" />
                    <p className="mt-2 text-sm text-muted-foreground">No calls, meetings or tasks yet</p>
                    {canWrite && <Button size="sm" variant="secondary" onClick={() => setActOpen(true)} className="mt-3 gap-1.5"><Plus className="size-3.5" /> Log first activity</Button>}
                  </div>
                )}
                {tasks.length > 0 && (
                  <ol className="space-y-3">
                    {tasks.slice(0, 8).map((act) => {
                      const Icon = ACTIVITY_ICONS[act.kind] ?? ClipboardList;
                      return (
                        <li key={act.id} className="flex gap-3">
                          <div className="flex flex-col items-center">
                            <div className={cn("flex size-6 items-center justify-center rounded-full text-white", ACTIVITY_COLORS[act.kind] ?? "bg-slate-400")}><Icon className="size-3" /></div>
                            <div className="mt-1 flex-1 border-l border-border" />
                          </div>
                          <div className="min-w-0 flex-1 pb-3">
                            <div className="flex items-center gap-2">
                              <span className="text-sm font-medium">{act.subject}</span>
                              {act.completedAt && <CheckCircle2 className="size-3.5 text-emerald-500" />}
                              {act.dueAt && !act.completedAt && (
                                <span className="flex items-center gap-0.5 text-xs text-muted-foreground"><Clock className="size-3" />{formatDate(act.dueAt, { day: "numeric", month: "short" })}</span>
                              )}
                            </div>
                            {act.description && <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{act.description}</p>}
                            <p className="mt-1 text-[11px] text-muted-foreground">
                              {formatRelativeTime(act.createdAt)}
                              {(act.assigneeName || act.ownerName) && ` · ${act.assigneeName || act.ownerName}`}
                              {act.outcome && ` · ${act.outcome.replace(/_/g, " ")}`}
                            </p>
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </section>
            </div>
          </div>

          {canWrite && !isWon && !isLost && (
            <section className="border border-accent/30 bg-accent/5 p-4">
              <div className="flex items-center gap-2">
                <CalendarClock className="size-4 text-accent" />
                <h2 className="text-sm font-semibold text-accent">Log a follow-up</h2>
              </div>
              <Textarea aria-label="What happened" value={followBody} onChange={(e) => setFollowBody(e.target.value)} maxLength={2000} className="mt-3 min-h-16 text-sm" placeholder="Spoke to the buyer. They want a quote for 500 cartons by Friday." />
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">Next follow-up</span>
                {FOLLOW_UP_CHOICES.map(([choice, pick]) => {
                  const val = pick();
                  return (
                    <button key={choice} type="button" onClick={() => setFollowDate(val)} className={cn("rounded-full border px-2.5 py-1 text-xs", followDate === val ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:text-foreground")}>
                      {choice}
                    </button>
                  );
                })}
                <Input type="date" aria-label="Next follow-up date" value={followDate ?? ""} min={todayIst()} onChange={(e) => setFollowDate(e.target.value || null)} className="h-8 w-[150px] text-xs" />
                <div className="ml-auto flex items-center gap-3">
                  <span className="text-xs text-muted-foreground">{followDate ? `Next: ${followUpWords(followDate)}` : "No follow-up date"}</span>
                  <Button size="sm" disabled={followSaving || followBody.trim().length < 2} onClick={() => void saveFollowUp()}>{followSaving ? "Saving…" : "Save follow-up"}</Button>
                </div>
              </div>
            </section>
          )}

          <section className="border border-border bg-surface p-4">
            <h2 className="mb-1 text-sm font-semibold">Notes</h2>
            <p className="mb-4 text-xs text-muted-foreground">On this deal, its lead and its customer.</p>
            {notes.error && <p role="alert" className="text-sm text-danger">{notes.error}</p>}
            {!notes.data && !notes.error && <p className="text-sm text-muted-foreground">Loading…</p>}
            {notes.data?.length === 0 && <p className="text-sm text-muted-foreground">No notes yet.</p>}
            <ol className="space-y-3">
              {[...(notes.data ?? []), ...olderNotes.older].map((note) => (
                <li key={note.id} className="border-l-2 border-border pl-3">
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                    <MessageSquareText className="size-3" />
                    <span className="font-medium text-foreground">{note.author ?? "System"}</span>
                    <span>{formatRelativeTime(note.createdAt)}</span>
                    <span>· {NOTE_TITLE[note.about ?? "deal"]}</span>
                    {note.nextFollowUpOn && <Badge variant="outline" className="gap-1 text-[10px]"><CalendarClock className="size-3" /> {followUpWords(note.nextFollowUpOn)}</Badge>}
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-sm">{note.body}</p>
                </li>
              ))}
            </ol>
            <LoadOlderNotes notes={olderNotes} />
          </section>

          <div className={drawer ? "flex flex-col gap-5" : "grid gap-5 md:grid-cols-2"}>
            {journeyEvents.length > 0 && (
              <section className="border border-border bg-surface p-4">
                <h2 className="mb-4 text-sm font-semibold">Journey</h2>
                <ol className="relative">
                  <div className="absolute bottom-0 left-3 top-0 w-px bg-border" />
                  {journeyEvents.slice(0, 8).map((event, idx) => {
                    const jm = JOURNEY_META[event.action] ?? JOURNEY_DEFAULT;
                    const Icon = jm.icon;
                    return (
                      <li key={`${event.action}-${event.createdAt}-${idx}`} className={cn("relative flex gap-3", idx < Math.min(journeyEvents.length, 8) - 1 && "pb-4")}>
                        <div className={cn("relative z-10 flex size-6 shrink-0 items-center justify-center rounded-full", jm.bg)}><Icon className="size-3 text-white" /></div>
                        <div className="min-w-0 flex-1 pt-0.5">
                          <p className="text-xs font-medium leading-tight text-foreground">{event.label}</p>
                          {event.detail && <p className="mt-0.5 text-[11px] leading-snug text-muted-foreground">{event.detail}</p>}
                          <p className="mt-0.5 text-[10px] text-muted-foreground/70">{formatRelativeTime(event.createdAt)}{event.userName && ` · ${event.userName}`}</p>
                        </div>
                      </li>
                    );
                  })}
                </ol>
              </section>
            )}
            <TrackedEmails kind="deal" id={deal.id} />
            <section className="border border-border bg-surface p-4">
              <h2 className="mb-4 text-sm font-semibold">Recent changes</h2>
              {history.error && <p className="text-sm text-danger">{history.error}</p>}
              {!history.data && !history.error && <p className="text-sm text-muted-foreground">Loading…</p>}
              <ol className="space-y-3">
                {history.data?.slice(0, 5).map((event) => (
                  <li key={event.id} className="border-l-2 border-border pl-3">
                    <p className="text-sm font-medium">{eventTitle(event)}</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">{formatRelativeTime(event.createdAt)}{event.userName && ` · by ${event.userName}`}</p>
                    <DealChanges event={event} />
                  </li>
                ))}
              </ol>
              {history.data?.length === 0 && <p className="text-sm text-muted-foreground">No events yet.</p>}
              {(history.data?.length ?? 0) > 5 && <button type="button" onClick={() => setTab("history")} className="mt-3 text-xs text-accent hover:underline">View all history →</button>}
            </section>
          </div>
          {/* People who may edit change built-in fields in the form above; the rest read them here. */}
          <CustomFieldsCard entity="deal" id={deal.id} builtins={canWrite ? pick(dealBuiltins(deal), ["owner", "requirement"]) : dealBuiltins(deal)} />
          <RelatedRecords kind="deal" id={deal.id} label={deal.name} className="border border-border bg-surface p-4" />
        </div>
      )}

      {tab === "pricing" && !valueHidden && (
        <div className="flex flex-col gap-4">
        <PriceBookPanel dealId={deal.id} onChanged={() => dealItems.reload()} />
        <section className="border border-border bg-surface p-4">
          <div className="mb-4">
            <h2 className="text-sm font-semibold">Pricing</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">What this deal is for, line by line: products, services, plans or fees. Catalogue lines start at the price book&apos;s price.</p>
          </div>
          {dealItems.error && <p className="text-sm text-danger">{dealItems.error}</p>}
          {!dealItems.data && !dealItems.error && <p className="text-sm text-muted-foreground">Loading…</p>}
          {dealItems.data && (
            <DealItemsEditor
              key={dealItems.data.map((i) => `${i.id}:${i.lineTotal}:${i.hsn}:${i.gstRate}:${i.priceBookId ?? ""}:${i.listPrice ?? ""}`).join("|")}
              dealId={deal.id}
              items={dealItems.data}
              onChanged={() => { dealItems.reload(); result.reload(); }}
              readOnly={!canWrite || fields.readOnly("amount")}
              closed={isWon || isLost}
            />
          )}
        </section>
        </div>
      )}

      {tab === "quotes" && !valueHidden && (
        <DealQuotes
          dealId={deal.id}
          dealClosed={isWon || isLost}
          canWrite={canWrite}
          canInvoice={financeOn && can(session, "billing:manage")}
          onDealChanged={() => { result.reload(); history.reload(); dealItems.reload(); }}
        />
      )}

      {tab === "history" && (
        <section className="border border-border bg-surface p-4">
          <h2 className="mb-4 text-sm font-semibold">Deal history</h2>
          {history.error && <p className="text-sm text-danger">{history.error}</p>}
          {!history.data && !history.error && <p className="text-sm text-muted-foreground">Loading…</p>}
          <ol className="space-y-4">
            {history.data?.map((event) => (
              <li key={event.id} className="border-l-2 border-border pl-3">
                <p className="text-sm font-medium">{eventTitle(event)}</p>
                <p className="mt-1 text-xs text-muted-foreground">{formatDateTime(event.createdAt)} · {event.userName || (event.userId ? `Member #${event.userId}` : "System")}</p>
                <DealChanges event={event} />
              </li>
            ))}
          </ol>
          {history.data?.length === 0 && <p className="text-sm text-muted-foreground">No events.</p>}
          <div className="mt-4 flex justify-between">
            <Button size="sm" variant="ghost" disabled={!eventCursors.length} onClick={() => setEventCursors(eventCursors.slice(0, -1))}>Newer</Button>
            <Button size="sm" variant="ghost" disabled={history.data?.length !== 50} onClick={() => setEventCursors([...eventCursors, history.data!.at(-1)!.id])}>Older</Button>
          </div>
        </section>
      )}

      {tab === "documents" && (
        <section className="border border-border bg-surface p-4">
          <CrmDocuments entity="deal" id={deal.id} />
        </section>
      )}

      <CallRecordings dealId={deal.id} />
      <ContactConversation contactId={deal.customerId} />
      <CustomerCalls contactId={deal.customerId} />

      <ActivityForm
        open={actOpen}
        onOpenChange={setActOpen}
        dealId={deal.id}
        leadId={deal.leadId}
        contactId={deal.customerId}
        onSaved={() => { activities.reload(); notes.reload(); }}
      />
    </div>
  );
}
