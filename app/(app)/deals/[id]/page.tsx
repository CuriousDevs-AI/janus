"use client";

import { lostWords } from "@/lib/lost-reasons";
import { ContactConversation } from "@/components/chat/contact-conversation";
import { CustomerCalls } from "@/components/calls/customer-call";
import { use, useMemo, useState } from "react";
import { can } from "@/lib/permissions";
import Link from "next/link";
import { toast } from "sonner";
import { useApi } from "@/lib/api/use-api";
import { api, message } from "@/lib/api/client";
import type { Deal, DealEvent, DealItem, Activity, RequirementStatus } from "@/lib/api/types";
import { RecordDocuments } from "@/components/shared/record-documents";
import { CustomFieldsCard } from "@/components/crm/custom-fields-card";
import { todayIso } from "@/lib/today";
import { useSession } from "@/components/auth/session-provider";
import { DealItemsEditor } from "@/components/crm/deal-items";
import { DealForm } from "@/components/deals/deal-form";
import { DealQuotes } from "@/components/deals/deal-quotes";
import { DealCredit } from "@/components/deals/deal-credit";
import { ActivityForm } from "@/components/crm/activity-form";
import { dealStageMeta } from "@/lib/status-meta";
import { formatCurrencyINR, formatDateTime, formatRelativeTime, cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { usePipelineConfig, barColor } from "@/lib/hooks/use-pipeline-config";
import {
  ArrowLeft, RefreshCw, Phone, Video, Mail, ClipboardList, StickyNote,
  CalendarClock, CheckCircle2, Clock, Plus, Building2,
  User, IndianRupee, Inbox, Package, Settings,
} from "lucide-react";

interface JourneyEvent {
  action: string;
  label: string;
  detail: string;
  userName: string | null;
  createdAt: string;
}

const REQ_STATUS: Record<string, { label: string; icon: typeof Phone; bg: string; border: string; text: string }> = {
  received: { label: "Received", icon: Inbox, bg: "bg-slate-50 dark:bg-slate-950", border: "border-slate-200 dark:border-slate-700", text: "text-slate-600 dark:text-slate-400" },
  evaluating: { label: "Evaluating", icon: Clock, bg: "bg-amber-50 dark:bg-amber-950", border: "border-amber-200 dark:border-amber-700", text: "text-amber-600 dark:text-amber-400" },
  available: { label: "Available", icon: Package, bg: "bg-blue-50 dark:bg-blue-950", border: "border-blue-200 dark:border-blue-700", text: "text-blue-600 dark:text-blue-400" },
  customizing: { label: "Customizing", icon: Settings, bg: "bg-violet-50 dark:bg-violet-950", border: "border-violet-200 dark:border-violet-700", text: "text-violet-600 dark:text-violet-400" },
  fulfilled: { label: "Fulfilled", icon: CheckCircle2, bg: "bg-emerald-50 dark:bg-emerald-950", border: "border-emerald-200 dark:border-emerald-700", text: "text-emerald-600 dark:text-emerald-400" },
};

const JOURNEY_META: Record<string, { icon: typeof Phone; bg: string; fg: string }> = {
  "lead.captured": { icon: Plus, bg: "bg-accent", fg: "text-white" },
  "lead.updated": { icon: RefreshCw, bg: "bg-blue-500", fg: "text-white" },
  "lead.assigned": { icon: User, bg: "bg-slate-500", fg: "text-white" },
  "lead.followed_up": { icon: CalendarClock, bg: "bg-amber-500", fg: "text-white" },
  "deal.created": { icon: IndianRupee, bg: "bg-emerald-500", fg: "text-white" },
  "deal.updated": { icon: RefreshCw, bg: "bg-emerald-500", fg: "text-white" },
  "activity.created": { icon: ClipboardList, bg: "bg-accent", fg: "text-white" },
  "activity.completed": { icon: CheckCircle2, bg: "bg-emerald-500", fg: "text-white" },
  "contact.updated": { icon: User, bg: "bg-slate-400", fg: "text-white" },
  "contact.note_added": { icon: StickyNote, bg: "bg-slate-400", fg: "text-white" },
};
const JOURNEY_DEFAULT = { icon: Clock, bg: "bg-muted-foreground", fg: "text-white" };

const todayIst = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const inDays = (days: number) => {
  const d = new Date(`${todayIst()}T12:00:00+05:30`);
  d.setDate(d.getDate() + days);
  return d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
};

const FOLLOW_UP_CHOICES: [string, () => string | null][] = [
  ["Tomorrow", () => inDays(1)],
  ["In 3 days", () => inDays(3)],
  ["Next week", () => inDays(7)],
  ["No date", () => null],
];

const ACTIVITY_ICONS: Record<string, typeof Phone> = {
  call: Phone,
  meeting: Video,
  email: Mail,
  task: ClipboardList,
  note: StickyNote,
};

const ACTIVITY_COLORS: Record<string, string> = {
  call: "bg-blue-500",
  meeting: "bg-violet-500",
  email: "bg-amber-500",
  task: "bg-cyan-500",
  note: "bg-slate-400",
};

function followUpWords(day: string) {
  const days = Math.round(
    (new Date(`${day}T12:00:00+05:30`).getTime() - new Date(`${todayIst()}T12:00:00+05:30`).getTime()) / 86_400_000,
  );
  const date = new Date(`${day}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  return days < 0
    ? `${date} · ${-days}d overdue`
    : days === 0
      ? `${date} · today`
      : days === 1
        ? `${date} · tomorrow`
        : `${date} · in ${days}d`;
}

export default function DealPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const session = useSession();
  const canWrite = can(session, "leads:write");

  const result = useApi<Deal>(`/deals/${encodeURIComponent(id)}`);
  const spaces = useApi<Array<{ type: string; status: string }>>("/workspaces");
  const financeOn = Boolean(spaces.data?.some((w) => w.type === "finance_accounting" && w.status === "active"));

  const pipeline = usePipelineConfig(true);
  const { stages } = pipeline;

  const [eventCursors, setEventCursors] = useState<string[]>([]);
  const history = useApi<DealEvent[]>(
    result.data ? `/deals/${id}/events?limit=50${eventCursors.length ? `&before_id=${eventCursors.at(-1)}` : ""}` : null,
  );

  const activities = useApi<Activity[]>(result.data ? `/activities?deal_id=${id}&scope=all&limit=50` : null);
  const dealItems = useApi<DealItem[]>(result.data ? `/deals/${id}/items` : null);

  const journey = useApi<JourneyEvent[]>(
    result.data ? `/contacts/${encodeURIComponent(result.data.customerId)}/journey?limit=50` : null,
  );
  const journeyEvents = useMemo(() => journey.data ?? [], [journey.data]);

  const deal = result.data;
  const [refreshing, setRefreshing] = useState(false);
  const [actOpen, setActOpen] = useState(false);
  const [tab, setTab] = useState<"overview" | "pricing" | "quotes" | "history" | "documents">("overview");

  // Follow-up state
  const [followBody, setFollowBody] = useState("");
  const [followDate, setFollowDate] = useState<string | null>(() => inDays(3));
  const [followSaving, setFollowSaving] = useState(false);

  async function refresh() {
    setRefreshing(true);
    try {
      await Promise.all([result.reload(), history.reload(), activities.reload(), journey.reload(), dealItems.reload()]);
    } finally {
      setTimeout(() => setRefreshing(false), 400);
    }
  }

  async function saveFollowUp() {
    if (followBody.trim().length < 2) return;
    setFollowSaving(true);
    try {
      await api<Activity>("/activities", {
        method: "POST",
        body: JSON.stringify({
          kind: "note",
          subject: "Follow-up note",
          description: followBody.trim(),
          dealId: id,
          contactId: deal!.customerId,
          dueAt: followDate ? `${followDate}T09:00:00+05:30` : null,
          outcome: followDate ? "follow_up" : null,
        }),
      });
      setFollowBody("");
      toast.success(followDate ? `Follow-up saved — next: ${followUpWords(followDate)}` : "Note saved");
      activities.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setFollowSaving(false);
    }
  }

  const pipelineStages = stages.filter((s) => s.key !== "lost");
  const currentIdx = pipelineStages.findIndex((s) => s.key === deal?.stage);
  const isLost = deal?.stage === "lost";
  const isWon = deal?.stage === "won";

  const nextActivity = activities.data?.find((a) => a.dueAt && !a.completedAt);

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5 p-6">
      {/* Top bar */}
      <div className="flex items-center justify-between">
        <Link
          href="/deals"
          className="group flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground"
        >
          <ArrowLeft className="size-4 transition-transform group-hover:-translate-x-0.5" />
          Deals
        </Link>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => void refresh()}
          disabled={refreshing}
          className="gap-1.5"
        >
          <RefreshCw className={cn("size-3.5", refreshing && "animate-spin")} />
          {refreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </div>

      {result.error && <p role="alert" className="text-sm text-danger">{result.error}</p>}
      {!deal && !result.error && <p role="status">Loading deal…</p>}

      {deal && (
        <>
          {/* Header */}
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-xl font-semibold">{deal.name}</h1>
                <Badge variant={dealStageMeta[deal.stage].tone}>
                  {dealStageMeta[deal.stage].label}
                </Badge>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
                <Link href={`/customers/${deal.customerId}`} className="flex items-center gap-1 hover:text-accent">
                  <Building2 className="size-3.5" />
                  {deal.customerName}
                  {deal.company && ` · ${deal.company}`}
                </Link>
                {deal.ownerName && (
                  <span className="flex items-center gap-1">
                    <User className="size-3.5" />
                    {deal.ownerName}
                  </span>
                )}
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-6">
                <div>
                  <span className="text-xs text-muted-foreground">Value</span>
                  <p className="flex items-center gap-1 text-xl font-semibold">
                    <IndianRupee className="size-4" />
                    {formatCurrencyINR(Number(deal.amount), false).replace("₹", "").trim()}
                  </p>
                </div>
                {deal.expectedCloseAt && (
                  <div>
                    <span className="text-xs text-muted-foreground">Expected close</span>
                    <p className="text-sm font-medium">
                      {new Date(`${deal.expectedCloseAt}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}
                    </p>
                  </div>
                )}
                {deal.nextStep && (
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
                      {nextActivity.dueAt && ` · ${new Date(nextActivity.dueAt).toLocaleDateString("en-IN", { day: "numeric", month: "short" })}`}
                    </p>
                  </div>
                )}
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              {canWrite && (
                <Button size="sm" variant="secondary" onClick={() => setActOpen(true)} className="gap-1.5">
                  <Plus className="size-3.5" /> Log activity
                </Button>
              )}
              {isWon && financeOn && can(session, "billing:manage") && (
                <Button size="sm" asChild>
                  <Link href={`/workspace/finance-accounting?view=invoices&workspace=finance-accounting&deal=${deal.id}`}>
                    Raise invoice
                  </Link>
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
                  <div key={s.key} className="flex flex-1 flex-col items-center gap-1">
                    <div
                      className={cn(
                        "h-2 w-full rounded-full transition-all",
                        reached ? barColor(s.color) : "bg-surface-3",
                        isCurrent && "ring-2 ring-accent/30",
                      )}
                    />
                    <span className={cn("text-[10px]", isCurrent ? "font-semibold text-foreground" : "text-muted-foreground")}>
                      {s.label}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {isLost && deal.lostCategory && (
            <div className="rounded-lg border border-danger/30 bg-danger/5 px-4 py-3">
              <p className="text-sm font-medium text-danger">Deal lost</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {lostWords(deal.lostCategory, deal.lostReason)}
              </p>
            </div>
          )}

          {/* Tabs */}
          <div className="flex gap-1 border-b border-border">
            {(["overview", "pricing", "quotes", "history", "documents"] as const).map((t) => (
              <button
                key={t}
                onClick={() => setTab(t)}
                className={cn(
                  "border-b-2 px-4 py-2 text-sm font-medium transition-colors",
                  tab === t
                    ? "border-accent text-accent"
                    : "border-transparent text-muted-foreground hover:text-foreground",
                )}
              >
                {t === "overview" ? "Overview" : t === "pricing" ? `Pricing${dealItems.data?.length ? ` (${dealItems.data.length})` : ""}` : t === "quotes" ? "Quotes" : t === "history" ? "History" : "Documents"}
              </button>
            ))}
          </div>

          {/* Overview tab */}
          {tab === "overview" && (
            <div className="flex flex-col gap-5">
              {/* Top row: Deal details + Activities side by side */}
              <div className="grid gap-5 md:grid-cols-5">
                {/* Left 3/5: Deal details + Requirement */}
                <div className="flex flex-col gap-5 md:col-span-3">
                  <section className="rounded-lg border border-border bg-surface p-4">
                    <h2 className="mb-4 text-sm font-semibold">Deal details</h2>
                    {canWrite ? (
                      <DealForm
                        key={`${deal.id}-${deal.version}`}
                        deal={deal}
                        amountFromItems={(dealItems.data?.length ?? 0) > 0}
                        onSaved={() => {
                          refresh();
                          setEventCursors([]);
                          toast.success("Deal saved");
                        }}
                      />
                    ) : (
                      <dl className="space-y-3 text-sm">
                        <div>
                          <dt className="text-muted-foreground">Expected close</dt>
                          <dd>{deal.expectedCloseAt || "Not set"}</dd>
                        </div>
                        {deal.stage === "lost" && (deal.lostCategory || deal.lostReason) && (
                          <div>
                            <dt className="text-muted-foreground">Why it was lost</dt>
                            <dd>{lostWords(deal.lostCategory, deal.lostReason)}</dd>
                          </div>
                        )}
                      </dl>
                    )}
                    <p className="mt-4 text-xs text-muted-foreground">
                      Updated {formatDateTime(deal.updatedAt)}
                    </p>
                  </section>

                  <DealCredit
                    deal={deal}
                    canAssign={can(session, "leads:assign")}
                    onChanged={() => { result.reload(); history.reload(); }}
                  />

                  {deal.requirement && (() => {
                    const rs = REQ_STATUS[deal.requirementStatus] ?? REQ_STATUS.received;
                    const StatusIcon = rs.icon;
                    return (
                      <section className="rounded-lg border border-border bg-surface p-4">
                        <div className="flex items-center justify-between mb-2">
                          <h2 className="text-sm font-semibold">Requirement</h2>
                          <span className={cn("inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold", rs.bg, rs.border, rs.text)}>
                            <StatusIcon className="size-3" />
                            {rs.label}
                          </span>
                        </div>
                        <p className="text-sm leading-relaxed whitespace-pre-wrap text-muted-foreground">{deal.requirement}</p>
                      </section>
                    );
                  })()}
                </div>

                {/* Right 2/5: Activities */}
                <div className="md:col-span-2">
                  <section className="rounded-lg border border-border bg-surface p-4">
                    <div className="mb-4 flex items-center justify-between">
                      <h2 className="text-sm font-semibold">Activities</h2>
                      {canWrite && activities.data && activities.data.length > 0 && (
                        <Button size="sm" variant="ghost" onClick={() => setActOpen(true)} className="h-7 gap-1 text-xs">
                          <Plus className="size-3" /> Add
                        </Button>
                      )}
                    </div>
                    {activities.error && <p className="text-sm text-danger">{activities.error}</p>}
                    {!activities.data && !activities.error && <p className="text-sm text-muted-foreground">Loading…</p>}
                    {activities.data?.length === 0 && (
                      <div className="py-6 text-center">
                        <ClipboardList className="mx-auto size-8 text-muted-foreground/40" />
                        <p className="mt-2 text-sm text-muted-foreground">No activities yet</p>
                        {canWrite && (
                          <Button size="sm" variant="secondary" onClick={() => setActOpen(true)} className="mt-3 gap-1.5">
                            <Plus className="size-3.5" /> Log first activity
                          </Button>
                        )}
                      </div>
                    )}
                    {activities.data && activities.data.length > 0 && (
                      <ol className="space-y-3">
                        {activities.data.slice(0, 8).map((act) => {
                          const Icon = ACTIVITY_ICONS[act.kind] ?? ClipboardList;
                          const color = ACTIVITY_COLORS[act.kind] ?? "bg-slate-400";
                          return (
                            <li key={act.id} className="flex gap-3">
                              <div className="flex flex-col items-center">
                                <div className={cn("flex size-6 items-center justify-center rounded-full text-white", color)}>
                                  <Icon className="size-3" />
                                </div>
                                <div className="mt-1 flex-1 border-l border-border" />
                              </div>
                              <div className="min-w-0 flex-1 pb-3">
                                <div className="flex items-center gap-2">
                                  <span className="text-sm font-medium">{act.subject}</span>
                                  {act.completedAt && <CheckCircle2 className="size-3.5 text-emerald-500" />}
                                  {act.dueAt && !act.completedAt && (
                                    <span className="flex items-center gap-0.5 text-xs text-muted-foreground">
                                      <Clock className="size-3" />
                                      {new Date(act.dueAt).toLocaleDateString("en-IN", { day: "numeric", month: "short" })}
                                    </span>
                                  )}
                                </div>
                                {act.description && (
                                  <p className="mt-0.5 text-xs text-muted-foreground line-clamp-2">{act.description}</p>
                                )}
                                <p className="mt-1 text-[11px] text-muted-foreground">
                                  {formatRelativeTime(act.createdAt)}
                                  {act.ownerName && ` · ${act.ownerName}`}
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

              {/* Follow-up box — full width */}
              {canWrite && deal.stage !== "won" && deal.stage !== "lost" && (
                <section className="rounded-lg border border-accent/30 bg-accent/5 p-4">
                  <div className="flex items-center gap-2">
                    <CalendarClock className="size-4 text-accent" />
                    <h2 className="text-sm font-semibold text-accent">Log a follow-up</h2>
                  </div>
                  <Textarea
                    value={followBody}
                    onChange={(e) => setFollowBody(e.target.value)}
                    maxLength={2000}
                    className="mt-3 min-h-16 text-sm"
                    placeholder="Spoke to the buyer. They want a quote for 500 cartons by Friday."
                  />
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <span className="text-xs text-muted-foreground">Next follow-up</span>
                    {FOLLOW_UP_CHOICES.map(([label, pick]) => {
                      const val = pick();
                      return (
                        <button
                          key={label}
                          type="button"
                          onClick={() => setFollowDate(val)}
                          className={cn(
                            "rounded-full border px-2.5 py-1 text-xs",
                            followDate === val
                              ? "border-accent bg-accent-muted text-accent"
                              : "border-border text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {label}
                        </button>
                      );
                    })}
                    <Input
                      type="date"
                      value={followDate ?? ""}
                      min={todayIst()}
                      onChange={(e) => setFollowDate(e.target.value || null)}
                      className="h-8 w-[150px] text-xs"
                    />
                    <div className="ml-auto flex items-center gap-3">
                      <span className="text-xs text-muted-foreground">
                        {followDate ? `Next: ${followUpWords(followDate)}` : "No follow-up date"}
                      </span>
                      <Button
                        size="sm"
                        disabled={followSaving || followBody.trim().length < 2}
                        onClick={() => void saveFollowUp()}
                      >
                        {followSaving ? "Saving…" : "Save follow-up"}
                      </Button>
                    </div>
                  </div>
                </section>
              )}

              {/* Bottom row: Journey + Recent changes side by side */}
              <div className="grid gap-5 md:grid-cols-2">
                {journeyEvents.length > 0 && (
                  <section className="rounded-lg border border-border bg-surface p-4">
                    <h2 className="mb-4 text-sm font-semibold">Journey</h2>
                    <ol className="relative">
                      <div className="absolute left-3 top-0 bottom-0 w-px bg-border" />
                      {journeyEvents.slice(0, 8).map((event, idx) => {
                        const meta = JOURNEY_META[event.action] ?? JOURNEY_DEFAULT;
                        const Icon = meta.icon;
                        const isLast = idx === Math.min(journeyEvents.length, 8) - 1;
                        return (
                          <li key={`${event.action}-${event.createdAt}-${idx}`} className={cn("relative flex gap-3 pl-0", !isLast && "pb-4")}>
                            <div className={cn("relative z-10 flex size-6 shrink-0 items-center justify-center rounded-full", meta.bg)}>
                              <Icon className={cn("size-3", meta.fg)} />
                            </div>
                            <div className="min-w-0 flex-1 pt-0.5">
                              <p className="text-xs font-medium text-foreground leading-tight">{event.label}</p>
                              {event.detail && (
                                <p className="mt-0.5 text-[11px] leading-snug text-muted-foreground">{event.detail}</p>
                              )}
                              <p className="mt-0.5 text-[10px] text-muted-foreground/70">
                                {formatRelativeTime(event.createdAt)}
                                {event.userName && ` · ${event.userName}`}
                              </p>
                            </div>
                          </li>
                        );
                      })}
                    </ol>
                  </section>
                )}

                <section className="rounded-lg border border-border bg-surface p-4">
                  <h2 className="mb-4 text-sm font-semibold">Recent changes</h2>
                  {history.error && <p className="text-sm text-danger">{history.error}</p>}
                  {!history.data && !history.error && <p className="text-sm text-muted-foreground">Loading…</p>}
                  <ol className="space-y-3">
                    {history.data?.slice(0, 5).map((event) => (
                      <li key={event.id} className="border-l-2 border-border pl-3">
                        <p className="text-sm font-medium">
                          {event.action === "deal.created"
                            ? "Deal created"
                            : event.details.from_stage !== event.details.to_stage
                              ? `Stage: ${stageWord(event.details.from_stage)} → ${stageWord(event.details.to_stage)}`
                              : "Deal updated"}
                        </p>
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          {formatRelativeTime(event.createdAt)}
                          {event.userName && ` · by ${event.userName}`}
                        </p>
                        <DealChanges event={event} />
                      </li>
                    ))}
                  </ol>
                  {history.data?.length === 0 && (
                    <p className="text-sm text-muted-foreground">No events yet.</p>
                  )}
                  {(history.data?.length ?? 0) > 5 && (
                    <button
                      onClick={() => setTab("history")}
                      className="mt-3 text-xs text-accent hover:underline"
                    >
                      View all history →
                    </button>
                  )}
                </section>
              </div>
              <CustomFieldsCard entity="deal" id={deal.id} />
            </div>
          )}

          {/* Pricing tab: what the deal is for, line by line */}
          {tab === "pricing" && (
            <section className="rounded-lg border border-border bg-surface p-4">
              <div className="mb-4 flex items-center justify-between">
                <div>
                  <h2 className="text-sm font-semibold">Pricing</h2>
                  <p className="mt-0.5 text-xs text-muted-foreground">What this deal is for, line by line: products, services, plans or fees.</p>
                </div>
              </div>
              {dealItems.error && <p className="text-sm text-danger">{dealItems.error}</p>}
              {!dealItems.data && !dealItems.error && <p className="text-sm text-muted-foreground">Loading…</p>}
              {dealItems.data && (
                <DealItemsEditor
                  key={dealItems.data.map((i) => `${i.id}:${i.lineTotal}:${i.hsn}:${i.gstRate}`).join("|")}
                  dealId={id}
                  items={dealItems.data}
                  onChanged={() => { dealItems.reload(); result.reload(); }}
                  readOnly={!canWrite}
                  closed={isWon || isLost}
                />
              )}
            </section>
          )}

          {tab === "quotes" && (
            <DealQuotes
              dealId={id}
              dealClosed={isWon || isLost}
              canWrite={canWrite}
              canInvoice={financeOn && can(session, "billing:manage")}
              onDealChanged={() => { result.reload(); history.reload(); dealItems.reload(); }}
            />
          )}

          {/* History tab */}
          {tab === "history" && (
            <section className="rounded-lg border border-border bg-surface p-4">
              <h2 className="mb-4 text-sm font-semibold">Deal history</h2>
              {history.error && <p className="text-sm text-danger">{history.error}</p>}
              {!history.data && !history.error && <p className="text-sm text-muted-foreground">Loading…</p>}
              <ol className="space-y-4">
                {history.data?.map((event) => (
                  <li key={event.id} className="border-l-2 border-border pl-3">
                    <p className="text-sm font-medium">
                      {event.action === "deal.created"
                        ? "Deal created"
                        : event.details.from_stage !== event.details.to_stage
                          ? `Stage: ${stageWord(event.details.from_stage)} → ${stageWord(event.details.to_stage)}`
                          : "Deal updated"}
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {formatDateTime(event.createdAt)} ·{" "}
                      {event.userName || (event.userId ? `Member #${event.userId}` : "System")}
                    </p>
                    <DealChanges event={event} />
                  </li>
                ))}
              </ol>
              {history.data?.length === 0 && <p className="text-sm text-muted-foreground">No events.</p>}
              <div className="mt-4 flex justify-between">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={!eventCursors.length}
                  onClick={() => setEventCursors(eventCursors.slice(0, -1))}
                >
                  Newer
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={history.data?.length !== 50}
                  onClick={() => setEventCursors([...eventCursors, history.data!.at(-1)!.id])}
                >
                  Older
                </Button>
              </div>
            </section>
          )}

          {/* Documents tab */}
          {tab === "documents" && (
            <section className="rounded-lg border border-border bg-surface p-4">
              <h2 className="mb-4 text-sm font-semibold">Documents</h2>
              <RecordDocuments recordKind="deal" recordId={deal.id} addedBy={deal.ownerName || "CRM"} today={todayIso()} />
            </section>
          )}

          {/* Contact conversation & calls */}
          <ContactConversation contactId={deal.customerId} />
          <CustomerCalls contactId={deal.customerId} />

          {/* Activity form dialog */}
          <ActivityForm
            open={actOpen}
            onOpenChange={setActOpen}
            dealId={id}
            contactId={deal.customerId}
            onSaved={() => activities.reload()}
          />
        </>
      )}
    </div>
  );
}

function DealChanges({ event }: { event: DealEvent }) {
  const d = event.details;
  const lines: string[] = [];
  if (d.from_stage && d.to_stage && d.from_stage !== d.to_stage)
    lines.push(`Stage changed from ${stageWord(d.from_stage)} to ${stageWord(d.to_stage)}`);
  if (d.from_name && d.to_name && d.from_name !== d.to_name)
    lines.push(`Name changed from "${d.from_name}" to "${d.to_name}"`);
  if (d.from_amount && d.to_amount && d.from_amount !== d.to_amount)
    lines.push(`Value changed from ${formatCurrencyINR(Number(d.from_amount), false)} to ${formatCurrencyINR(Number(d.to_amount), false)}${d.amount_from_quote ? `: the accepted quote ${d.amount_from_quote}, before GST` : ""}`);
  if (d.from_expected_close_at !== undefined && d.to_expected_close_at !== undefined && d.from_expected_close_at !== d.to_expected_close_at) {
    const from = d.from_expected_close_at ? new Date(`${d.from_expected_close_at}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "none";
    const to = d.to_expected_close_at ? new Date(`${d.to_expected_close_at}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "none";
    lines.push(`Expected close changed from ${from} to ${to}`);
  }
  if (d.lost_category || d.lost_reason)
    lines.push(`Lost reason: ${lostWords(String(d.lost_category || ""), String(d.lost_reason || ""))}`);
  if (event.action === "deal.created") {
    if (d.name) lines.push(`Deal: ${d.name}`);
    if (d.amount) lines.push(`Value: ${formatCurrencyINR(Number(d.amount), false)}`);
    if (d.stage) lines.push(`Stage: ${stageWord(d.stage)}`);
    if (d.expected_close_at) lines.push(`Close date: ${new Date(`${d.expected_close_at}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}`);
  }
  if (lines.length === 0) return null;
  return (
    <ul className="mt-1 space-y-0.5">
      {lines.map((line) => (
        <li key={line} className="text-xs text-muted-foreground">• {line}</li>
      ))}
    </ul>
  );
}

function stageWord(stage: unknown) {
  const key = String(stage) as keyof typeof dealStageMeta;
  return dealStageMeta[key]?.label ?? String(stage);
}
