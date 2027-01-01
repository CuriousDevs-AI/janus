"use client";

import { useMemo, useState } from "react";
import {
  Phone, Video, Mail, ClipboardList, StickyNote, Search,
  Clock, CalendarClock, MessageCircle, CheckCircle2,
} from "lucide-react";
import { toast } from "sonner";
import { istToIso } from "@/lib/today";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { Activity, ActivityKind } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { companyDay, companyTimeValue, plural } from "@/lib/format";
import { formatPhone } from "@/lib/phone";

interface KindConfig {
  key: ActivityKind;
  label: string;
  icon: typeof Phone;
  color: string;
  activeBg: string;
  activeBorder: string;
  placeholder: string;
  descPlaceholder: string;
  hasOutcome: boolean;
  hasDuration: boolean;
  hasDueDate: boolean;
  outcomes?: { value: string; label: string; icon: typeof Phone }[];
}

const KINDS: KindConfig[] = [
  {
    key: "call",
    label: "Call",
    icon: Phone,
    color: "text-emerald-600 dark:text-emerald-400",
    activeBg: "bg-emerald-50 dark:bg-emerald-950",
    activeBorder: "border-emerald-300 dark:border-emerald-700",
    placeholder: "Call with…",
    descPlaceholder: "What was discussed…",
    hasOutcome: true,
    hasDuration: true,
    hasDueDate: false,
    outcomes: [
      { value: "connected", label: "Connected", icon: CheckCircle2 },
      { value: "no_answer", label: "No Answer", icon: Phone },
      { value: "left_voicemail", label: "Voicemail", icon: MessageCircle },
      { value: "interested", label: "Interested", icon: CheckCircle2 },
      { value: "not_interested", label: "Not Interested", icon: Phone },
      { value: "follow_up", label: "Follow-up", icon: CalendarClock },
    ],
  },
  {
    key: "meeting",
    label: "Meeting",
    icon: Video,
    color: "text-blue-600 dark:text-blue-400",
    activeBg: "bg-blue-50 dark:bg-blue-950",
    activeBorder: "border-blue-300 dark:border-blue-700",
    placeholder: "Meeting about…",
    descPlaceholder: "Agenda / notes from the meeting…",
    hasOutcome: true,
    hasDuration: true,
    hasDueDate: false,
    outcomes: [
      { value: "connected", label: "Completed", icon: CheckCircle2 },
      { value: "interested", label: "Interested", icon: CheckCircle2 },
      { value: "not_interested", label: "Not Interested", icon: Phone },
      { value: "follow_up", label: "Follow-up Needed", icon: CalendarClock },
    ],
  },
  {
    key: "email",
    label: "Email",
    icon: Mail,
    color: "text-amber-600 dark:text-amber-400",
    activeBg: "bg-amber-50 dark:bg-amber-950",
    activeBorder: "border-amber-300 dark:border-amber-700",
    placeholder: "Email subject…",
    descPlaceholder: "Key points from the email…",
    hasOutcome: false,
    hasDuration: false,
    hasDueDate: false,
  },
  {
    key: "task",
    label: "Task",
    icon: ClipboardList,
    color: "text-rose-600 dark:text-rose-400",
    activeBg: "bg-rose-50 dark:bg-rose-950",
    activeBorder: "border-rose-300 dark:border-rose-700",
    placeholder: "What needs to be done…",
    descPlaceholder: "Details or steps…",
    hasOutcome: false,
    hasDuration: false,
    hasDueDate: true,
  },
  {
    key: "note",
    label: "Note",
    icon: StickyNote,
    color: "text-purple-600 dark:text-purple-400",
    activeBg: "bg-purple-50 dark:bg-purple-950",
    activeBorder: "border-purple-300 dark:border-purple-700",
    placeholder: "Quick note title…",
    descPlaceholder: "Write your note…",
    hasOutcome: false,
    hasDuration: false,
    hasDueDate: false,
  },
];

interface ContactOption {
  contactId: string;
  name: string;
  phone: string | null;
  email: string | null;
}

const DURATION_PRESETS = [5, 10, 15, 30, 45, 60, 90];

/** Reminder choices, in minutes before it is due. */
const REMINDERS: { value: string; label: string }[] = [
  { value: "", label: "No reminder" },
  { value: "0", label: "At the time" },
  { value: "15", label: "15 min before" },
  { value: "60", label: "1 hour before" },
  { value: "1440", label: "1 day before" },
];

/** The company's date and time ("2026-12-01", "16:30") of an instant: the values the inputs hold. */
function istParts(iso: string): [string, string] {
  const d = new Date(iso);
  return [companyDay(d), companyTimeValue(d)];
}

/** Minutes before it is due, as stored; a time the list doesn't offer (a sequence's 4 hours) too. */
function reminderChoice(dueAt: string | null, remindAt: string | null): string {
  if (!dueAt || !remindAt) return "";
  return String(Math.round((new Date(dueAt).getTime() - new Date(remindAt).getTime()) / 60000));
}

/** The reminder list, with a stored time it doesn't offer shown as it is, so it can stay. */
function reminderOptions(stored: string): { value: string; label: string }[] {
  if (REMINDERS.some((r) => r.value === stored)) return REMINDERS;
  const minutes = Number(stored);
  const label =
    minutes % 1440 === 0 ? plural(minutes / 1440, "day") : minutes % 60 === 0 ? plural(minutes / 60, "hour") : `${minutes} min`;
  return [...REMINDERS, { value: stored, label: `Custom: ${label} before` }];
}

/** What the inputs hold for a stored activity (empty for a new one). */
function inputsOf(activity: Activity | null | undefined) {
  const [date, time] = activity?.dueAt ? istParts(activity.dueAt) : ["", ""];
  return {
    subject: activity?.subject ?? "",
    description: activity?.description ?? "",
    outcome: activity?.outcome ?? "",
    duration: activity?.durationSeconds ? String(Math.round(activity.durationSeconds / 60)) : "",
    dueDate: date,
    dueTime: activity?.allDay ? "" : time,
    allDay: activity?.allDay ?? false,
    priority: (activity?.priority as "low" | "normal" | "high") ?? "normal",
    remind: reminderChoice(activity?.dueAt ?? null, activity?.remindAt ?? null),
    location: activity?.location ?? "",
    assignee: activity?.assignedTo ?? "",
  };
}

type Inputs = ReturnType<typeof inputsOf>;

/**
 * The inputs each field of an edit is made from. An edit sends a field only when one of them
 * changed: the inputs hold less than is stored (minutes, not seconds), so sending an untouched
 * field back would change it.
 */
const EDITED_BY: Record<string, (keyof Inputs)[]> = {
  subject: ["subject"],
  description: ["description"],
  outcome: ["outcome"],
  durationSeconds: ["duration"],
  dueAt: ["dueDate", "dueTime", "allDay"],
  allDay: ["allDay"],
  priority: ["priority"],
  location: ["location"],
  remindAt: ["remind"],
  assignedTo: ["assignee"],
};

/**
 * Log something that happened (a call made, a meeting held, a note) or plan something to do, with
 * a reminder and, for managers, someone to do it. Given `activity`, it edits that one instead.
 */
export function ActivityForm({
  open,
  onOpenChange,
  leadId,
  dealId,
  contactId: fixedContactId,
  onSaved,
  activity,
  startLogged = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  leadId?: string | null;
  dealId?: string | null;
  contactId: string;
  onSaved?: () => void;
  activity?: Activity | null;
  /** Opens on writing down a call that happened, not planning one. */
  startLogged?: boolean;
}) {
  const editing = !!activity;
  const needsContactPicker = !fixedContactId && !editing;
  const session = useSession();
  const canGive = can(session, "leads:read_team") || can(session, "leads:read_all");
  const [start] = useState(() => inputsOf(activity));
  const startKind: ActivityKind = activity?.kind ?? "call";
  const startMode: "log" | "plan" = activity?.completedAt || startLogged ? "log" : "plan";

  const [kind, setKind] = useState<ActivityKind>(startKind);
  const [mode, setMode] = useState<"log" | "plan">(startMode);
  const [subject, setSubject] = useState(start.subject);
  const [description, setDescription] = useState(start.description);
  const [outcome, setOutcome] = useState(start.outcome);
  const [duration, setDuration] = useState(start.duration);
  const [dueDate, setDueDate] = useState(start.dueDate);
  const [dueTime, setDueTime] = useState(start.dueTime);
  const [allDay, setAllDay] = useState(start.allDay);
  const [priority, setPriority] = useState(start.priority);
  const [remind, setRemind] = useState(start.remind);
  const [location, setLocation] = useState(start.location);
  const [assignee, setAssignee] = useState(start.assignee);
  const [busy, setBusy] = useState(false);
  const people = useApi<{ user_id: string; name: string }[]>(open && canGive && mode === "plan" ? "/crm/people" : null);
  const logging = kind === "note" || mode === "log";
  const [contactSearch, setContactSearch] = useState("");
  const [pickedContactId, setPickedContactId] = useState("");

  const contacts = useApi<ContactOption[]>(
    needsContactPicker && open ? `/customers?limit=20${contactSearch ? `&q=${encodeURIComponent(contactSearch)}` : ""}` : null,
  );
  const contactOptions = useMemo(() => contacts.data ?? [], [contacts.data]);

  const resolvedContactId = fixedContactId || pickedContactId;

  const cfg = KINDS.find((k) => k.key === kind)!;
  const verb = editing ? "Save" : logging ? "Log" : "Plan";

  function switchKind(k: ActivityKind) {
    setKind(k);
    setOutcome("");
    setDuration("");
  }

  async function save() {
    if (!subject.trim() && kind !== "note") {
      toast.error("Enter a subject");
      return;
    }
    if (kind === "note" && !description.trim() && !subject.trim()) {
      toast.error("Write something");
      return;
    }
    if (!resolvedContactId && kind !== "task") {
      toast.error("Select a customer");
      return;
    }
    if (!logging && remind && !dueDate) {
      toast.error("Pick when it is due to set a reminder");
      return;
    }
    setBusy(true);
    try {
      const inputs: Inputs = { subject, description, outcome, duration, dueDate, dueTime, allDay, priority, remind, location, assignee };
      const touched = (field: string) => EDITED_BY[field].some((key) => inputs[key] !== start[key]);
      // An untouched due time stays as stored (to the second), and a reminder set now counts from it.
      let dueAtISO: string | null = editing && !touched("dueAt") ? (activity?.dueAt ?? null) : null;
      if (dueDate && !dueAtISO) {
        // The picked date and time are India time; all-day items sit at 10 AM India time.
        dueAtISO = istToIso(dueDate, allDay || !dueTime ? "10:00" : dueTime);
      }
      const remindAtISO =
        !logging && dueAtISO && remind ? new Date(new Date(dueAtISO).getTime() - Number(remind) * 60000).toISOString() : null;
      const fields = {
        subject: subject.trim() || (kind === "note" ? "Note" : ""),
        description: description.trim(),
        outcome: (logging && cfg.hasOutcome && outcome) ? outcome : null,
        durationSeconds: (logging && cfg.hasDuration && duration) ? parseInt(duration, 10) * 60 : null,
        dueAt: dueAtISO,
        allDay,
        priority,
        location: location.trim(),
        ...(logging ? {} : { remindAt: remindAtISO }),
        ...(!logging && canGive && assignee ? { assignedTo: assignee } : {}),
      };
      if (editing && activity) {
        const changes = Object.fromEntries(Object.entries(fields).filter(([field]) => touched(field)));
        if (Object.keys(changes).length === 0) {
          toast("No changes to save");
          onOpenChange(false);
          return;
        }
        await api<Activity>(`/activities/${activity.id}`, { method: "PATCH", body: JSON.stringify(changes) });
      } else {
        await api<Activity>("/activities", {
          method: "POST",
          body: JSON.stringify({
            ...fields,
            kind,
            leadId: leadId || null,
            dealId: dealId || null,
            contactId: resolvedContactId || null,
            done: logging,
          }),
        });
      }
      toast.success(editing ? "Saved" : logging ? `${cfg.label} logged` : `${cfg.label} planned`);
      setKind(startKind);
      setMode(startMode);
      setSubject("");
      setDescription("");
      setOutcome("");
      setDuration("");
      setDueDate("");
      setDueTime("");
      setAllDay(false);
      setPriority("normal");
      setPickedContactId("");
      setContactSearch("");
      setRemind("");
      setLocation("");
      setAssignee("");
      onOpenChange(false);
      onSaved?.();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <cfg.icon className={cn("size-5", cfg.color)} />
            {editing ? `Edit ${cfg.label.toLowerCase()}` : `${verb} ${cfg.label.toLowerCase()}`}
          </DialogTitle>
        </DialogHeader>
        <div className="space-y-4">
          {/* Did it happen, or is it to do? Notes are always a record. */}
          {!editing && kind !== "note" && (
            <div role="radiogroup" aria-label="Done or to do" className="grid grid-cols-2 border border-border text-xs font-medium">
              {([["plan", "To do"], ["log", "Done already"]] as const).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={mode === value}
                  onClick={() => setMode(value)}
                  className={cn("px-3 py-1.5", mode === value ? "bg-surface-3 text-foreground" : "text-muted-foreground hover:bg-surface-2")}
                >
                  {label}
                </button>
              ))}
            </div>
          )}

          {/* Kind selector — colored pills */}
          {!editing && (
          <div className="flex flex-wrap gap-1.5">
            {KINDS.map((k) => (
              <button
                key={k.key}
                onClick={() => switchKind(k.key)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition-all",
                  kind === k.key
                    ? cn(k.activeBg, k.activeBorder, k.color, "shadow-sm")
                    : "border-border bg-surface text-muted-foreground hover:bg-surface-2",
                )}
              >
                <k.icon className="size-3" />
                {k.label}
              </button>
            ))}
          </div>
          )}

          {/* Customer picker */}
          {needsContactPicker && (
            <div>
              <Label className="text-xs">Customer</Label>
              {pickedContactId ? (
                <div className="flex items-center gap-2 rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm">
                  <span className="flex-1">
                    {contactOptions.find((c) => c.contactId === pickedContactId)?.name || `Customer #${pickedContactId}`}
                  </span>
                  <button
                    type="button"
                    onClick={() => setPickedContactId("")}
                    className="text-xs text-muted-foreground hover:text-foreground"
                  >
                    Change
                  </button>
                </div>
              ) : (
                <div className="space-y-1">
                  <div className="relative">
                    <Search className="absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                    <Input
                      aria-label="Search customers"
                      value={contactSearch}
                      onChange={(e) => setContactSearch(e.target.value)}
                      placeholder="Search customers…"
                      className="pl-8"
                    />
                  </div>
                  {contactOptions.length > 0 && (
                    <div className="max-h-36 overflow-auto rounded-lg border border-border bg-surface">
                      {contactOptions.map((c) => (
                        <button
                          key={c.contactId}
                          type="button"
                          onClick={() => setPickedContactId(c.contactId)}
                          className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs hover:bg-surface-2"
                        >
                          <span className="font-medium">{c.name || c.phone || c.email || `#${c.contactId}`}</span>
                          {c.phone && <span className="text-muted-foreground">{formatPhone(c.phone)}</span>}
                        </button>
                      ))}
                    </div>
                  )}
                  {contacts.loading && (
                    <p className="px-1 text-xs text-muted-foreground">Loading…</p>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Subject — optional label for notes */}
          <div>
            <Label htmlFor="activity-subject" className="text-xs">
              {kind === "note" ? "Title (optional)" : "Subject"}
            </Label>
            <Input
              id="activity-subject"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              placeholder={cfg.placeholder}
            />
          </div>

          {/* Description */}
          <div>
            <Label htmlFor="activity-description" className="text-xs">
              {kind === "note" ? "Note" : "Description"}
            </Label>
            <Textarea
              id="activity-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={kind === "note" ? 4 : 2}
              placeholder={logging || kind === "task" ? cfg.descPlaceholder : "What to cover…"}
            />
          </div>

          {/* Outcome — only for call & meeting — tap to select chips */}
          {logging && cfg.hasOutcome && cfg.outcomes && (
            <div>
              <Label className="text-xs">Outcome</Label>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {cfg.outcomes.map((o) => (
                  <button
                    key={o.value}
                    type="button"
                    onClick={() => setOutcome(outcome === o.value ? "" : o.value)}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium transition-all",
                      outcome === o.value
                        ? cn(cfg.activeBg, cfg.activeBorder, cfg.color)
                        : "border-border bg-surface text-muted-foreground hover:bg-surface-2",
                    )}
                  >
                    {o.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Duration — only for call & meeting — quick-pick pills */}
          {logging && cfg.hasDuration && (
            <div>
              <Label className="text-xs inline-flex items-center gap-1">
                <Clock className="size-3" /> Duration (min)
              </Label>
              <div className="mt-1 flex flex-wrap items-center gap-1.5">
                {DURATION_PRESETS.map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setDuration(duration === String(m) ? "" : String(m))}
                    className={cn(
                      "rounded-full border px-2.5 py-1 text-xs font-medium transition-all",
                      duration === String(m)
                        ? cn(cfg.activeBg, cfg.activeBorder, cfg.color)
                        : "border-border bg-surface text-muted-foreground hover:bg-surface-2",
                    )}
                  >
                    {m}m
                  </button>
                ))}
                <Input
                  type="number"
                  aria-label="Custom duration (min)"
                  value={DURATION_PRESETS.includes(Number(duration)) ? "" : duration}
                  onChange={(e) => setDuration(e.target.value)}
                  placeholder="Custom"
                  className="h-7 w-20 text-xs"
                />
              </div>
            </div>
          )}

          {/* Due date & time — all types */}
          <div>
            <Label htmlFor="activity-due-date" className="text-xs inline-flex items-center gap-1">
              <CalendarClock className="size-3" /> {logging ? "When it happened (optional)" : "Due"}
            </Label>
            <div className="mt-1 flex items-center gap-2">
              <Input id="activity-due-date" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} className="flex-1" />
              {!allDay && (
                <Input type="time" aria-label={logging ? "Time it happened" : "Due time"} value={dueTime} onChange={(e) => setDueTime(e.target.value)} className="w-28" />
              )}
              <label className="flex items-center gap-1.5 text-xs text-muted-foreground whitespace-nowrap cursor-pointer">
                <input type="checkbox" checked={allDay} onChange={(e) => setAllDay(e.target.checked)} className="rounded" />
                All day
              </label>
            </div>
          </div>

          {kind === "meeting" && (
            <div>
              <Label htmlFor="activity-location" className="text-xs">Location</Label>
              <Input id="activity-location" value={location} maxLength={500} onChange={(e) => setLocation(e.target.value)} placeholder="Office, site address or meeting link" />
            </div>
          )}

          {!logging && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="activity-remind" className="text-xs">Reminder</Label>
                <select
                  id="activity-remind"
                  value={remind}
                  onChange={(e) => setRemind(e.target.value)}
                  className="mt-1 h-8 w-full border border-input bg-surface-2 px-2 text-sm"
                >
                  {reminderOptions(start.remind).map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
                {remind && !dueDate && <p className="mt-1 text-[11px] text-warning">Pick when it is due.</p>}
              </div>
              {canGive && (
                <div>
                  <Label htmlFor="activity-assignee" className="text-xs">For</Label>
                  <select
                    id="activity-assignee"
                    value={assignee}
                    onChange={(e) => setAssignee(e.target.value)}
                    className="mt-1 h-8 w-full border border-input bg-surface-2 px-2 text-sm"
                  >
                    <option value="">Me</option>
                    {(people.data ?? []).map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}
                  </select>
                </div>
              )}
            </div>
          )}

          {/* Priority */}
          {!logging && (
          <div>
            <Label className="text-xs">Priority</Label>
            <div className="mt-1 flex gap-1.5">
              {(["low", "normal", "high"] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => setPriority(p)}
                  className={cn(
                    "rounded-md border px-3 py-1 text-xs font-medium capitalize transition-all",
                    priority === p
                      ? p === "high" ? "border-danger bg-danger/10 text-danger"
                        : p === "low" ? "border-border bg-surface-2 text-muted-foreground"
                        : "border-primary bg-primary/10 text-primary"
                      : "border-border bg-surface text-muted-foreground hover:bg-surface-2",
                  )}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>
          )}
        </div>

        <DialogFooter className="gap-2 sm:gap-0">
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button onClick={save} disabled={busy} className="gap-1.5">
            <cfg.icon className="size-3.5" />
            {busy ? "Saving…" : `${verb} ${cfg.label.toLowerCase()}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
