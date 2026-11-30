"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { CalendarClock, Copy, ExternalLink, Lock, MessageCircle, Pencil, Plus, Trash2, Users } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { formatDate, formatTime } from "@/lib/format";
import type { BookingOptions, BookingPage, BookingRow, LocationKind, QuestionMode, WorkingHours } from "@/lib/api/booking-types";
import { DAYS, LOCATION_LABELS, zoneLabel } from "@/lib/api/booking-types";
import { PageHeader } from "@/components/shared/page-header";
import { EmptyState } from "@/components/shared/empty-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";

const LENGTHS = [15, 30, 45, 60, 90];
const BUFFERS = [0, 5, 10, 15, 30];
const NOTICE: { value: number; label: string }[] = [
  { value: 0, label: "No notice" },
  { value: 60, label: "1 hour" },
  { value: 120, label: "2 hours" },
  { value: 240, label: "4 hours" },
  { value: 1440, label: "1 day" },
  { value: 2880, label: "2 days" },
];
const ZONES = ["Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York", "Australia/Sydney"];
const QUESTION_LABELS: Record<QuestionMode, string> = { required: "Must answer", optional: "May answer", off: "Do not ask" };

interface Draft {
  title: string;
  slug: string;
  description: string;
  durations: number[];
  timezone: string;
  workingHours: WorkingHours;
  bufferBefore: number;
  bufferAfter: number;
  minNoticeMinutes: number;
  maxDaysAhead: number;
  email: QuestionMode;
  requirement: QuestionMode;
  locationKind: LocationKind;
  locationDetail: string;
  ownerId: string;
  teamMemberIds: string[];
  whatsappTemplateId: string;
  active: boolean;
}

const DEFAULT_HOURS: WorkingHours = {
  mon: [["10:00", "18:00"]], tue: [["10:00", "18:00"]], wed: [["10:00", "18:00"]], thu: [["10:00", "18:00"]],
  fri: [["10:00", "18:00"]], sat: [["10:00", "14:00"]], sun: [],
};

function fromPage(page: BookingPage | null, me: string, zone: string): Draft {
  return {
    title: page?.title ?? "",
    slug: page?.slug ?? "",
    description: page?.description ?? "",
    durations: page?.durations ?? [30],
    timezone: page?.timezone ?? zone,
    workingHours: page?.workingHours ?? DEFAULT_HOURS,
    bufferBefore: page?.bufferBefore ?? 0,
    bufferAfter: page?.bufferAfter ?? 10,
    minNoticeMinutes: page?.minNoticeMinutes ?? 120,
    maxDaysAhead: page?.maxDaysAhead ?? 30,
    email: page?.questions.email ?? "optional",
    requirement: page?.questions.requirement ?? "optional",
    locationKind: page?.locationKind ?? "phone",
    locationDetail: page?.locationDetail ?? "",
    ownerId: page?.owner.id ?? me,
    teamMemberIds: page?.teamMembers.map((p) => p.id) ?? [],
    whatsappTemplateId: page?.whatsappTemplateId ?? "",
    active: page?.active ?? true,
  };
}

function shareText(page: BookingPage) {
  return `Book a time with us for "${page.title}": ${page.url}`;
}

export default function BookingLinksPage() {
  const session = useSession();
  const writes = can(session, "leads:write");
  const manages = can(session, "leads:assign");
  const pages = useApi<BookingPage[]>("/booking-pages");
  const options = useApi<BookingOptions>(writes ? "/booking-pages/options" : null);
  const [editing, setEditing] = useState<BookingPage | "new" | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Link copied");
    } catch {
      toast.error("Copy did not work. Select the link and copy it.");
    }
  };

  async function archive(page: BookingPage) {
    if (!window.confirm(`Delete "${page.title}"? Its link stops working at once. Bookings already made stay in Activities.`)) return;
    try {
      await api(`/booking-pages/${page.id}`, { method: "DELETE" });
      toast.success("Booking link deleted");
      pages.reload();
    } catch (err) {
      toast.error(message(err));
    }
  }

  const zone = options.data?.companyTimezone[0]?.id ?? "Asia/Kolkata";
  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        title="Booking links"
        description="A page where customers pick a free time with you, or with the next free person on your team. Each booking adds the lead, puts the meeting on your to-dos (and your calendar) and confirms to the customer."
        actions={writes ? <Button onClick={() => setEditing("new")}><Plus className="size-4" />New booking link</Button> : null}
      />
      <div className="flex flex-col gap-3 px-4 pb-10 sm:px-6">
        <p className="text-[12px] text-muted-foreground">
          Open times leave out your Janus meetings, calls and to-dos with a time. <Link href="/account?tab=calendar" className="text-accent hover:underline">Connect your calendar</Link> so they also leave out what is in Google Calendar or Outlook.
        </p>
        {pages.error && <p role="alert" className="text-sm text-danger">{message(pages.error)}</p>}
        {pages.loading && !pages.data && <p role="status" className="text-sm text-muted-foreground">Loading booking links…</p>}
        {pages.data && pages.data.length === 0 && (
          <EmptyState icon={CalendarClock} title="No booking links yet" description={writes ? "Make one, then share it on WhatsApp, in your email signature or on your website." : "Your role cannot make booking links. Ask a manager."} action={writes ? <Button onClick={() => setEditing("new")}><Plus className="size-4" />New booking link</Button> : undefined} />
        )}
        {pages.data?.map((page) => {
          const mine = page.owner.id === session.user.id;
          const editable = writes && (mine || manages);
          return (
            <article key={page.id} className="flex flex-col gap-3 border border-border bg-surface p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="flex min-w-0 flex-col gap-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-semibold">{page.title}</h2>
                    {page.active ? <Badge variant="success">On</Badge> : <Badge>Off</Badge>}
                    {page.teamMembers.length > 0 && <Badge variant="info"><Users className="size-3" />Team, in turns</Badge>}
                  </div>
                  <a href={page.url} target="_blank" rel="noreferrer" className="flex items-center gap-1 truncate text-[12px] text-accent hover:underline">{page.url}<ExternalLink className="size-3 shrink-0" /></a>
                  <p className="text-[12px] text-muted-foreground">
                    {page.durations.join(", ")} minutes · {LOCATION_LABELS[page.locationKind]} · {page.teamMembers.length ? page.teamMembers.map((p) => p.name).join(", ") : page.owner.name} · times in {zoneLabel(page.timezone)}
                  </p>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Button size="sm" variant="outline" onClick={() => copy(page.url)}><Copy className="size-3.5" />Copy link</Button>
                  <Button size="sm" variant="outline" asChild><a href={`https://wa.me/?text=${encodeURIComponent(shareText(page))}`} target="_blank" rel="noreferrer"><MessageCircle className="size-3.5" />Share on WhatsApp</a></Button>
                  {editable && <Button size="sm" variant="outline" onClick={() => setEditing(page)}><Pencil className="size-3.5" />Edit</Button>}
                  {editable && <Button size="sm" variant="ghost" aria-label={`Delete ${page.title}`} onClick={() => archive(page)}><Trash2 className="size-3.5" /></Button>}
                </div>
              </div>
              <button type="button" className="self-start text-[12px] font-medium text-accent hover:underline" onClick={() => setOpen(open === page.id ? null : page.id)} aria-expanded={open === page.id}>
                {page.upcoming === 1 ? "1 booking coming up" : `${page.upcoming} bookings coming up`} · {open === page.id ? "Hide" : "Show bookings"}
              </button>
              {open === page.id && <Bookings pageId={page.id} />}
            </article>
          );
        })}
        {!writes && pages.data && pages.data.length > 0 && <p className="flex items-center gap-1 text-[12px] text-muted-foreground"><Lock className="size-3" />Your role can share links but not change them.</p>}
      </div>
      {editing && (
        <Editor
          page={editing === "new" ? null : editing}
          me={session.user.id}
          zone={zone}
          manages={manages}
          options={options.data}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); pages.reload(); }}
        />
      )}
    </div>
  );
}

function Bookings({ pageId }: { pageId: string }) {
  const rows = useApi<BookingRow[]>(`/booking-pages/${pageId}/bookings`);
  if (rows.loading && !rows.data) return <p role="status" className="text-[12px] text-muted-foreground">Loading bookings…</p>;
  if (rows.error) return <p role="alert" className="text-[12px] text-danger">{message(rows.error)}</p>;
  if (!rows.data?.length) return <p className="text-[12px] text-muted-foreground">No bookings in the last 30 days or coming up.</p>;
  return (
    <ul className="flex flex-col divide-y divide-border border border-border">
      {rows.data.map((b) => (
        <li key={b.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[12px]">
          <div className="flex min-w-0 flex-col">
            <span className={`font-medium ${b.status === "cancelled" ? "line-through text-muted-foreground" : ""}`}>{b.name}{b.phone ? ` · ${b.phone}` : ""}</span>
            <span className="text-muted-foreground">{formatDate(b.startsAt, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}, {formatTime(b.startsAt)} · with {b.assignedTo.name}{b.requirement ? ` · ${b.requirement.slice(0, 80)}` : ""}</span>
          </div>
          <div className="flex items-center gap-2">
            {b.status === "cancelled" ? <Badge variant="danger">Cancelled</Badge> : <Badge variant="success">Booked</Badge>}
            {b.activityId && b.status === "confirmed" && <Link href={`/activities?open=${b.activityId}`} className="text-accent hover:underline">Open meeting</Link>}
            {b.leadId && <Link href={`/leads/${b.leadId}`} className="text-accent hover:underline">Lead</Link>}
          </div>
        </li>
      ))}
    </ul>
  );
}

function Editor({ page, me, zone, manages, options, onClose, onSaved }: {
  page: BookingPage | null;
  me: string;
  zone: string;
  manages: boolean;
  options: BookingOptions | null | undefined;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => fromPage(page, me, zone));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const zones = useMemo(() => Array.from(new Set([draft.timezone, zone, ...ZONES])), [draft.timezone, zone]);

  function setDay(day: string, on: boolean) {
    set("workingHours", { ...draft.workingHours, [day]: on ? [["10:00", "18:00"]] : [] });
  }
  function setRange(day: string, index: 0 | 1, value: string) {
    const current = draft.workingHours[day]?.[0] ?? ["10:00", "18:00"];
    const next = [...current];
    next[index] = value;
    set("workingHours", { ...draft.workingHours, [day]: [next, ...(draft.workingHours[day]?.slice(1) ?? [])] });
  }
  function toggleLength(length: number) {
    const has = draft.durations.includes(length);
    const next = has ? draft.durations.filter((d) => d !== length) : [...draft.durations, length].sort((a, b) => a - b);
    if (next.length && next.length <= 4) set("durations", next);
  }
  function toggleMember(id: string) {
    set("teamMemberIds", draft.teamMemberIds.includes(id) ? draft.teamMemberIds.filter((m) => m !== id) : [...draft.teamMemberIds, id]);
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    const body = {
      title: draft.title.trim(),
      slug: draft.slug.trim() || undefined,
      description: draft.description,
      durations: draft.durations,
      timezone: draft.timezone,
      workingHours: draft.workingHours,
      bufferBefore: draft.bufferBefore,
      bufferAfter: draft.bufferAfter,
      minNoticeMinutes: draft.minNoticeMinutes,
      maxDaysAhead: draft.maxDaysAhead,
      questions: { email: draft.email, requirement: draft.requirement },
      locationKind: draft.locationKind,
      locationDetail: draft.locationDetail,
      ownerId: draft.ownerId,
      teamMemberIds: draft.teamMemberIds,
      whatsappTemplateId: draft.whatsappTemplateId || null,
      active: draft.active,
    };
    try {
      await api(page ? `/booking-pages/${page.id}` : "/booking-pages", { method: page ? "PATCH" : "POST", body: JSON.stringify(body) });
      toast.success(page ? "Booking link saved" : "Booking link made");
      onSaved();
    } catch (err) {
      setError(message(err));
    } finally {
      setSaving(false);
    }
  }

  const people = options?.people ?? [];
  return (
    <Dialog open onOpenChange={(value) => !value && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{page ? "Edit booking link" : "New booking link"}</DialogTitle>
          <DialogDescription>Customers see the title, the lengths, where you meet and the open times. Nothing else about your day is shown.</DialogDescription>
        </DialogHeader>
        <form id="booking-editor" onSubmit={save} className="flex flex-col gap-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="bl-title">Title</Label>
              <Input id="bl-title" required minLength={2} maxLength={120} placeholder="Product demo" value={draft.title} onChange={(e) => set("title", e.target.value)} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="bl-slug">Short link</Label>
              <div className="flex">
                <span className="flex items-center border border-r-0 border-border bg-surface-2 px-2 text-[12px] text-muted-foreground">/b/</span>
                <Input id="bl-slug" placeholder="made from the title" pattern="[a-z0-9][a-z0-9\-]{3,39}" maxLength={40} value={draft.slug} onChange={(e) => set("slug", e.target.value.toLowerCase())} />
              </div>
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bl-desc">What the meeting is for (optional)</Label>
            <Textarea id="bl-desc" rows={2} maxLength={1000} value={draft.description} onChange={(e) => set("description", e.target.value)} />
          </div>
          <fieldset className="flex flex-col gap-1.5">
            <legend className="text-sm font-medium">Lengths customers can pick</legend>
            <div className="flex flex-wrap gap-2">
              {LENGTHS.map((length) => (
                <Button key={length} type="button" size="sm" variant={draft.durations.includes(length) ? "default" : "outline"} aria-pressed={draft.durations.includes(length)} onClick={() => toggleLength(length)}>{length} min</Button>
              ))}
            </div>
          </fieldset>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium">Working hours</legend>
            <div className="flex items-center gap-2">
              <Label htmlFor="bl-zone" className="text-[12px] text-muted-foreground">Timezone</Label>
              <Select value={draft.timezone} onValueChange={(v) => set("timezone", v)}>
                <SelectTrigger id="bl-zone" className="h-8 w-56"><SelectValue /></SelectTrigger>
                <SelectContent>{zones.map((z) => <SelectItem key={z} value={z}>{z === zone ? `${zoneLabel(z)} (company)` : zoneLabel(z)}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="flex flex-col divide-y divide-border border border-border">
              {DAYS.map(({ key, label }) => {
                const ranges = draft.workingHours[key] ?? [];
                const on = ranges.length > 0;
                return (
                  <div key={key} className="flex flex-wrap items-center gap-2 px-3 py-2">
                    <Switch checked={on} onCheckedChange={(v) => setDay(key, v)} aria-label={`Open on ${label}`} />
                    <span className="w-24 text-sm">{label}</span>
                    {on ? (
                      <>
                        <Input type="time" step={900} className="h-8 w-28" aria-label={`${label} from`} value={ranges[0][0]} onChange={(e) => setRange(key, 0, e.target.value)} />
                        <span className="text-[12px] text-muted-foreground">to</span>
                        <Input type="time" step={900} className="h-8 w-28" aria-label={`${label} until`} value={ranges[0][1]} onChange={(e) => setRange(key, 1, e.target.value)} />
                        {ranges.length > 1 && <span className="text-[11px] text-muted-foreground">+{ranges.length - 1} more</span>}
                      </>
                    ) : <span className="text-[12px] text-muted-foreground">Closed</span>}
                  </div>
                );
              })}
            </div>
          </fieldset>
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberSelect id="bl-before" label="Gap before each meeting" value={draft.bufferBefore} options={BUFFERS.map((b) => ({ value: b, label: b ? `${b} minutes` : "None" }))} onChange={(v) => set("bufferBefore", v)} />
            <NumberSelect id="bl-after" label="Gap after each meeting" value={draft.bufferAfter} options={BUFFERS.map((b) => ({ value: b, label: b ? `${b} minutes` : "None" }))} onChange={(v) => set("bufferAfter", v)} />
            <NumberSelect id="bl-notice" label="Least notice" value={draft.minNoticeMinutes} options={NOTICE} onChange={(v) => set("minNoticeMinutes", v)} />
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="bl-ahead">How many days ahead</Label>
              <Input id="bl-ahead" type="number" min={1} max={90} value={draft.maxDaysAhead} onChange={(e) => set("maxDaysAhead", Math.max(1, Math.min(90, Number(e.target.value) || 1)))} />
            </div>
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium">What customers are asked</legend>
            <p className="text-[12px] text-muted-foreground">Name and mobile number (+91) are always asked: they find or add the customer and lead.</p>
            <div className="grid gap-3 sm:grid-cols-2">
              <QuestionSelect id="bl-q-email" label="Email" value={draft.email} onChange={(v) => set("email", v)} />
              <QuestionSelect id="bl-q-need" label="What they need" value={draft.requirement} onChange={(v) => set("requirement", v)} />
            </div>
          </fieldset>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="bl-where">Where you meet</Label>
              <Select value={draft.locationKind} onValueChange={(v) => set("locationKind", v as LocationKind)}>
                <SelectTrigger id="bl-where"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="phone">Phone call (you call them)</SelectItem>
                  <SelectItem value="meet">Google Meet</SelectItem>
                  <SelectItem value="office">At the office</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {draft.locationKind !== "phone" && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="bl-where-detail">{draft.locationKind === "meet" ? "Google Meet link (optional)" : "Office address"}</Label>
                <Input id="bl-where-detail" maxLength={500} required={draft.locationKind === "office"} placeholder={draft.locationKind === "meet" ? "https://meet.google.com/abc-defg-hij" : "2nd floor, MG Road, Pune"} value={draft.locationDetail} onChange={(e) => set("locationDetail", e.target.value)} />
                {draft.locationKind === "meet" && <p className="text-[11px] text-muted-foreground">Sent only in the confirmation. Leave it empty to share a link yourself.</p>}
              </div>
            )}
          </div>
          {manages && people.length > 0 && (
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Who takes the bookings</legend>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="bl-owner" className="text-[12px] text-muted-foreground">Owner of this link</Label>
                <Select value={draft.ownerId} onValueChange={(v) => set("ownerId", v)}>
                  <SelectTrigger id="bl-owner" className="sm:w-64"><SelectValue /></SelectTrigger>
                  <SelectContent>{people.map((p) => <SelectItem key={p.id} value={p.id}>{p.name}</SelectItem>)}</SelectContent>
                </Select>
              </div>
              <p className="text-[12px] text-muted-foreground">Pick two or more people to share the link: each booking goes to the next person in turn who is free at that time. Leave empty for the owner alone.</p>
              <div className="grid gap-1.5 sm:grid-cols-2">
                {people.map((p) => (
                  <label key={p.id} className="flex items-center gap-2 text-sm">
                    <Checkbox checked={draft.teamMemberIds.includes(p.id)} onCheckedChange={() => toggleMember(p.id)} />{p.name}
                  </label>
                ))}
              </div>
            </fieldset>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bl-wa">WhatsApp confirmation</Label>
            {options?.whatsappTemplates.length ? (
              <Select value={draft.whatsappTemplateId || "none"} onValueChange={(v) => set("whatsappTemplateId", v === "none" ? "" : v)}>
                <SelectTrigger id="bl-wa" className="sm:w-80"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Email only</SelectItem>
                  {options.whatsappTemplates.map((t) => <SelectItem key={t.id} value={t.id}>{t.name}</SelectItem>)}
                </SelectContent>
              </Select>
            ) : null}
            <p className="text-[12px] text-muted-foreground">
              {options?.whatsappTemplates.length
                ? "Sent through an approved WhatsApp template only to customers who tick the box on the form, from your company's connected number."
                : "Needs a WhatsApp number connected in Plugins and a template approved by Meta. Until then, confirmations go by email."}
            </p>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Switch checked={draft.active} onCheckedChange={(v) => set("active", v)} />Link is on (customers can book)
          </label>
          {error && <p role="alert" className="border border-danger/40 p-2 text-sm text-danger">{error}</p>}
        </form>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="booking-editor" disabled={saving}>{saving ? "Saving…" : page ? "Save" : "Make link"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function NumberSelect({ id, label, value, options, onChange }: { id: string; label: string; value: number; options: { value: number; label: string }[]; onChange: (value: number) => void }) {
  const list = options.some((o) => o.value === value) ? options : [...options, { value, label: `${value} minutes` }];
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={String(value)} onValueChange={(v) => onChange(Number(v))}>
        <SelectTrigger id={id}><SelectValue /></SelectTrigger>
        <SelectContent>{list.map((o) => <SelectItem key={o.value} value={String(o.value)}>{o.label}</SelectItem>)}</SelectContent>
      </Select>
    </div>
  );
}

function QuestionSelect({ id, label, value, onChange }: { id: string; label: string; value: QuestionMode; onChange: (value: QuestionMode) => void }) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value} onValueChange={(v) => onChange(v as QuestionMode)}>
        <SelectTrigger id={id}><SelectValue /></SelectTrigger>
        <SelectContent>{(Object.keys(QUESTION_LABELS) as QuestionMode[]).map((q) => <SelectItem key={q} value={q}>{QUESTION_LABELS[q]}</SelectItem>)}</SelectContent>
      </Select>
    </div>
  );
}
