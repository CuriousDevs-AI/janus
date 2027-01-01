"use client";

import { Fragment, useEffect, useMemo, useState } from "react";
import {
  Phone, Video, Mail, ClipboardList, StickyNote,
  CheckCircle2, RefreshCw, Plus, TrendingUp,
  Clock, Users, BarChart3, AlertTriangle, Circle,
  Sun, Sunrise, CalendarDays, ChevronLeft, ChevronRight,
  PhoneCall, MessageSquare, RotateCcw, X,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { APIError, api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { istDay as istDayAfter, istToIso, istWeekday } from "@/lib/today";
import { useSession } from "@/components/auth/session-provider";
import type { Activity, ActivityKind, ActivityBucket, ActivitySummary, ActivityTeamMember, Lead } from "@/lib/api/types";
import { ActivityForm } from "@/components/crm/activity-form";
import { QuickAddBar } from "@/components/crm/quick-add-bar";
import { NewLeadsToCall } from "@/components/crm/new-leads-to-call";
import { PageHeader } from "@/components/shared/page-header";
import { EmptyState } from "@/components/shared/empty-state";
import { MetricCard } from "@/components/shared/metric-card";
import { formatDateTime, cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { SearchInput } from "@/components/shared/search-input";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { apiQuery, useUrlFilters } from "@/lib/hooks/use-url-filters";
import { ExportMenu } from "@/components/crm/list-paging";
import { useCrmLabel } from "@/components/crm/crm-picker";
import { can } from "@/lib/permissions";
import { companyClock, companyDay, companyTimeValue, formatDate, formatTime } from "@/lib/format";
import { CallStatus, CallView } from "@/components/calls/call-recordings";

const KIND_META: Record<ActivityKind, { label: string; icon: typeof Phone; color: string }> = {
  call: { label: "Call", icon: Phone, color: "text-emerald-600 dark:text-emerald-400" },
  meeting: { label: "Meeting", icon: Video, color: "text-blue-600 dark:text-blue-400" },
  email: { label: "Email", icon: Mail, color: "text-amber-600 dark:text-amber-400" },
  task: { label: "Task", icon: ClipboardList, color: "text-rose-600 dark:text-rose-400" },
  note: { label: "Note", icon: StickyNote, color: "text-purple-600 dark:text-purple-400" },
};

const CALL_OUTCOMES: { value: string; label: string }[] = [
  { value: "connected", label: "Connected" },
  { value: "no_answer", label: "No Answer" },
  { value: "busy", label: "Busy" },
  { value: "switched_off", label: "Switched Off" },
  { value: "wrong_number", label: "Wrong Number" },
  { value: "call_back_later", label: "Call Back Later" },
  { value: "interested", label: "Interested" },
  { value: "not_interested", label: "Not Interested" },
];

const MEETING_OUTCOMES: { value: string; label: string }[] = [
  { value: "connected", label: "Completed" },
  { value: "interested", label: "Interested" },
  { value: "not_interested", label: "Not Interested" },
  { value: "follow_up", label: "Follow-up Needed" },
];

const NEXT_STEP_PRESETS: Record<string, { kind: ActivityKind; subject: string; hoursLater: number } | null> = {
  no_answer: { kind: "call", subject: "Retry call", hoursLater: 2 },
  busy: { kind: "call", subject: "Retry call", hoursLater: 1 },
  switched_off: { kind: "call", subject: "Retry call", hoursLater: 4 },
  call_back_later: { kind: "call", subject: "Call back", hoursLater: 24 },
  interested: { kind: "meeting", subject: "Follow-up meeting", hoursLater: 48 },
  not_interested: null,
  connected: null,
  wrong_number: null,
  follow_up: { kind: "call", subject: "Follow-up call", hoursLater: 24 },
};

const SNOOZE_PRESETS = [
  { label: "1 hour", hours: 1 },
  { label: "This evening (5 PM)", hours: -1 },
  { label: "Tomorrow 10 AM", hours: -2 },
  { label: "Next Monday 10 AM", hours: -3 },
];

function snoozeTo(preset: typeof SNOOZE_PRESETS[number]): string {
  const now = new Date();
  if (preset.hours > 0) {
    return new Date(now.getTime() + preset.hours * 3600000).toISOString();
  }
  // Presets are wall-clock times in India, whatever time zone the browser is in.
  if (preset.hours === -1) {
    const evening = istToIso(istDayAfter(now), "17:00");
    return new Date(evening) > now ? evening : istToIso(istDayAfter(now, 1), "17:00");
  }
  if (preset.hours === -2) return istToIso(istDayAfter(now, 1), "10:00");
  const weekday = istWeekday(now);
  const daysUntilMonday = weekday === 0 ? 1 : 8 - weekday;
  return istToIso(istDayAfter(now, daysUntilMonday), "10:00");
}

function formatDue(dueAt: string | null, allDay: boolean): string {
  if (!dueAt) return "No date";
  const d = new Date(dueAt);
  const now = new Date();
  const dueDate = companyDay(d);
  const todayDate = companyDay(now);
  const tomorrowDate = companyDay(new Date(now.getTime() + 86400000));

  let dateStr: string;
  if (dueDate === todayDate) dateStr = "Today";
  else if (dueDate === tomorrowDate) dateStr = "Tomorrow";
  else dateStr = formatDate(d, { day: "numeric", month: "short" });

  if (allDay) return dateStr;
  const time = formatTime(d, { hour: "numeric", minute: "2-digit", hour12: true });
  return `${dateStr} ${time}`;
}

function overdueLabel(dueAt: string): string {
  const due = new Date(dueAt);
  const now = new Date();
  const diff = Math.floor((now.getTime() - due.getTime()) / 86400000);
  if (diff <= 0) return "";
  if (diff === 1) return "1d overdue";
  return `${diff}d overdue`;
}

// The API serves at most 100 rows a call; further rows come page by page with its keyset cursor.
const PAGE_SIZE = 100;

type BucketState = ReturnType<typeof useApi<Activity[]>> & {
  hasMore: boolean;
  loadingMore: boolean;
  loadMore: () => void;
};

function cursorFor(row: Activity, done: boolean): string {
  const stamp = done ? row.completedAt : row.dueAt;
  return `${stamp ?? "null"},${row.id}`;
}

function useBucket(path: string | null): BucketState {
  const first = useApi<Activity[]>(path);
  const [more, setMore] = useState<{ path: string | null; rows: Activity[]; done: boolean }>({ path: null, rows: [], done: false });
  const [loadingMore, setLoadingMore] = useState(false);
  const extra = more.path === path ? more : { path, rows: [] as Activity[], done: false };
  const data = first.data ? [...first.data, ...extra.rows] : first.data;
  const lastBatch = extra.rows.length ? extra.rows.length : (first.data?.length ?? 0);
  const hasMore = !!path && !!first.data && !extra.done && lastBatch >= PAGE_SIZE;

  async function loadMore() {
    const last = data?.at(-1);
    if (!path || !last || loadingMore) return;
    setLoadingMore(true);
    try {
      const cursor = cursorFor(last, path.includes("bucket=done"));
      const rows = await api<Activity[]>(`${path}&cursor=${encodeURIComponent(cursor)}`);
      setMore({ path, rows: [...extra.rows, ...rows], done: rows.length < PAGE_SIZE });
    } catch (e) {
      toast.error(message(e));
    } finally {
      setLoadingMore(false);
    }
  }

  return {
    ...first,
    data,
    hasMore,
    loadingMore,
    loadMore: () => void loadMore(),
    reload: () => {
      setMore({ path: null, rows: [], done: false });
      first.reload();
    },
  };
}

type ViewTab = "my_day" | "board" | "calendar" | "team" | "analysis";

const BUCKET_ORDER: ActivityBucket[] = ["overdue", "today", "upcoming", "later", "no_date"];
const BUCKET_META: Record<string, { label: string; icon: typeof Clock; color: string }> = {
  overdue: { label: "Overdue", icon: AlertTriangle, color: "text-danger" },
  today: { label: "Today", icon: Sun, color: "text-warning" },
  upcoming: { label: "This Week", icon: Sunrise, color: "text-info" },
  later: { label: "Later", icon: CalendarDays, color: "text-muted-foreground" },
  no_date: { label: "No Date", icon: Circle, color: "text-muted-foreground" },
  done: { label: "Done", icon: CheckCircle2, color: "text-success" },
};

// The view and its filters are in the page link, so Notifications and the Overview can open
// "overdue tasks for my team" directly, and Back returns to the filters before.
const ACTIVITY_FILTERS = { view: "my_day", scope: "mine", kind: "all", q: "", bucket: "" };

export default function ActivitiesPage() {
  const session = useSession();
  const canWrite = can(session, "leads:write");
  const canAssign = can(session, "leads:assign");
  const { multiCrm, selectedId: crmId } = useCrmContext();
  const crmLabel = useCrmLabel();
  const { filters, setFilters } = useUrlFilters(ACTIVITY_FILTERS);
  const tab = filters.view as ViewTab;
  const setTab = (view: ViewTab) => setFilters({ view });
  const scope = filters.scope;
  const setScope = (value: string) => setFilters({ scope: value });
  const kindFilter = filters.kind;
  const setKindFilter = (kind: string) => setFilters({ kind });
  const searchQuery = filters.q;
  const setSearchQuery = (q: string) => setFilters({ q }, { replace: true });
  const focusBucket = filters.bucket;
  const crmFilter = multiCrm && crmId ? crmId : "all";
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [logOpen, setLogOpen] = useState(false);
  const [callLead, setCallLead] = useState<Lead | null>(null);
  const [showDone, setShowDone] = useState(false);
  const [showWithdrawn, setShowWithdrawn] = useState(false);
  const [drawerActivity, setDrawerActivity] = useState<Activity | null>(null);
  const [editActivity, setEditActivity] = useState<Activity | null>(null);
  // A reminder opens /activities?open=<id>: show that activity.
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("open");
    if (!id || !/^\d+$/.test(id)) return;
    api<Activity>(`/activities/${id}`)
      .then(setDrawerActivity)
      .catch((e) => toast.error(message(e)));
  }, []);

  const crmParam = multiCrm && crmFilter !== "all" ? `&crm_id=${crmFilter}` : "";

  const qp = new URLSearchParams();
  qp.set("scope", scope);
  qp.set("limit", String(PAGE_SIZE));
  if (kindFilter !== "all") qp.set("kind", kindFilter);
  if (searchQuery) qp.set("q", searchQuery);
  if (multiCrm && crmFilter !== "all") qp.set("crm_id", crmFilter);

  // The calendar asks for its own date range, with the same filters as the lists.
  const calQp = new URLSearchParams(qp);
  calQp.delete("limit");
  const calendarQuery = calQp.toString();

  const summary = useApi<ActivitySummary>(`/activities/summary?scope=${scope}${crmParam}`);
  const teamData = useApi<ActivityTeamMember[]>(tab === "team" ? `/activities/team${crmParam ? `?${crmParam.slice(1)}` : ""}` : null);

  const bucketData: Record<string, BucketState> = {
    overdue: useBucket(`/activities?${qp}&bucket=overdue`),
    today: useBucket(`/activities?${qp}&bucket=today`),
    upcoming: useBucket(`/activities?${qp}&bucket=upcoming`),
    later: useBucket(`/activities?${qp}&bucket=later`),
    no_date: useBucket(`/activities?${qp}&bucket=no_date`),
    done: useBucket(showDone ? `/activities?${qp}&bucket=done` : null),
    withdrawn: useBucket(showWithdrawn || focusBucket === "withdrawn" ? `/activities?${qp}&bucket=withdrawn` : null),
  };

  const counts = useMemo(() => summary.data ?? { overdue: 0, today: 0, upcoming: 0, later: 0, noDate: 0, doneToday: 0 }, [summary.data]);

  const [calendarKey, setCalendarKey] = useState(0);

  function reloadAll() {
    summary.reload();
    for (const b of Object.values(bucketData)) b.reload();
    if (tab === "team") teamData.reload();
    setCalendarKey((k) => k + 1);
  }

  const TABS: { key: ViewTab; label: string; icon: typeof Clock }[] = [
    { key: "my_day", label: "My Day", icon: Sun },
    { key: "board", label: "Board", icon: BarChart3 },
    { key: "calendar", label: "Calendar", icon: CalendarDays },
    { key: "team", label: "Team", icon: Users },
    { key: "analysis", label: "Analysis", icon: TrendingUp },
  ];

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      // Like the New Activity button, only for people who may add one.
      if (e.key === "n" && canWrite) { e.preventDefault(); setLogOpen(true); }
      if (e.key === "q") { e.preventDefault(); document.getElementById("quick-add")?.focus(); }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canWrite]);

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Activities"
        description={crmLabel ? `Calls, meetings, emails and tasks in ${crmLabel}.` : "Calls, meetings, emails and tasks — one place for everything"}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <ExportMenu kind="activities" query={apiQuery({ scope, kind: kindFilter !== "all" ? kindFilter : null, q: searchQuery, crm_id: crmFilter !== "all" ? crmFilter : null, bucket: focusBucket || null })} />
            <MorningSummaryToggle />
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger className="w-28 h-8 text-xs"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="mine">Mine</SelectItem>
                <SelectItem value="team">My Team</SelectItem>
                <SelectItem value="all">Everyone</SelectItem>
              </SelectContent>
            </Select>
            <Button size="sm" variant="secondary" aria-label="Refresh" onClick={reloadAll}>
              <RefreshCw className="size-3.5" />
            </Button>
            {canWrite && (
              <Button size="sm" onClick={() => setLogOpen(true)}>
                <Plus className="size-3.5" /> New Activity
              </Button>
            )}
          </div>
        }
      />

      {/* Summary strip */}
      <div className="grid grid-cols-3 gap-3 px-6 pb-3 md:grid-cols-6">
        <MetricCard label="Overdue" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.overdue) : "—"} className={counts.overdue > 0 ? "border-danger/30" : ""} />
        <MetricCard label="Today" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.today) : "—"} />
        <MetricCard label="This Week" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.upcoming) : "—"} />
        <MetricCard label="Later" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.later) : "—"} />
        <MetricCard label="No Date" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.noDate) : "—"} />
        <MetricCard label="Done Today" skeleton={!summary.data && !summary.error} value={summary.data ? String(counts.doneToday) : "—"} className={counts.doneToday > 0 ? "border-success/30" : ""} />
      </div>

      {/* Tab bar + filters */}
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 pb-3 md:px-6">
        {/* Five views do not fit a phone: the tab row scrolls on its own instead of the page. */}
        <div className="-mx-4 flex max-w-[calc(100%+2rem)] gap-1 overflow-x-auto px-4 md:mx-0 md:max-w-full md:px-0">
          {TABS.map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.key}
                onClick={() => setTab(t.key)}
                className={cn(
                  "flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                  tab === t.key ? "bg-primary text-primary-foreground" : "bg-surface-2 text-muted-foreground hover:bg-surface-3",
                )}
              >
                <Icon className="size-3.5" />
                {t.label}
              </button>
            );
          })}
        </div>
        {tab !== "team" && tab !== "analysis" && (
          <>
            <SearchInput value={searchQuery} onChange={setSearchQuery} placeholder="Search activities..." className="w-56" />
            <Select value={kindFilter} onValueChange={setKindFilter}>
              <SelectTrigger className="w-28 h-8 text-xs"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All types</SelectItem>
                <SelectItem value="call">Calls</SelectItem>
                <SelectItem value="meeting">Meetings</SelectItem>
                <SelectItem value="email">Emails</SelectItem>
                <SelectItem value="task">Tasks</SelectItem>
                <SelectItem value="note">Notes</SelectItem>
              </SelectContent>
            </Select>
          </>
        )}
        {focusBucket && (
          <button type="button" onClick={() => setFilters({ bucket: null })} className="inline-flex items-center gap-1 px-2 py-1 text-xs font-semibold text-foreground">
            Only {BUCKET_META[focusBucket]?.label ?? focusBucket} <X className="size-3" />
          </button>
        )}
      </div>

      {/* Content area */}
      <div className="flex-1 overflow-auto">
        {(tab === "my_day" || tab === "board") && canWrite && <QuickAddBar onAdded={reloadAll} />}
        {tab === "my_day" && !focusBucket && !searchQuery && (kindFilter === "all" || kindFilter === "call") && (
          <div className="px-6 pt-4">
            <NewLeadsToCall mine={scope === "mine"} crmId={multiCrm && crmFilter !== "all" ? crmFilter : null} refreshKey={calendarKey} onLog={canWrite ? setCallLead : null} />
          </div>
        )}
        {tab === "my_day" && (
          <MyDayView
            bucketData={bucketData}
            counts={counts}
            focus={focusBucket}
            selected={canWrite ? selected : null}
            canReopen={canWrite}
            onSelect={(id) => setSelected((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; })}
            showDone={showDone || focusBucket === "done"}
            onShowDone={() => setShowDone(true)}
            showWithdrawn={showWithdrawn || focusBucket === "withdrawn"}
            onShowWithdrawn={() => setShowWithdrawn(true)}
            onComplete={reloadAll}
            onReschedule={reloadAll}
            onOpen={setDrawerActivity}
          />
        )}
        {tab === "board" && (
          <BoardView
            bucketData={bucketData}
            counts={counts}
            onComplete={reloadAll}
            onReschedule={reloadAll}
            onOpen={setDrawerActivity}
          />
        )}
        {tab === "calendar" && (
          <CalendarView query={calendarQuery} refreshKey={calendarKey} onOpen={setDrawerActivity} onMoved={reloadAll} />
        )}
        {tab === "team" && (
          <TeamView data={teamData.data ?? []} loading={teamData.loading} />
        )}
        {tab === "analysis" && (
          <AnalysisView params={`scope=${scope}${crmParam}`} counts={counts} teamData={teamData.data} />
        )}
      </div>

      {selected.size > 0 && (
        <BulkBar ids={[...selected]} canAssign={canAssign} onClear={() => setSelected(new Set())} onDone={() => { setSelected(new Set()); reloadAll(); }} />
      )}

      <ActivityForm
        open={logOpen}
        onOpenChange={setLogOpen}
        contactId=""
        onSaved={reloadAll}
      />
      {callLead && (
        <ActivityForm key={`call-${callLead.id}`} open onOpenChange={(o) => { if (!o) setCallLead(null); }} contactId={callLead.customerId} leadId={callLead.id} startLogged onSaved={reloadAll} />
      )}
      <ActivityDrawer
        activity={drawerActivity}
        onClose={() => setDrawerActivity(null)}
        onChange={reloadAll}
        onEdit={(a) => { setDrawerActivity(null); setEditActivity(a); }}
      />
      {editActivity && (
        <ActivityForm
          key={editActivity.id}
          open
          onOpenChange={(o) => { if (!o) setEditActivity(null); }}
          contactId={editActivity.contactId ?? ""}
          activity={editActivity}
          onSaved={reloadAll}
        />
      )}
    </div>
  );
}

/** Changing a task (complete, snooze, move, edit, reopen, delete) and opening its customer's chat
 * need leads:write on the server: someone who may only read is not offered them. */
function useCanWrite() {
  return can(useSession(), "leads:write");
}

/* ═══════════════════════════════════════════════════════════════════════════
   TaskRow — a single activity in list or board view
   ═══════════════════════════════════════════════════════════════════════════ */

function TaskRow({
  activity: a,
  onComplete,
  onReschedule,
  onOpen,
  compact,
}: {
  activity: Activity;
  onComplete: () => void;
  onReschedule: () => void;
  onOpen: (a: Activity) => void;
  compact?: boolean;
}) {
  const meta = KIND_META[a.kind];
  const Icon = meta.icon;
  const isOverdue = !a.completedAt && a.dueAt && new Date(a.dueAt) < new Date();

  return (
    <div
      className={cn(
        // On a phone the due date and actions take their own row, so the subject and the
        // customer keep the card's width.
        "group flex flex-wrap items-center gap-3 border border-border bg-surface p-3 transition-colors hover:bg-surface-2/50 md:flex-nowrap",
        compact ? "rounded-md" : "rounded-lg",
        a.completedAt && "opacity-50",
      )}
    >
      <CompleteButton activity={a} onComplete={onComplete} />
      <div className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg bg-surface-2", meta.color)}>
        <Icon className="size-3.5" />
      </div>
      <div className="min-w-0 flex-1 cursor-pointer" onClick={() => onOpen(a)}>
        <p className={cn("text-sm font-medium break-words md:truncate", a.completedAt && "line-through")}>{a.subject}</p>
        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
          {a.contactName && <span className="font-medium text-foreground">{a.contactName}</span>}
          {a.leadName && <span>· {a.leadName}</span>}
          {a.dealName && <span>· {a.dealName}</span>}
          {a.assigneeName && <span>· {a.assigneeName}</span>}
          {a.recording && <CallStatus call={a.recording} />}
          {a.priority === "high" && <Badge variant="danger" className="text-[9px] px-1">High</Badge>}
          {a.rescheduleCount > 0 && <Badge variant="warning" className="text-[9px] px-1">{a.rescheduleCount}x snoozed</Badge>}
        </div>
      </div>
      <div className="flex w-full items-center gap-1.5 pl-20 md:w-auto md:shrink-0 md:pl-0">
        {a.dueAt && (
          <span className={cn("text-xs whitespace-nowrap", isOverdue ? "font-medium text-danger" : "text-muted-foreground")}>
            {isOverdue ? overdueLabel(a.dueAt) : formatDue(a.dueAt, a.allDay)}
          </span>
        )}
        {!a.completedAt && (
          <div className="ml-auto flex items-center gap-0.5 transition-opacity md:ml-0 md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100">
            <ContactActions activity={a} />
            <SnoozeMenu activityId={a.id} onDone={onReschedule} />
          </div>
        )}
      </div>
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   CompleteButton — click to show outcome popover, or directly complete
   ═══════════════════════════════════════════════════════════════════════════ */

function CompleteButton({ activity: a, onComplete }: { activity: Activity; onComplete: () => void }) {
  const [open, setOpen] = useState(false);
  const [outcome, setOutcome] = useState("");
  const [note, setNote] = useState("");
  const [durationMin, setDurationMin] = useState("");
  const [nextStep, setNextStep] = useState(true);
  const [busy, setBusy] = useState(false);
  const canWrite = useCanWrite();

  const outcomes = a.kind === "call" ? CALL_OUTCOMES : a.kind === "meeting" ? MEETING_OUTCOMES : [];
  const needsOutcome = outcomes.length > 0;

  const preset = outcome ? NEXT_STEP_PRESETS[outcome] : null;

  async function submit() {
    if (needsOutcome && !outcome) {
      toast.error("Pick an outcome");
      return;
    }
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        outcome: outcome || "completed",
        note,
        durationSeconds: durationMin ? parseInt(durationMin) * 60 : null,
      };
      if (nextStep && preset) {
        body.next = {
          kind: preset.kind,
          subject: preset.subject,
          dueAt: new Date(Date.now() + preset.hoursLater * 3600000).toISOString(),
          allDay: false,
        };
      }
      await api(`/activities/${a.id}/complete`, { method: "POST", body: JSON.stringify(body) });
      toast.success(preset && nextStep ? "Completed — next step created" : "Activity completed");
      setOpen(false);
      setOutcome("");
      setNote("");
      setDurationMin("");
      onComplete();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  if (a.completedAt) {
    return <Badge variant="success" className="text-[9px] shrink-0">Done</Badge>;
  }
  if (!canWrite) return null;

  if (!needsOutcome) {
    return (
      <button
        className="flex size-6 shrink-0 items-center justify-center rounded-full border-2 border-border hover:border-success hover:bg-success/10 transition-colors"
        onClick={async () => {
          await api(`/activities/${a.id}/complete`, { method: "POST", body: JSON.stringify({ outcome: "completed" }) });
          toast.success("Activity completed");
          onComplete();
        }}
        title="Mark complete"
      >
        <CheckCircle2 className="size-3.5 text-muted-foreground opacity-0 group-hover:opacity-100" />
      </button>
    );
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          className="flex size-6 shrink-0 items-center justify-center rounded-full border-2 border-border hover:border-success hover:bg-success/10 transition-colors"
          title="Mark complete"
        >
          <CheckCircle2 className="size-3.5 text-muted-foreground opacity-0 group-hover:opacity-100" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-80 p-4" side="right" align="start">
        <p className="text-sm font-semibold mb-3">Complete: {a.subject}</p>
        <div className="space-y-3">
          <div>
            <Label className="text-xs">Outcome</Label>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {outcomes.map((o) => (
                <button
                  key={o.value}
                  onClick={() => setOutcome(o.value)}
                  className={cn(
                    "rounded-md border px-2 py-1 text-xs transition-colors",
                    outcome === o.value
                      ? "border-primary bg-primary/10 text-primary font-medium"
                      : "border-border bg-surface-2 text-muted-foreground hover:bg-surface-3",
                  )}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </div>
          <div>
            <Label className="text-xs">Note (optional)</Label>
            <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} className="mt-1 text-xs" placeholder="What happened..." />
          </div>
          {(a.kind === "call" || a.kind === "meeting") && (
            <div>
              <Label className="text-xs">Duration (minutes)</Label>
              <Input type="number" value={durationMin} onChange={(e) => setDurationMin(e.target.value)} className="mt-1 h-8 text-xs" placeholder="e.g. 15" />
            </div>
          )}
          {preset && (
            <label className="flex items-center gap-2 rounded-lg border border-border bg-surface-2 p-2.5 cursor-pointer">
              <input type="checkbox" checked={nextStep} onChange={(e) => setNextStep(e.target.checked)} className="rounded" />
              <div className="text-xs">
                <span className="font-medium">Create next: </span>
                <span className="text-muted-foreground">{preset.kind} — {preset.subject} in {preset.hoursLater}h</span>
              </div>
            </label>
          )}
          <Button size="sm" className="w-full" onClick={submit} disabled={busy}>
            {busy ? "Saving..." : "Complete"}
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   SnoozeMenu — reschedule with presets or custom date/time
   ═══════════════════════════════════════════════════════════════════════════ */

function SnoozeMenu({ activityId, onDone }: { activityId: string; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [customDate, setCustomDate] = useState("");
  const [customTime, setCustomTime] = useState("10:00");
  const canWrite = useCanWrite();
  if (!canWrite) return null;

  async function snooze(dueAt: string) {
    try {
      await api(`/activities/${activityId}/reschedule`, {
        method: "POST",
        body: JSON.stringify({ dueAt, allDay: false }),
      });
      toast.success("Rescheduled");
      setOpen(false);
      onDone();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function snoozeCustom() {
    if (!customDate) { toast.error("Pick a date"); return; }
    await snooze(istToIso(customDate, customTime));
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button className="flex size-10 items-center justify-center rounded-md hover:bg-surface-3 md:size-7" title="Snooze" aria-label="Snooze">
          <Clock className="size-3.5 text-muted-foreground" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-56 p-2" align="end">
        <p className="px-2 py-1 text-xs font-semibold">Snooze until</p>
        {SNOOZE_PRESETS.map((p) => (
          <button
            key={p.label}
            className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs hover:bg-surface-2"
            onClick={() => snooze(snoozeTo(p))}
          >
            <Clock className="size-3 text-muted-foreground" />
            {p.label}
          </button>
        ))}
        <div className="mt-2 border-t border-border pt-2 px-2 space-y-1.5">
          <Input type="date" aria-label="Snooze until date" value={customDate} onChange={(e) => setCustomDate(e.target.value)} className="h-7 text-xs" />
          <Input type="time" aria-label="Snooze until time" value={customTime} onChange={(e) => setCustomTime(e.target.value)} className="h-7 text-xs" />
          <Button size="sm" variant="secondary" className="w-full text-xs h-7" onClick={snoozeCustom}>Set</Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Moving an activity: drag on the board or calendar, swipe on a phone
   ═══════════════════════════════════════════════════════════════════════════ */

const DRAG_TYPE = "application/x-janus-activity";

interface Moving { id: string; dueAt: string | null; allDay: boolean }

function dragData(a: Activity): string {
  return JSON.stringify({ id: a.id, dueAt: a.dueAt, allDay: a.allDay } satisfies Moving);
}

function readDrag(e: React.DragEvent): Moving | null {
  try {
    const raw = e.dataTransfer.getData(DRAG_TYPE);
    return raw ? (JSON.parse(raw) as Moving) : null;
  } catch {
    return null;
  }
}

/** The company's time of day an activity is set for ("16:30"), or null when it is all day / undated. */
function timeOfDay(m: Moving): string | null {
  if (!m.dueAt || m.allDay) return null;
  return companyTimeValue(new Date(m.dueAt));
}

/** Give it a new day (keeping its time) or a new day and time; null clears the date. */
async function moveActivity(m: Moving, day: string | null, time?: string | null): Promise<void> {
  if (day === null) {
    await api(`/activities/${m.id}`, { method: "PATCH", body: JSON.stringify({ dueAt: null, allDay: false }) });
    return;
  }
  const at = time === undefined ? timeOfDay(m) : time;
  await api(`/activities/${m.id}/reschedule`, {
    method: "POST",
    body: JSON.stringify({ dueAt: istToIso(day, at ?? "10:00"), allDay: !at }),
  });
}

/** Where a board column puts an activity dropped on it; null for columns you cannot drop on. */
function columnDay(bucket: string): string | null | undefined {
  const weekday = istWeekday();
  if (bucket === "today") return istDayAfter(new Date(), 0);
  if (bucket === "upcoming") return istDayAfter(new Date(), 1);
  if (bucket === "later") return istDayAfter(new Date(), weekday === 0 ? 8 : 8 - weekday);
  if (bucket === "no_date") return null;
  return undefined;
}

/** Each person's own switch for the 9:30 email and push of what is due and overdue. */
function MorningSummaryToggle() {
  const setting = useApi<{ enabled: boolean }>("/activities/morning-summary");
  const [busy, setBusy] = useState(false);
  if (!setting.data) return null;
  const on = setting.data.enabled;
  async function flip() {
    setBusy(true);
    try {
      await api("/activities/morning-summary", { method: "PUT", body: JSON.stringify({ enabled: !on }) });
      toast.success(on ? "Morning summary off" : "You will get a summary at 9:30 each morning");
      setting.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      disabled={busy}
      onClick={() => void flip()}
      title="An email and notification at 9:30 AM with what is due today and overdue"
      className="hidden h-8 items-center gap-1.5 border border-border px-2 text-xs text-muted-foreground hover:bg-surface-2 sm:inline-flex"
    >
      <Sunrise className="size-3.5" />
      9:30 summary: <span className="font-medium text-foreground">{on ? "On" : "Off"}</span>
    </button>
  );
}

const CALL_SOON = "Calling turns on when a calling integration is connected in Integrations.";

/**
 * Reach the activity's customer: chat opens their conversation in Chats (inside Janus, so it is kept
 * with the customer); calling stays off until a calling integration is connected.
 */
function ContactActions({ activity: a, labelled }: { activity: Activity; labelled?: boolean }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const canWrite = useCanWrite();
  if (!a.contactId || !canWrite) return null;

  async function openChat(e: React.MouseEvent) {
    e.stopPropagation();
    setBusy(true);
    try {
      const conversation = await api<{ id: string }>("/whatsapp/conversations", {
        method: "POST",
        body: JSON.stringify({ contactId: a.contactId }),
      });
      router.push(`/inbox?c=${conversation.id}`);
    } catch (err) {
      if (err instanceof APIError && err.code === "whatsapp_not_connected") {
        toast.error("Chats need WhatsApp Business connected first.", {
          action: { label: "Open Chats", onClick: () => router.push("/inbox") },
        });
      } else {
        toast.error(message(err));
      }
    } finally {
      setBusy(false);
    }
  }

  if (labelled) {
    return (
      <>
        <Button size="sm" variant="secondary" disabled={busy} onClick={openChat}>
          <MessageSquare className="mr-1 size-3.5 text-info" /> {busy ? "Opening…" : "Chat"}
        </Button>
        {a.contactPhone && (
          <span title={CALL_SOON}>
            <Button size="sm" variant="secondary" disabled aria-label={`Call (${CALL_SOON})`}>
              <PhoneCall className="mr-1 size-3.5" /> Call
            </Button>
          </span>
        )}
      </>
    );
  }
  return (
    <>
      <button
        type="button"
        onClick={openChat}
        disabled={busy}
        className="flex size-10 items-center justify-center hover:bg-surface-3 md:size-7"
        title={`Chat with ${a.contactName ?? "the customer"}`}
        aria-label={`Chat with ${a.contactName ?? "the customer"}`}
      >
        <MessageSquare className="size-3.5 text-info" />
      </button>
      {a.contactPhone && (
        <span
          className="flex size-10 cursor-not-allowed items-center justify-center opacity-40 md:size-7"
          title={CALL_SOON}
          aria-label={`Call (${CALL_SOON})`}
          aria-disabled="true"
        >
          <PhoneCall className="size-3.5" />
        </span>
      )}
    </>
  );
}

const SWIPE = 80;

/**
 * On a phone, swipe a row right to mark it done or left to move it to tomorrow (same time).
 * Only touch moves it; a mouse or a short drag is an ordinary tap.
 */
function SwipeRow({ activity: a, onChanged, children }: { activity: Activity; onChanged: () => void; children: React.ReactNode }) {
  const [dx, setDx] = useState(0);
  const [start, setStart] = useState<{ x: number; y: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const canWrite = useCanWrite();
  const open = canWrite && !a.completedAt;

  async function act(direction: "done" | "tomorrow") {
    setBusy(true);
    try {
      if (direction === "done") {
        await api(`/activities/${a.id}/complete`, { method: "POST", body: JSON.stringify({}) });
        toast.success("Marked done");
      } else {
        await moveActivity({ id: a.id, dueAt: a.dueAt, allDay: a.allDay }, istDayAfter(new Date(), 1));
        toast.success("Moved to tomorrow");
      }
      onChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
      setDx(0);
    }
  }

  return (
    <div className="relative overflow-hidden">
      {dx !== 0 && (
        <div className={cn("absolute inset-0 flex items-center px-4 text-xs font-semibold", dx > 0 ? "justify-start bg-success/15 text-success" : "justify-end bg-surface-3 text-foreground")}>
          {dx > 0 ? "Done" : "Tomorrow"}
        </div>
      )}
      <div
        style={{ transform: dx ? `translateX(${dx}px)` : undefined, touchAction: "pan-y" }}
        className={cn("relative transition-transform", start && "transition-none", busy && "opacity-60")}
        onPointerDown={(e) => { if (open && e.pointerType === "touch") setStart({ x: e.clientX, y: e.clientY }); }}
        onPointerMove={(e) => {
          if (!start) return;
          const x = e.clientX - start.x;
          if (Math.abs(e.clientY - start.y) > Math.abs(x)) { setStart(null); setDx(0); return; }
          setDx(Math.max(-120, Math.min(120, x)));
        }}
        onPointerUp={() => {
          if (!start) return;
          setStart(null);
          if (dx >= SWIPE) void act("done");
          else if (dx <= -SWIPE) void act("tomorrow");
          else setDx(0);
        }}
        onPointerCancel={() => { setStart(null); setDx(0); }}
      >
        {children}
      </div>
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   My Day View — grouped list by bucket
   ═══════════════════════════════════════════════════════════════════════════ */

function MyDayView({
  bucketData,
  counts,
  focus,
  selected,
  canReopen,
  onSelect,
  showDone,
  onShowDone,
  showWithdrawn,
  onShowWithdrawn,
  onComplete,
  onReschedule,
  onOpen,
}: {
  bucketData: Record<string, BucketState>;
  counts: ActivitySummary;
  /** Only this bucket (from the link's ?bucket=), or every bucket when empty. */
  focus: string;
  /** Ticked activities for a change to many at once; null when this person cannot change them. */
  selected: Set<string> | null;
  /** Reopen is the server's leads:write rule: the list holds only tasks this person may see. */
  canReopen: boolean;
  onSelect: (id: string) => void;
  showDone: boolean;
  onShowDone: () => void;
  /** Follow-ups Janus closed (their deal or lead was decided, or a note covered them), each with Reopen. */
  showWithdrawn: boolean;
  onShowWithdrawn: () => void;
  onComplete: () => void;
  onReschedule: () => void;
  onOpen: (a: Activity) => void;
}) {
  return (
    <div className="px-6 py-4 space-y-5">
      {BUCKET_ORDER.filter((bucket) => !focus || focus === bucket).map((bucket) => {
        const meta = BUCKET_META[bucket];
        const Icon = meta.icon;
        const data = bucketData[bucket]?.data ?? [];
        const count = bucket === "overdue" ? counts.overdue
          : bucket === "today" ? counts.today
          : bucket === "upcoming" ? counts.upcoming
          : bucket === "later" ? counts.later
          : counts.noDate;

        if (count === 0 && data.length === 0) return null;

        return (
          <section key={bucket}>
            <div className="flex items-center gap-2 mb-2">
              <Icon className={cn("size-4", meta.color)} />
              <h3 className="text-sm font-semibold">{meta.label}</h3>
              <Badge variant="neutral" className="text-[10px]">{count}</Badge>
            </div>
            {bucketData[bucket]?.error ? (
              <p role="alert" className="text-xs text-danger pl-6">{bucketData[bucket]?.error}</p>
            ) : data.length === 0 ? (
              <p className="text-xs text-muted-foreground pl-6">Loading...</p>
            ) : (
              <div className="space-y-1.5">
                {data.map((a) => (
                  <div key={a.id} className="flex items-center gap-2">
                    {selected && <Checkbox aria-label={`Select ${a.subject}`} checked={selected.has(a.id)} onCheckedChange={() => onSelect(a.id)} />}
                    <div className="min-w-0 flex-1">
                      <SwipeRow activity={a} onChanged={onReschedule}>
                        <TaskRow activity={a} onComplete={onComplete} onReschedule={onReschedule} onOpen={onOpen} />
                      </SwipeRow>
                    </div>
                  </div>
                ))}
                <LoadMore state={bucketData[bucket]} shown={data.length} total={count} />
              </div>
            )}
          </section>
        );
      })}

      {focus && focus !== "done" ? null : !showDone ? (
        <button className="flex items-center gap-2 text-xs text-muted-foreground hover:text-foreground transition-colors" onClick={onShowDone}>
          <CheckCircle2 className="size-3.5" />
          Show completed ({counts.doneToday} done today)
        </button>
      ) : (
        <section>
          <div className="flex items-center gap-2 mb-2">
            <CheckCircle2 className="size-4 text-success" />
            <h3 className="text-sm font-semibold">Done</h3>
          </div>
          <div className="space-y-1.5">
            {(bucketData.done?.data ?? []).map((a) => (
              <TaskRow key={a.id} activity={a} onComplete={onComplete} onReschedule={onReschedule} onOpen={onOpen} />
            ))}
            <LoadMore state={bucketData.done} shown={bucketData.done?.data?.length ?? 0} />
          </div>
        </section>
      )}

      {focus && focus !== "withdrawn" ? null : !showWithdrawn ? (
        <button className="flex items-center gap-2 text-xs text-muted-foreground hover:text-foreground transition-colors" onClick={onShowWithdrawn}>
          <RotateCcw className="size-3.5" />
          Show withdrawn (follow-ups Janus closed)
        </button>
      ) : (
        <section>
          <div className="flex items-center gap-2 mb-2">
            <RotateCcw className="size-4 text-muted-foreground" />
            <h3 className="text-sm font-semibold">Withdrawn</h3>
          </div>
          {bucketData.withdrawn?.error ? (
            <p role="alert" className="text-xs text-danger pl-6">{bucketData.withdrawn.error}</p>
          ) : !bucketData.withdrawn?.data ? (
            <p className="text-xs text-muted-foreground pl-6">Loading...</p>
          ) : bucketData.withdrawn.data.length === 0 ? (
            <p className="text-xs text-muted-foreground pl-6">No withdrawn follow-ups.</p>
          ) : (
            <div className="space-y-1.5">
              {bucketData.withdrawn.data.map((a) => (
                <WithdrawnRow key={a.id} activity={a} canReopen={canReopen} onReopened={onComplete} />
              ))}
              <LoadMore state={bucketData.withdrawn} shown={bucketData.withdrawn.data.length} />
            </div>
          )}
        </section>
      )}
    </div>
  );
}

/** A follow-up Janus withdrew: what it was, why it closed, and Reopen to put it back on the list. */
function WithdrawnRow({ activity: a, canReopen, onReopened }: { activity: Activity; canReopen: boolean; onReopened: () => void }) {
  const [busy, setBusy] = useState(false);
  const meta = KIND_META[a.kind];
  const Icon = meta.icon;

  async function reopen() {
    setBusy(true);
    try {
      await api(`/activities/${a.id}/reopen`, { method: "POST" });
      toast.success("Follow-up reopened");
      onReopened();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface p-3 md:flex-nowrap">
      <div className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg bg-surface-2", meta.color)}>
        <Icon className="size-3.5" />
      </div>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium break-words md:truncate">{a.subject}</p>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {[a.contactName, a.dealName ?? a.leadName, a.outcomeNote && `Closed: ${a.outcomeNote}`].filter(Boolean).join(" · ")}
        </p>
      </div>
      {a.dueAt && <span className="text-xs whitespace-nowrap text-muted-foreground">{formatDue(a.dueAt, a.allDay)}</span>}
      {canReopen && (
        <Button size="sm" variant="outline" className="h-9" disabled={busy} onClick={reopen}>
          {busy ? "Reopening..." : "Reopen"}
        </Button>
      )}
    </div>
  );
}

function LoadMore({ state, shown, total }: { state?: BucketState; shown: number; total?: number }) {
  if (!state?.hasMore) return null;
  return (
    <Button size="sm" variant="ghost" className="h-8 text-xs" disabled={state.loadingMore} onClick={state.loadMore}>
      {state.loadingMore ? "Loading..." : total ? `Show more (${shown} of ${total})` : "Show more"}
    </Button>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Board View — one column per bucket, compact cards, paged per column
   ═══════════════════════════════════════════════════════════════════════════ */

function bucketTotal(bucket: string, counts: ActivitySummary): number {
  if (bucket === "overdue") return counts.overdue;
  if (bucket === "today") return counts.today;
  if (bucket === "upcoming") return counts.upcoming;
  if (bucket === "later") return counts.later;
  return counts.noDate;
}

function BoardView({
  bucketData,
  counts,
  onComplete,
  onReschedule,
  onOpen,
}: {
  bucketData: Record<string, BucketState>;
  counts: ActivitySummary;
  onComplete: () => void;
  onReschedule: () => void;
  onOpen: (a: Activity) => void;
}) {
  // scroll-px matches px, so snapping keeps the gap from the sidebar instead of pulling the first
  // column to the edge.
  return (
    <div className="flex snap-x snap-mandatory scroll-px-4 gap-3 overflow-x-auto px-4 py-4 md:scroll-px-6 md:px-6">
      {BUCKET_ORDER.map((bucket) => {
        const meta = BUCKET_META[bucket];
        const Icon = meta.icon;
        const state = bucketData[bucket];
        const data = state?.data ?? [];
        const total = bucketTotal(bucket, counts);
        const target = columnDay(bucket);
        const droppable = target !== undefined;
        return (
          <section
            key={bucket}
            aria-label={meta.label}
            onDragOver={droppable ? (e) => { if (e.dataTransfer.types.includes(DRAG_TYPE)) { e.preventDefault(); e.currentTarget.dataset.over = "1"; } } : undefined}
            onDragLeave={(e) => { delete e.currentTarget.dataset.over; }}
            onDrop={droppable ? async (e) => {
              e.preventDefault();
              delete e.currentTarget.dataset.over;
              const moving = readDrag(e);
              if (!moving) return;
              try {
                await moveActivity(moving, target ?? null);
                toast.success(target ? `Moved to ${meta.label.toLowerCase()}` : "Date cleared");
                onReschedule();
              } catch (err) {
                toast.error(message(err));
              }
            } : undefined}
            className="flex max-h-[calc(100dvh-20rem)] min-h-64 w-[85vw] shrink-0 snap-start flex-col border border-border bg-surface-2/40 data-[over]:border-accent data-[over]:bg-accent/5 sm:w-72"
          >
            <header className="flex items-center gap-2 border-b border-border bg-surface px-3 py-2.5">
              <Icon className={cn("size-3.5", meta.color)} />
              <span className="text-xs font-semibold">{meta.label}</span>
              <Badge variant="neutral" className="ml-auto text-[10px] tabular-nums">{total}</Badge>
            </header>
            <div className="flex-1 space-y-2 overflow-y-auto p-2">
              {state?.error ? (
                <p role="alert" className="px-1 py-6 text-center text-xs text-danger">{state.error}</p>
              ) : state?.loading && data.length === 0 ? (
                <p className="py-8 text-center text-xs text-muted-foreground">Loading...</p>
              ) : data.length === 0 ? (
                <p className="py-8 text-center text-xs text-muted-foreground">Nothing here</p>
              ) : (
                data.map((a) => (
                  <BoardCard key={a.id} activity={a} onComplete={onComplete} onReschedule={onReschedule} onOpen={onOpen} />
                ))
              )}
              {state?.hasMore && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-8 w-full text-xs"
                  disabled={state.loadingMore}
                  onClick={state.loadMore}
                >
                  {state.loadingMore ? "Loading..." : `Show more (${data.length} of ${total})`}
                </Button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function BoardCard({
  activity: a,
  onComplete,
  onReschedule,
  onOpen,
}: {
  activity: Activity;
  onComplete: () => void;
  onReschedule: () => void;
  onOpen: (a: Activity) => void;
}) {
  const meta = KIND_META[a.kind];
  const Icon = meta.icon;
  const isOverdue = !a.completedAt && !!a.dueAt && new Date(a.dueAt) < new Date();
  const context = [a.leadName, a.dealName].filter(Boolean).join(" · ");
  const movable = useCanWrite() && !a.completedAt;
  return (
    <article
      draggable={movable}
      onDragStart={(e) => { e.dataTransfer.setData(DRAG_TYPE, dragData(a)); e.dataTransfer.effectAllowed = "move"; }}
      className={cn("group border border-border bg-surface p-2.5 transition-colors hover:border-accent/40", movable && "md:cursor-grab", a.completedAt && "opacity-60")}
    >
      <div className="flex items-start gap-2">
        <div className="pt-0.5">
          <CompleteButton activity={a} onComplete={onComplete} />
        </div>
        <button type="button" className="min-w-0 flex-1 text-left" onClick={() => onOpen(a)}>
          <p className={cn("line-clamp-2 text-[13px] font-medium leading-snug", a.completedAt && "line-through")}>{a.subject}</p>
          {a.contactName && <p className="mt-0.5 truncate text-xs text-foreground/80">{a.contactName}</p>}
          {context && <p className="truncate text-[11px] text-muted-foreground">{context}</p>}
        </button>
        <Icon className={cn("mt-0.5 size-3.5 shrink-0", meta.color)} aria-label={meta.label} />
      </div>
      <div className="mt-2 flex items-center gap-1.5 pl-7">
        {a.dueAt ? (
          <span className={cn("text-[11px] whitespace-nowrap", isOverdue ? "font-medium text-danger" : "text-muted-foreground")}>
            {isOverdue ? overdueLabel(a.dueAt) || formatDue(a.dueAt, a.allDay) : formatDue(a.dueAt, a.allDay)}
          </span>
        ) : (
          <span className="text-[11px] text-muted-foreground">No date</span>
        )}
        {a.recording && <CallStatus call={a.recording} />}
        {a.priority === "high" && <Badge variant="danger" className="px-1 text-[9px]">High</Badge>}
        {a.rescheduleCount > 0 && <Badge variant="warning" className="px-1 text-[9px]">{a.rescheduleCount}x</Badge>}
        {!a.completedAt && (
          <div className="ml-auto flex items-center gap-0.5 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100">
            <ContactActions activity={a} />
            <SnoozeMenu activityId={a.id} onDone={onReschedule} />
          </div>
        )}
      </div>
    </article>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Calendar View — month and week, fetched for the visible range (India time)
   ═══════════════════════════════════════════════════════════════════════════ */

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function ymd(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function istDay(iso: string): string {
  return companyDay(new Date(iso));
}

function istTime(iso: string): string {
  return formatTime(iso, { hour: "numeric", minute: "2-digit", hour12: true });
}

/** Monday-first days covering the anchor's month (6 rows at most) or its week. */
function calendarDays(anchor: Date, mode: "month" | "week"): Date[] {
  const start = mode === "month" ? new Date(anchor.getFullYear(), anchor.getMonth(), 1) : new Date(anchor);
  const offset = (start.getDay() + 6) % 7;
  start.setDate(start.getDate() - offset);
  const count = mode === "week" ? 7 : (() => {
    const last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0);
    const span = Math.ceil(((last.getTime() - start.getTime()) / 86400000 + 1) / 7) * 7;
    return span;
  })();
  return Array.from({ length: count }, (_, i) => new Date(start.getFullYear(), start.getMonth(), start.getDate() + i));
}

function useRangeActivities(query: string, from: string, to: string, refreshKey: number) {
  const [state, setState] = useState<{ key: string; rows: Activity[]; error?: string; capped: boolean } | null>(null);
  const key = `${query}|${from}|${to}|${refreshKey}`;
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const rows: Activity[] = [];
      let cursor: string | null = null;
      try {
        // Page through the range; 10 pages (1,000 items) is far beyond one month of one team.
        for (let page = 0; page < 10; page++) {
          const batch: Activity[] = await api<Activity[]>(
            `/activities?${query}&due_from=${from}&due_to=${to}&limit=${PAGE_SIZE}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
          );
          rows.push(...batch);
          if (batch.length < PAGE_SIZE) {
            if (!cancelled) setState({ key, rows, capped: false });
            return;
          }
          cursor = cursorFor(batch[batch.length - 1], false);
        }
        if (!cancelled) setState({ key, rows, capped: true });
      } catch (e) {
        if (!cancelled) setState({ key, rows, error: message(e), capped: false });
      }
    })();
    return () => { cancelled = true; };
  }, [key, query, from, to]);
  return state?.key === key ? state : null;
}

function CalendarView({
  query,
  refreshKey,
  onOpen,
  onMoved,
}: {
  query: string;
  refreshKey: number;
  onOpen: (a: Activity) => void;
  onMoved: () => void;
}) {
  const [mode, setMode] = useState<"month" | "week">("month");
  const [anchor, setAnchor] = useState(() => new Date());
  const days = useMemo(() => calendarDays(anchor, mode), [anchor, mode]);
  const from = ymd(days[0]);
  const to = ymd(days[days.length - 1]);
  const result = useRangeActivities(query, from, to, refreshKey);
  const todayKey = companyDay();

  const byDay = useMemo(() => {
    const map: Record<string, Activity[]> = {};
    for (const a of result?.rows ?? []) {
      if (!a.dueAt) continue;
      (map[istDay(a.dueAt)] ??= []).push(a);
    }
    for (const list of Object.values(map)) {
      list.sort((x, y) => Number(y.allDay) - Number(x.allDay) || (x.dueAt ?? "").localeCompare(y.dueAt ?? ""));
    }
    return map;
  }, [result]);

  async function drop(e: React.DragEvent, day: string, time?: string | null) {
    e.preventDefault();
    delete (e.currentTarget as HTMLElement).dataset.over;
    const moving = readDrag(e);
    if (!moving) return;
    try {
      await moveActivity(moving, day, time);
      toast.success("Moved");
      onMoved();
    } catch (err) {
      toast.error(message(err));
    }
  }
  const over = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes(DRAG_TYPE)) return;
    e.preventDefault();
    (e.currentTarget as HTMLElement).dataset.over = "1";
  };
  const leave = (e: React.DragEvent) => { delete (e.currentTarget as HTMLElement).dataset.over; };

  function shift(step: number) {
    setAnchor((d) => mode === "month" ? new Date(d.getFullYear(), d.getMonth() + step, 1) : new Date(d.getFullYear(), d.getMonth(), d.getDate() + step * 7));
  }

  const title = mode === "month"
    ? formatDate(ymd(anchor), { month: "long", year: "numeric" })
    : `${formatDate(ymd(days[0]), { day: "numeric", month: "short" })} – ${formatDate(ymd(days[6]), { day: "numeric", month: "short", year: "numeric" })}`;

  return (
    <div className="px-4 py-4 md:px-6">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="flex items-center">
          <Button size="sm" variant="outline" className="h-8 w-8 p-0" aria-label="Previous" onClick={() => shift(-1)}><ChevronLeft className="size-4" /></Button>
          <Button size="sm" variant="outline" className="h-8 border-l-0 px-3 text-xs" onClick={() => setAnchor(new Date())}>Today</Button>
          <Button size="sm" variant="outline" className="h-8 w-8 border-l-0 p-0" aria-label="Next" onClick={() => shift(1)}><ChevronRight className="size-4" /></Button>
        </div>
        <h3 className="text-sm font-semibold">{title}</h3>
        {!result && <span className="text-xs text-muted-foreground">Loading...</span>}
        <div className="ml-auto flex">
          {(["month", "week"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              className={cn("h-8 border border-border px-3 text-xs font-medium capitalize", m === "week" && "border-l-0", mode === m ? "bg-primary text-primary-foreground" : "bg-surface text-muted-foreground hover:bg-surface-2")}
            >
              {m}
            </button>
          ))}
        </div>
      </div>
      {result?.error && <p role="alert" className="mb-3 border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">{result.error}</p>}
      {result?.capped && <p className="mb-3 text-xs text-muted-foreground">Showing the first 1,000 activities in this range. Narrow the filters to see the rest.</p>}

      {/* Phones: an agenda list for the range. */}
      <div className="space-y-3 md:hidden">
        {days.filter((d) => (byDay[ymd(d)] ?? []).length > 0).map((d) => (
          <section key={ymd(d)}>
            <h4 className={cn("mb-1 text-xs font-semibold", ymd(d) === todayKey ? "text-accent" : "text-muted-foreground")}>
              {formatDate(ymd(d), { weekday: "short", day: "numeric", month: "short" })}
            </h4>
            <div className="space-y-1">
              {(byDay[ymd(d)] ?? []).map((a) => <CalendarItem key={a.id} activity={a} onOpen={onOpen} />)}
            </div>
          </section>
        ))}
        {result && !result.error && result.rows.filter((a) => a.dueAt).length === 0 && (
          <p className="py-8 text-center text-xs text-muted-foreground">Nothing scheduled in this {mode}.</p>
        )}
      </div>

      {/* Tablets and up, week: hours down the side, drop on a slot to set day and time. */}
      {mode === "week" && (
        <WeekGrid days={days} byDay={byDay} todayKey={todayKey} onOpen={onOpen} over={over} leave={leave} drop={drop} />
      )}

      {/* Tablets and up, month: the grid; drop on a day to move it there (same time). */}
      <div className={cn("hidden overflow-hidden border border-border", mode === "month" && "md:block")}>
        <div className="grid grid-cols-7 border-b border-border bg-surface-2">
          {WEEKDAYS.map((d) => (
            <div key={d} className="px-2 py-1.5 text-center text-[11px] font-semibold text-muted-foreground">{d}</div>
          ))}
        </div>
        <div className="grid grid-cols-7 gap-px bg-border">
          {days.map((d) => {
            const key = ymd(d);
            const items = byDay[key] ?? [];
            const inMonth = mode === "week" || d.getMonth() === anchor.getMonth();
            const limit = mode === "week" ? items.length : 3;
            return (
              <div
                key={key}
                onDragOver={over}
                onDragLeave={leave}
                onDrop={(e) => void drop(e, key)}
                className={cn(
                  "flex flex-col gap-1 bg-surface p-1.5 data-[over]:bg-accent/10",
                  mode === "week" ? "min-h-[22rem]" : "min-h-28",
                  !inMonth && "bg-surface-2/60",
                  key === todayKey && "ring-1 ring-inset ring-accent",
                )}
              >
                <span className={cn("text-[11px] tabular-nums", key === todayKey ? "font-bold text-accent" : inMonth ? "text-foreground/80" : "text-muted-foreground")}>
                  {d.getDate()}
                </span>
                {items.slice(0, limit).map((a) => <CalendarItem key={a.id} activity={a} onOpen={onOpen} compact={mode === "month"} />)}
                {items.length > limit && (
                  <Popover>
                    <PopoverTrigger asChild>
                      <button type="button" className="text-left text-[11px] font-medium text-accent hover:underline">+{items.length - limit} more</button>
                    </PopoverTrigger>
                    <PopoverContent className="w-72 p-2" align="start">
                      <p className="mb-1.5 text-xs font-semibold">{formatDate(ymd(d), { weekday: "long", day: "numeric", month: "long" })}</p>
                      <div className="max-h-72 space-y-1 overflow-y-auto">
                        {items.map((a) => <CalendarItem key={a.id} activity={a} onOpen={onOpen} />)}
                      </div>
                    </PopoverContent>
                  </Popover>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

const HOURS = Array.from({ length: 15 }, (_, i) => i + 7); // 7 AM to 9 PM

function hourOf(a: Activity): number {
  const h = companyClock(new Date(a.dueAt!)).hour;
  return Math.min(Math.max(h, HOURS[0]), HOURS[HOURS.length - 1]);
}

/** The week by hour: all-day items on top, timed items in their hour (earlier or later ones at the
 * first or last row), and every slot takes a dropped activity. */
function WeekGrid({
  days, byDay, todayKey, onOpen, over, leave, drop,
}: {
  days: Date[];
  byDay: Record<string, Activity[]>;
  todayKey: string;
  onOpen: (a: Activity) => void;
  over: (e: React.DragEvent) => void;
  leave: (e: React.DragEvent) => void;
  drop: (e: React.DragEvent, day: string, time?: string | null) => Promise<void>;
}) {
  return (
    <div className="hidden max-h-[calc(100dvh-18rem)] overflow-auto border border-border md:block">
      <div className="sticky top-0 z-10 grid grid-cols-[3.5rem_repeat(7,minmax(0,1fr))] border-b border-border bg-surface-2">
        <div />
        {days.map((d) => (
          <div key={ymd(d)} className={cn("px-2 py-1.5 text-center text-[11px] font-semibold", ymd(d) === todayKey ? "text-accent" : "text-muted-foreground")}>
            {formatDate(ymd(d), { weekday: "short", day: "numeric" })}
          </div>
        ))}
      </div>
      <div className="grid grid-cols-[3.5rem_repeat(7,minmax(0,1fr))] gap-px bg-border">
        <div className="bg-surface-2 px-1 py-1 text-right text-[10px] text-muted-foreground">All day</div>
        {days.map((d) => {
          const key = ymd(d);
          return (
            <div key={key} onDragOver={over} onDragLeave={leave} onDrop={(e) => void drop(e, key, null)} className="min-h-10 space-y-1 bg-surface p-1 data-[over]:bg-accent/10">
              {(byDay[key] ?? []).filter((a) => a.allDay).map((a) => <CalendarItem key={a.id} activity={a} onOpen={onOpen} compact />)}
            </div>
          );
        })}
        {HOURS.map((hour) => (
          <Fragment key={hour}>
            <div className="bg-surface-2 px-1 py-1 text-right text-[10px] tabular-nums text-muted-foreground">
              {((hour + 11) % 12) + 1} {hour < 12 ? "AM" : "PM"}
            </div>
            {days.map((d) => {
              const key = ymd(d);
              const time = `${String(hour).padStart(2, "0")}:00`;
              return (
                <div
                  key={key}
                  onDragOver={over}
                  onDragLeave={leave}
                  onDrop={(e) => void drop(e, key, time)}
                  className={cn("min-h-12 space-y-1 bg-surface p-1 data-[over]:bg-accent/10", key === todayKey && "bg-accent/[0.03]")}
                >
                  {(byDay[key] ?? []).filter((a) => !a.allDay && a.dueAt && hourOf(a) === hour).map((a) => (
                    <CalendarItem key={a.id} activity={a} onOpen={onOpen} compact />
                  ))}
                </div>
              );
            })}
          </Fragment>
        ))}
      </div>
    </div>
  );
}

function CalendarItem({ activity: a, onOpen, compact }: { activity: Activity; onOpen: (a: Activity) => void; compact?: boolean }) {
  const meta = KIND_META[a.kind];
  const Icon = meta.icon;
  const overdue = !a.completedAt && !!a.dueAt && new Date(a.dueAt) < new Date();
  const edge = a.completedAt ? "border-l-success text-muted-foreground" : overdue ? "border-l-danger" : "border-l-accent";
  const time = !a.allDay && a.dueAt ? istTime(a.dueAt) : "All day";
  const movable = useCanWrite() && !a.completedAt;
  if (compact) {
    // Month cells are narrow: one line, title first.
    return (
      <button
        type="button"
        draggable={movable}
        onDragStart={(e) => { e.dataTransfer.setData(DRAG_TYPE, dragData(a)); e.dataTransfer.effectAllowed = "move"; }}
        onClick={() => onOpen(a)}
        title={`${time} · ${meta.label}: ${a.subject}${a.contactName ? ` — ${a.contactName}` : ""}`}
        className={cn("flex w-full min-w-0 items-center gap-1.5 border-l-2 bg-surface-2/70 px-1.5 py-1 text-left text-[11px] hover:bg-surface-3", edge, a.completedAt && "line-through")}
      >
        <Icon className={cn("size-3 shrink-0", meta.color)} />
        <span className="truncate">{a.subject}</span>
      </button>
    );
  }
  return (
    <button
      type="button"
      draggable={movable}
      onDragStart={(e) => { e.dataTransfer.setData(DRAG_TYPE, dragData(a)); e.dataTransfer.effectAllowed = "move"; }}
      onClick={() => onOpen(a)}
      className={cn("flex w-full min-w-0 flex-col gap-0.5 border-l-2 bg-surface-2/70 px-2 py-1.5 text-left hover:bg-surface-3", edge)}
    >
      <span className="flex items-center gap-1 text-[10px] tabular-nums text-muted-foreground">
        <Icon className={cn("size-3 shrink-0", meta.color)} />
        {time}
      </span>
      <span className={cn("line-clamp-2 text-[12px] font-medium leading-snug", a.completedAt && "line-through")}>{a.subject}</span>
      {a.contactName && <span className="truncate text-[11px] text-muted-foreground">{a.contactName}</span>}
    </button>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Team View — per-rep stats table
   ═══════════════════════════════════════════════════════════════════════════ */

function TeamView({ data, loading }: { data: ActivityTeamMember[]; loading: boolean }) {
  if (loading) return <div className="p-6 text-sm text-muted-foreground">Loading team data...</div>;
  if (data.length === 0) return <EmptyState icon={Users} title="No team data" description="Your team shows here once they have activities or new leads to call" />;

  return (
    <div className="px-6 py-4">
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-border bg-surface-2">
              <th className="px-3 py-2 text-left font-semibold">Rep</th>
              <th className="px-3 py-2 text-right font-semibold">New Leads to Call</th>
              <th className="px-3 py-2 text-right font-semibold">Open</th>
              <th className="px-3 py-2 text-right font-semibold">Overdue</th>
              <th className="px-3 py-2 text-right font-semibold">Done Today</th>
              <th className="px-3 py-2 text-right font-semibold">Done This Week</th>
              <th className="px-3 py-2 text-right font-semibold">Completion</th>
              <th className="px-3 py-2 text-right font-semibold">Calls Connected</th>
            </tr>
          </thead>
          <tbody>
            {data.map((m) => (
              <tr key={m.userId} className="border-b border-border last:border-0 hover:bg-surface-2/50">
                <td className="px-3 py-2 font-medium">{m.userName}</td>
                <td className={cn("px-3 py-2 text-right", m.toContact > 0 && "font-medium text-warning")}>{m.toContact > 0 ? <Link href={`/leads?stage=new&notContacted=1&owner=${m.userId}&workspace=crm-sales`} className="hover:underline">{m.toContact}</Link> : 0}</td>
                <td className="px-3 py-2 text-right">{m.open}</td>
                <td className={cn("px-3 py-2 text-right", m.overdue > 0 && "text-danger font-medium")}>{m.overdue}</td>
                <td className="px-3 py-2 text-right">{m.doneToday}</td>
                <td className="px-3 py-2 text-right">{m.doneWeek}</td>
                <td className="px-3 py-2 text-right">
                  <Badge variant={m.completionPct >= 70 ? "success" : m.completionPct >= 40 ? "warning" : "neutral"} className="text-[9px]">
                    {m.completionPct}%
                  </Badge>
                </td>
                <td className="px-3 py-2 text-right">{m.callsConnected}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Analysis View — server-driven stats
   ═══════════════════════════════════════════════════════════════════════════ */

interface ActivityAnalysis {
  days: number;
  due: number;
  doneOnTime: number;
  doneLate: number;
  missed: number;
  onTimePct: number;
  completionPct: number;
  avgReschedules: number;
  callsLogged: number;
  callsConnected: number;
  connectPct: number;
  doneTotal: number;
  byKind: { kind: ActivityKind; due: number; done: number; logged: number }[];
  openByPriority: Record<"high" | "normal" | "low", number>;
}

/** Follow-through over a period, counted by the server over everything in view (not one page). */
function AnalysisView({
  params,
  counts,
  teamData,
}: {
  params: string;
  counts: ActivitySummary;
  teamData: ActivityTeamMember[] | undefined;
}) {
  const [days, setDays] = useState(30);
  const result = useApi<ActivityAnalysis>(`/activities/analysis?${params}&days=${days}`);
  const a = result.data;

  return (
    <div className="px-6 py-4 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          Work that was due in the last {days} days: done on time (by the end of its day), done late, or still open.
        </p>
        <div className="flex border border-border text-xs" role="radiogroup" aria-label="Period">
          {[7, 30, 90].map((d) => (
            <button
              key={d}
              type="button"
              role="radio"
              aria-checked={days === d}
              onClick={() => setDays(d)}
              className={cn("px-3 py-1", days === d ? "bg-surface-3 font-medium" : "text-muted-foreground hover:bg-surface-2")}
            >
              {d} days
            </button>
          ))}
        </div>
      </div>
      {result.error && <p role="alert" className="text-sm text-danger">{result.error}</p>}
      {!a && !result.error && <p className="text-sm text-muted-foreground">Loading…</p>}
      {a && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <MetricCard label="Done on time" value={`${a.onTimePct}%`} trend="flat" delta={`${a.doneOnTime} of ${a.due} due`} />
            <MetricCard label="Done at all" value={`${a.completionPct}%`} trend="flat" delta={`${a.doneLate} late`} />
            <MetricCard label="Missed (still open)" value={String(a.missed)} trend="flat" delta={`${counts.overdue} overdue now`} />
            <MetricCard label="Calls connected" value={`${a.connectPct}%`} trend="flat" delta={`${a.callsConnected} of ${a.callsLogged} calls`} />
          </div>

          <div className="grid gap-5 lg:grid-cols-2">
            <section className="border border-border bg-surface p-5">
              <div className="mb-4 flex items-center gap-2">
                <BarChart3 className="size-4 text-muted-foreground" />
                <h3 className="text-[13px] font-semibold">By type</h3>
              </div>
              <table className="w-full text-left text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="py-1 font-medium">Type</th>
                    <th className="py-1 text-right font-medium">Due</th>
                    <th className="py-1 text-right font-medium">Done</th>
                    <th className="py-1 text-right font-medium">Logged in period</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {(["call", "meeting", "email", "task", "note"] as ActivityKind[]).map((kind) => {
                    const row = a.byKind.find((k) => k.kind === kind) ?? { due: 0, done: 0, logged: 0 };
                    return (
                      <tr key={kind}>
                        <td className="py-1.5">{KIND_META[kind].label}</td>
                        <td className="py-1.5 text-right tabular-nums">{kind === "note" ? "—" : row.due}</td>
                        <td className="py-1.5 text-right tabular-nums">{kind === "note" ? "—" : row.done}</td>
                        <td className="py-1.5 text-right tabular-nums">{row.logged}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </section>

            <section className="border border-border bg-surface p-5">
              <div className="mb-4 flex items-center gap-2">
                <TrendingUp className="size-4 text-muted-foreground" />
                <h3 className="text-[13px] font-semibold">Open now</h3>
              </div>
              <dl className="grid grid-cols-[1fr_auto] gap-y-2 text-xs">
                <dt>High priority</dt><dd className="text-right font-semibold tabular-nums">{a.openByPriority.high}</dd>
                <dt>Normal</dt><dd className="text-right tabular-nums">{a.openByPriority.normal}</dd>
                <dt>Low</dt><dd className="text-right tabular-nums">{a.openByPriority.low}</dd>
                <dt>No date set</dt><dd className="text-right tabular-nums">{counts.noDate}</dd>
                <dt>Average times moved (due work)</dt><dd className="text-right tabular-nums">{a.avgReschedules}</dd>
                <dt>Everything done in period</dt><dd className="text-right tabular-nums">{a.doneTotal}</dd>
              </dl>
            </section>
          </div>
        </>
      )}

      {teamData && teamData.length > 0 && (
        <section className="border border-border bg-surface p-5">
          <div className="mb-4 flex items-center gap-2">
            <Users className="size-4 text-muted-foreground" />
            <h3 className="text-[13px] font-semibold">Team this week</h3>
          </div>
          <div className="space-y-2">
            {teamData.map((m) => (
              <div key={m.userId} className="flex items-center gap-3 bg-surface-2/50 p-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-xs font-medium">{m.userName}</p>
                  <p className="text-[10px] text-muted-foreground">{m.doneWeek} done this week · {m.overdue} overdue</p>
                </div>
                <span className="text-xs tabular-nums">{m.completionPct}%</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════════════════════
   Activity Drawer — detail, edit, reopen, delete
   ═══════════════════════════════════════════════════════════════════════════ */

function ActivityDrawer({
  activity,
  onClose,
  onChange,
  onEdit,
}: {
  activity: Activity | null;
  onClose: () => void;
  onChange: () => void;
  onEdit: (a: Activity) => void;
}) {
  const [busy, setBusy] = useState("");
  const history = useApi<{ id: string; text: string; userName: string | null; createdAt: string }[]>(
    activity ? `/activities/${activity.id}/history` : null,
  );
  const canWrite = useCanWrite();

  if (!activity) return null;
  const a = activity;
  const meta = KIND_META[a.kind];
  const Icon = meta.icon;

  async function reopen() {
    setBusy("reopen");
    try {
      await api(`/activities/${a.id}/reopen`, { method: "POST" });
      toast.success("Activity reopened");
      onChange();
      onClose();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy("");
    }
  }

  async function del() {
    if (!confirm("Delete this activity? This cannot be undone.")) return;
    setBusy("delete");
    try {
      await api(`/activities/${a.id}`, { method: "DELETE" });
      toast.success("Activity deleted");
      onChange();
      onClose();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <Sheet open={!!activity} onOpenChange={(v) => !v && onClose()}>
      <SheetContent className="w-full sm:max-w-lg overflow-auto">
        <SheetHeader>
          <SheetTitle className="flex items-center gap-2">
            <Icon className={cn("size-5", meta.color)} />
            {a.subject}
          </SheetTitle>
        </SheetHeader>
        <div className="mt-4 space-y-4 text-sm">
          <div className="grid grid-cols-2 gap-3">
            <Detail label="Type" value={meta.label} />
            <Detail label="Priority" value={a.priority} />
            <Detail label="Status" value={a.completedAt ? "Completed" : "Open"} />
            <Detail label="Due" value={formatDue(a.dueAt, a.allDay)} />
            {a.contactName && <Detail label="Customer" value={a.contactName} />}
            {a.contactPhone && <Detail label="Phone" value={a.contactPhone} />}
            {a.leadName && <Detail label="Lead" value={a.leadName} />}
            {a.dealName && <Detail label="Deal" value={a.dealName} />}
            {a.assigneeName && <Detail label="Assigned to" value={a.assigneeName} />}
            {a.ownerName && <Detail label="Owner" value={a.ownerName} />}
            {a.source !== "manual" && <Detail label="Source" value={a.source} />}
            {a.rescheduleCount > 0 && <Detail label="Rescheduled" value={`${a.rescheduleCount} times`} />}
            {a.location && <Detail label="Location" value={a.location} />}
            {a.remindAt && !a.completedAt && <Detail label="Reminder" value={formatDateTime(a.remindAt)} />}
          </div>
          {a.description && (
            <div>
              <p className="text-xs text-muted-foreground mb-1">Description</p>
              <p className="text-sm whitespace-pre-wrap">{a.description}</p>
            </div>
          )}
          {a.outcome && (
            <div>
              <p className="text-xs text-muted-foreground mb-1">Outcome</p>
              <Badge variant="neutral">{a.outcome.replace(/_/g, " ")}</Badge>
              {a.outcomeNote && <p className="mt-1 text-sm">{a.outcomeNote}</p>}
            </div>
          )}
          {a.durationSeconds && (
            <Detail label="Duration" value={`${Math.round(a.durationSeconds / 60)} min`} />
          )}
          {a.recording && (
            <section aria-label="Recorded call" className="border border-border">
              <div className="flex items-center justify-between gap-2 px-3 py-2">
                <h3 className="text-xs font-semibold">Recorded call</h3>
                <CallStatus call={a.recording} />
              </div>
              <CallView key={a.recording.id} id={a.recording.id} onChanged={onChange} />
            </section>
          )}
          <div className="text-xs text-muted-foreground">
            Created {formatDateTime(a.createdAt)}
            {a.completedAt && <> · Completed {formatDateTime(a.completedAt)}</>}
          </div>
          {(history.data?.length ?? 0) > 0 && (
            <section>
              <h3 className="mb-1.5 text-xs font-semibold">History</h3>
              <ol className="space-y-1.5 border-l border-border pl-3">
                {history.data!.map((h) => (
                  <li key={h.id} className="text-xs">
                    <span>{h.text}</span>
                    <span className="block text-[11px] text-muted-foreground">
                      {h.userName ? `${h.userName} · ` : ""}{formatDateTime(h.createdAt)}
                    </span>
                  </li>
                ))}
              </ol>
            </section>
          )}
          {canWrite && (
            <div className="flex items-center gap-2 border-t border-border pt-4">
              {a.completedAt && (
                <Button size="sm" variant="secondary" onClick={reopen} disabled={busy === "reopen"}>
                  <RefreshCw className="size-3.5 mr-1" /> Reopen
                </Button>
              )}
              <ContactActions activity={a} labelled />
              <Button size="sm" variant="secondary" onClick={() => onEdit(a)}>Edit</Button>
              <div className="flex-1" />
              <Button size="sm" variant="destructive" onClick={del} disabled={busy === "delete"}>
                Delete
              </Button>
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="text-sm font-medium capitalize">{value}</p>
    </div>
  );
}


/** Change many ticked activities at once: done, a new due date, or someone else to do them. */
function BulkBar({ ids, canAssign, onClear, onDone }: { ids: string[]; canAssign: boolean; onClear: () => void; onDone: () => void }) {
  const [mode, setMode] = useState<null | "reschedule" | "reassign">(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const people = useApi<{ user_id: string | number; name: string; status: string }[]>(mode === "reassign" ? "/crm/people" : null);
  async function send(action: "complete" | "reschedule" | "reassign") {
    setBusy(true);
    try {
      const body: Record<string, unknown> = { ids, action };
      if (action === "reschedule") { body.dueAt = istToIso(value, "10:00"); body.allDay = true; }
      if (action === "reassign") body.assigneeId = value;
      const done = await api<{ done?: number; affected?: number }>("/activities/bulk", { method: "POST", body: JSON.stringify(body) });
      const n = done.done ?? done.affected ?? ids.length;
      const skipped = ids.length - n;
      const verb = action === "complete" ? "marked done" : action === "reschedule" ? "moved" : "handed over";
      toast.success(`${n} activit${n === 1 ? "y" : "ies"} ${verb}`, { description: skipped > 0 ? `${skipped} left as they were: already done, or not yours to change.` : undefined });
      setMode(null);
      setValue("");
      onDone();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <div className="fixed inset-x-2 bottom-4 z-50 mx-auto flex w-fit max-w-[calc(100vw-1rem)] flex-wrap items-center gap-1 border border-border bg-surface px-3 py-1.5 shadow-xl">
        <span className="pr-2 text-xs"><span className="font-semibold text-accent">{ids.length}</span> selected</span>
        <button type="button" disabled={busy} onClick={() => void send("complete")} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><CheckCircle2 className="size-3" />Mark done</button>
        <button type="button" disabled={busy} onClick={() => { setMode("reschedule"); setValue(companyDay()); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><CalendarDays className="size-3" />Reschedule</button>
        {canAssign && <button type="button" disabled={busy} onClick={() => { setMode("reassign"); setValue(""); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><Users className="size-3" />Reassign</button>}
        <button type="button" aria-label="Clear selection" onClick={onClear} className="inline-flex size-6 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-foreground"><X className="size-3.5" /></button>
      </div>
      <Dialog open={mode !== null} onOpenChange={(o) => { if (!o) setMode(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{mode === "reschedule" ? `Move ${ids.length} activit${ids.length === 1 ? "y" : "ies"} to` : `Give ${ids.length} activit${ids.length === 1 ? "y" : "ies"} to`}</DialogTitle>
            <DialogDescription>{mode === "reschedule" ? "Done activities stay where they are." : "Only people in your team can be chosen; the server checks each one."}</DialogDescription>
          </DialogHeader>
          {mode === "reschedule" && <Input type="date" aria-label="New due date" value={value} onChange={(e) => setValue(e.target.value)} />}
          {mode === "reassign" && (
            <Select value={value} onValueChange={setValue}>
              <SelectTrigger aria-label="New assignee"><SelectValue placeholder="Choose a person" /></SelectTrigger>
              <SelectContent>{(people.data ?? []).filter((p) => p.status === "active").map((p) => <SelectItem key={p.user_id} value={String(p.user_id)}>{p.name}</SelectItem>)}</SelectContent>
            </Select>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setMode(null)}>Cancel</Button>
            <Button type="button" disabled={busy || !value} onClick={() => mode && void send(mode)}>{busy ? "Saving…" : "Apply"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
