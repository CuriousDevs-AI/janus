"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowLeft, CheckCircle2, CircleAlert, CloudOff, Loader2, MessageCircle, Phone, RefreshCw, Search, Wifi } from "lucide-react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { api, APIError } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";
import { cn } from "@/lib/utils";
import {
  changeProblems, keepsOfflineLists, pendingDone, scopeKey, telHref, updatedWords, whatsappHref,
  type CallOutcome, type NewLeadInput, type OfflineLead, type OfflineTask, type QueueItem,
} from "@/lib/offline/core";
import { endOffline, OFFLINE_CHANGED, queuedChanges, readPointer, readQueue, readRecord, readRecords, wipeOffline, writePointer, type ListsMeta } from "@/lib/offline/store";
import { discardChange, queueChange, refreshOfflineLists, resendAnyway, retryChange, setOfflineScope, syncChanges } from "@/lib/offline/sync";

type Tab = "today" | "leads" | "add" | "sync";

const OUTCOMES: Array<{ value: CallOutcome; label: string }> = [
  { value: "connected", label: "Spoke to them" },
  { value: "interested", label: "Interested" },
  { value: "call_back_later", label: "Call back later" },
  { value: "no_answer", label: "No answer" },
  { value: "busy", label: "Busy" },
  { value: "switched_off", label: "Switched off" },
];

const nativeField = "flex h-10 w-full rounded-md border border-input bg-surface-2 px-2.5 text-[14px] text-foreground outline-none focus-visible:border-accent-border focus-visible:ring-2 focus-visible:ring-ring";

function useOnline() {
  return React.useSyncExternalStore(
    (listener) => { window.addEventListener("online", listener); window.addEventListener("offline", listener); return () => { window.removeEventListener("online", listener); window.removeEventListener("offline", listener); }; },
    () => navigator.onLine,
    () => true,
  );
}

/**
 * One queued change per thing typed: its key is made once and renewed only after it is queued, and
 * Save is off meanwhile, so a double tap queues it once.
 */
function useQueueOnce() {
  const [key, setKey] = React.useState(() => crypto.randomUUID());
  const [busy, setBusy] = React.useState(false);
  const queueOnce = async (save: (key: string) => Promise<void>) => {
    setBusy(true);
    try {
      await save(key);
      setKey(crypto.randomUUID());
    } finally {
      setBusy(false);
    }
  };
  return { busy, queueOnce };
}

function words(slug: string) {
  return slug ? slug.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()) : "";
}

/**
 * The offline lists: this device's copy of today's tasks and recent leads for the person last
 * signed in here, with the changes they make queued until Janus can be reached.
 */
export function OfflineLists() {
  const online = useOnline();
  const [scope, setScope] = React.useState<string | null | undefined>(undefined);
  const [meta, setMeta] = React.useState<ListsMeta | null>(null);
  const [tasks, setTasks] = React.useState<OfflineTask[]>([]);
  const [leads, setLeads] = React.useState<OfflineLead[]>([]);
  const [queue, setQueue] = React.useState<QueueItem[]>([]);
  const [tab, setTab] = React.useState<Tab>("today");
  const [openLead, setOpenLead] = React.useState<string | null>(null);
  const [checking, setChecking] = React.useState(false);
  // What the last action said; a change just made (`key`) is then told by where it is in the queue.
  const [notice, setNotice] = React.useState<{ text: string; saved?: string; key?: string } | null>(null);
  // The clock the lists read ("overdue", "last updated 10:42"), moved on every minute and on changes.
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const load = React.useCallback(async (current: string | null) => {
    if (!current) { setMeta(null); setTasks([]); setLeads([]); setQueue([]); return; }
    try {
      const [m, t, l, q] = await Promise.all([
        readRecord<ListsMeta>(current, "meta", "lists"),
        readRecords<OfflineTask>(current, "task"),
        readRecords<OfflineLead>(current, "lead"),
        readQueue(current),
      ]);
      setMeta(m ?? null);
      setTasks(t.sort((a, b) => Date.parse(a.dueAt ?? "") - Date.parse(b.dueAt ?? "")));
      setLeads(l.sort((a, b) => (b.openedAt ?? 0) - (a.openedAt ?? 0) || Date.parse(b.lastActivityAt || "0") - Date.parse(a.lastActivityAt || "0")));
      setQueue(q.sort((a, b) => b.createdAt - a.createdAt));
      setNow(Date.now());
    } catch {
      setNotice({ text: "This browser cannot keep data offline (private browsing, or storage is switched off)." });
    }
  }, []);

  // Whose copy: the person last signed in on this device. Online, the server says who is signed in
  // now; anyone else's copy (or a copy after the session ended) is deleted.
  const check = React.useCallback(async (force: boolean) => {
    const pointer = readPointer();
    if (!navigator.onLine) {
      setOfflineScope(pointer);
      setScope(pointer);
      await load(pointer);
      return;
    }
    setChecking(true);
    try {
      const me = await api<Me>("/me");
      const now = scopeKey(me.tenant.id, me.user.id);
      if (pointer !== now) await wipeOffline();
      if (!now) return;
      writePointer(now);
      setOfflineScope(now);
      setScope(now);
      await load(now);
      await syncChanges(now, { now: true });
      if (keepsOfflineLists(me.permissions)) await refreshOfflineLists(now, { userName: me.user.name, companyName: me.tenant.name, timeZone: me.tenant.timezone || "Asia/Kolkata", canWrite: me.permissions.includes("leads:write") }, force);
      await load(now);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) {
        setOfflineScope(null);
        await endOffline();
        setScope(null);
        await load(null);
        const waiting = (await queuedChanges()).length > 0;
        setNotice({ text: waiting ? "You're signed out. Changes not sent yet are kept on this device: sign in with the same account to send them." : "You're signed out, so nothing is kept on this device. Sign in to use Janus." });
      } else {
        // Janus could not be reached: show what is on the device.
        setOfflineScope(pointer);
        setScope(pointer);
        await load(pointer);
      }
    } finally {
      setChecking(false);
    }
  }, [load]);

  React.useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reads the device copy once on open
    void check(false);
  }, [check]);

  React.useEffect(() => {
    const reread = () => { void load(scope ?? null); };
    const back = () => { void check(false); };
    window.addEventListener(OFFLINE_CHANGED, reread);
    window.addEventListener("online", back);
    const onMessage = (event: MessageEvent) => { if (event.data?.type === "janus-sync" && scope) void syncChanges(scope, { now: true }); };
    navigator.serviceWorker?.addEventListener("message", onMessage);
    return () => {
      window.removeEventListener(OFFLINE_CHANGED, reread);
      window.removeEventListener("online", back);
      navigator.serviceWorker?.removeEventListener("message", onMessage);
    };
  }, [scope, load, check]);

  const done = pendingDone(queue, scope ?? "");
  const waiting = queue.filter((item) => item.status !== "synced");
  const needsYou = queue.filter((item) => item.status === "needs-you").length;
  const timeZone = meta?.timeZone || "Asia/Kolkata";
  const lead = openLead ? leads.find((item) => item.id === openLead) ?? null : null;

  const queueAndTell = async (change: Parameters<typeof queueChange>[1], saved: string, key?: string) => {
    if (!scope) return;
    const queued = await queueChange(scope, change, key);
    setNotice({ text: navigator.onLine ? `${saved} Sending to Janus…` : `${saved} It will be sent to Janus when you're back online.`, saved, key: queued });
  };
  const told = notice?.key ? queue.find((item) => item.key === notice.key) : undefined;
  const noticeWords = told?.status === "synced" ? `${notice?.saved} Sent to Janus.` : told?.status === "needs-you" ? `${notice?.saved} Not sent: see To sync.` : notice?.text;

  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-[720px] flex-col bg-background" style={{ paddingTop: "env(safe-area-inset-top)" }}>
      <header className="flex items-center gap-3 border-b border-border px-4 py-3">
        <CuriousdevsLogo className="size-7 text-accent" />
        <div className="min-w-0 flex-1">
          <h1 className="text-[15px] font-semibold leading-tight">Offline lists</h1>
          {meta && <p className="truncate text-xs text-muted-foreground">{meta.userName} · {meta.companyName}</p>}
        </div>
        {online && <Button asChild size="sm" variant="outline"><Link href="/launch">Open Janus</Link></Button>}
      </header>

      <div role="status" className={cn("flex items-center gap-2 border-b px-4 py-2 text-[13px]", online ? "border-border bg-surface-2" : "border-warning/30 bg-warning-muted")}>
        {online ? <Wifi className="size-4 shrink-0 text-success" aria-hidden /> : <CloudOff className="size-4 shrink-0 text-warning" aria-hidden />}
        <span className="min-w-0 flex-1">
          <strong className="font-medium">{online ? "Online" : "Offline"}</strong>
          {meta ? ` · last updated ${updatedWords(meta.updatedAt, now, timeZone)}` : " · nothing kept yet"}
          {waiting.length > 0 && ` · ${waiting.length} change${waiting.length === 1 ? "" : "s"} not sent yet`}
        </span>
        {online && scope && <Button size="sm" variant="ghost" disabled={checking} onClick={() => void check(true)}>{checking ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}Update now</Button>}
      </div>

      {noticeWords && <p className="border-b border-border px-4 py-2 text-[13px]" role="status">{noticeWords} <button className="text-accent underline-offset-4 hover:underline" onClick={() => setNotice(null)}>OK</button></p>}

      {scope === undefined ? (
        <p className="p-6 text-sm text-muted-foreground" role="status">Reading this device…</p>
      ) : !scope ? (
        <div className="flex flex-col gap-3 p-6 text-sm">
          <p className="font-medium">Nothing is kept on this device.</p>
          <p className="text-muted-foreground">Sign in to Janus while online. Today&apos;s tasks and your recent leads are then kept here, for the person signed in only, and deleted when you sign out.</p>
          {online && <Button asChild className="self-start"><Link href="/login">Sign in</Link></Button>}
        </div>
      ) : lead ? (
        <LeadView lead={lead} queue={queue} timeZone={timeZone} canWrite={meta?.canWrite !== false} onBack={() => setOpenLead(null)} onQueue={queueAndTell} />
      ) : (
        <>
          <nav aria-label="Offline lists" className="flex gap-1 overflow-x-auto border-b border-border px-2 py-2">
            {([
              ["today", `Today (${tasks.filter((task) => !done.has(task.id)).length})`],
              ["leads", `Leads (${leads.length})`],
              ...(meta?.canWrite !== false ? [["add", "Add lead"]] : []),
              ["sync", needsYou ? `To sync (${waiting.length}) · ${needsYou} need you` : `To sync (${waiting.length})`],
            ] as Array<[Tab, string]>).map(([value, label]) => (
              <button key={value} onClick={() => setTab(value)} aria-current={tab === value ? "page" : undefined}
                className={cn("shrink-0 rounded-sm px-3 py-2 text-[13px]", tab === value ? "bg-surface-3 font-medium text-foreground" : "text-muted-foreground hover:bg-surface-2", value === "sync" && needsYou > 0 && "text-danger")}>{label}</button>
            ))}
          </nav>
          {tab === "today" && <TodayList now={now} tasks={tasks} done={done} timeZone={timeZone} canWrite={meta?.canWrite !== false} onDone={(task) => void queueAndTell({ kind: "complete-task", task }, `Marked done.`)} onOpenLead={(id) => setOpenLead(id)} leadIds={new Set(leads.map((item) => item.id))} />}
          {tab === "leads" && <LeadList leads={leads} onOpen={setOpenLead} />}
          {tab === "add" && <AddLead onQueue={async (input, key) => { await queueAndTell({ kind: "create-lead", lead: input }, `Lead saved on this device.`, key); setTab("sync"); }} />}
          {tab === "sync" && <SyncList now={now} items={queue} scope={scope} online={online} timeZone={timeZone} />}
        </>
      )}
      <p className="mt-auto px-4 py-4 text-xs text-muted-foreground">Kept on this device for {meta?.userName ?? "the person signed in"} only, from what Janus showed them. Signing out deletes it.</p>
    </div>
  );
}

function ContactButtons({ phone, blocked }: { phone: string | null; blocked?: boolean }) {
  if (blocked) return <span className="text-xs text-danger">Do not contact</span>;
  const tel = telHref(phone);
  const wa = whatsappHref(phone);
  if (!tel && !wa) return null;
  return (
    <div className="flex gap-2">
      {tel && <Button asChild size="sm" variant="outline"><a href={tel}><Phone aria-hidden />Call</a></Button>}
      {wa && <Button asChild size="sm" variant="outline"><a href={wa} target="_blank" rel="noopener noreferrer"><MessageCircle aria-hidden />WhatsApp</a></Button>}
    </div>
  );
}

function dueWords(task: OfflineTask, timeZone: string, now: number) {
  if (!task.dueAt) return "No time set";
  const at = Date.parse(task.dueAt);
  const day = (ms: number) => new Intl.DateTimeFormat("en-CA", { timeZone }).format(ms);
  const time = new Intl.DateTimeFormat("en-IN", { timeZone, hour: "2-digit", minute: "2-digit", hour12: true }).format(at);
  if (day(at) === day(now)) return task.allDay ? "Today" : `Today ${time}`;
  const date = new Intl.DateTimeFormat("en-IN", { timeZone, day: "numeric", month: "short" }).format(at);
  return at < now ? `Overdue · ${date}` : `${date} ${task.allDay ? "" : time}`.trim();
}

function TodayList({ now, tasks, done, timeZone, canWrite, onDone, onOpenLead, leadIds }: { now: number; tasks: OfflineTask[]; done: Set<string>; timeZone: string; canWrite: boolean; onDone: (task: OfflineTask) => void; onOpenLead: (id: string) => void; leadIds: Set<string> }) {
  if (!tasks.length) return <p className="p-6 text-sm text-muted-foreground">No tasks due today or overdue, as of the last update.</p>;
  return (
    <ul className="divide-y divide-border">
      {tasks.map((task) => {
        const finished = done.has(task.id);
        const overdue = task.dueAt && Date.parse(task.dueAt) < now && !finished;
        return (
          <li key={task.id} className={cn("flex flex-col gap-2 px-4 py-3", finished && "opacity-60")}>
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <p className={cn("text-[14px] font-medium", finished && "line-through")}>{task.subject || words(task.kind)}</p>
                <p className="text-xs text-muted-foreground">
                  <span className={cn(overdue && "text-danger")}>{dueWords(task, timeZone, now)}</span>
                  {" · "}{words(task.kind)}
                  {(task.leadName || task.contactName) && <> · {task.leadId && leadIds.has(task.leadId) ? <button className="text-accent hover:underline" onClick={() => onOpenLead(task.leadId as string)}>{task.leadName || task.contactName}</button> : task.leadName || task.contactName}</>}
                </p>
              </div>
              {finished
                ? <span className="flex items-center gap-1 text-xs text-success"><CheckCircle2 className="size-3.5" aria-hidden />Done · waiting to sync</span>
                : canWrite && <Button size="sm" onClick={() => onDone(task)}>Mark done</Button>}
            </div>
            {!finished && <ContactButtons phone={task.contactPhone} />}
          </li>
        );
      })}
    </ul>
  );
}

function LeadList({ leads, onOpen }: { leads: OfflineLead[]; onOpen: (id: string) => void }) {
  const [q, setQ] = React.useState("");
  const term = q.trim().toLowerCase();
  const shown = term ? leads.filter((lead) => [lead.contactName, lead.company, lead.phone ?? "", lead.requirement].some((value) => value.toLowerCase().includes(term))) : leads;
  if (!leads.length) return <p className="p-6 text-sm text-muted-foreground">No leads kept yet. Leads assigned to you and leads you open in Janus are kept here, up to 100.</p>;
  return (
    <div className="flex flex-col">
      <div className="relative px-4 py-2">
        <Search className="pointer-events-none absolute left-6.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input value={q} onChange={(event) => setQ(event.target.value)} placeholder="Search name, company, phone" aria-label="Search leads" className="h-10 pl-8 text-[14px]" />
      </div>
      <ul className="divide-y divide-border border-t border-border">
        {shown.map((lead) => (
          <li key={lead.id}>
            <button onClick={() => onOpen(lead.id)} className="flex w-full flex-col items-start gap-0.5 px-4 py-3 text-left hover:bg-surface-2">
              <span className="text-[14px] font-medium">{lead.contactName || lead.phone || "Lead"}</span>
              <span className="text-xs text-muted-foreground">{[words(lead.stage), lead.company, lead.phone].filter(Boolean).join(" · ")}</span>
            </button>
          </li>
        ))}
        {!shown.length && <li className="px-4 py-3 text-sm text-muted-foreground">No kept lead matches “{q}”.</li>}
      </ul>
    </div>
  );
}

function LeadView({ lead, queue, timeZone, canWrite, onBack, onQueue }: { lead: OfflineLead; queue: QueueItem[]; timeZone: string; canWrite: boolean; onBack: () => void; onQueue: (change: Parameters<typeof queueChange>[1], saved: string, key: string) => Promise<void> }) {
  const [note, setNote] = React.useState("");
  const noteSave = useQueueOnce();
  const callSave = useQueueOnce();
  const [outcome, setOutcome] = React.useState<CallOutcome>("connected");
  const [callNote, setCallNote] = React.useState("");
  const [error, setError] = React.useState("");
  const pending = queue.filter((item) => item.leadId === lead.id && item.status !== "synced");
  const when = (iso: string) => (iso ? new Intl.DateTimeFormat("en-IN", { timeZone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: true }).format(Date.parse(iso)) : "");
  return (
    <div className="flex flex-col gap-4 px-4 py-3">
      <button onClick={onBack} className="flex items-center gap-1 self-start text-[13px] text-accent"><ArrowLeft className="size-3.5" aria-hidden />All leads</button>
      <div className="flex flex-col gap-1">
        <h2 className="text-lg font-semibold">{lead.contactName || lead.phone || "Lead"}</h2>
        <p className="text-[13px] text-muted-foreground">{[words(lead.stage), lead.company, lead.ownerName && `Owner ${lead.ownerName}`].filter(Boolean).join(" · ")}</p>
      </div>
      <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[13px]">
        <dt className="text-muted-foreground">Phone</dt><dd>{lead.phone || "—"}</dd>
        <dt className="text-muted-foreground">Email</dt><dd className="break-all">{lead.email || "—"}</dd>
        <dt className="text-muted-foreground">Next follow-up</dt><dd>{lead.nextFollowUpOn || "None set"}</dd>
      </dl>
      <ContactButtons phone={lead.phone} blocked={lead.doNotContact} />
      <section className="flex flex-col gap-1">
        <h3 className="text-[13px] font-semibold">Requirement</h3>
        <p className="whitespace-pre-wrap text-[13px]">{lead.requirement || "Not written down yet."}</p>
      </section>
      <section className="flex flex-col gap-2">
        <h3 className="text-[13px] font-semibold">Latest notes</h3>
        {pending.map((item) => (
          <div key={item.key} className="border border-dashed border-border p-2 text-[13px]">
            <p className="whitespace-pre-wrap">{String(item.request.body.body ?? item.request.body.description ?? "") || item.label}</p>
            <p className="text-xs text-warning">{item.kind === "log-call" ? `Call · ${words(String(item.request.body.outcome ?? ""))} · ` : ""}{item.status === "needs-you" ? "Not sent: see To sync" : "Waiting to sync"}</p>
          </div>
        ))}
        {(lead.notes ?? []).map((item) => (
          <div key={item.id} className="border border-border p-2 text-[13px]">
            <p className="whitespace-pre-wrap">{item.body}</p>
            <p className="text-xs text-muted-foreground">{[item.author, when(item.createdAt)].filter(Boolean).join(" · ")}</p>
          </div>
        ))}
        {!pending.length && !(lead.notes ?? []).length && <p className="text-[13px] text-muted-foreground">{lead.notesAt ? "No notes yet." : "Notes were not kept for this lead. Open it in Janus while online to keep them."}</p>}
      </section>
      {canWrite && (
        <>
          <form className="flex flex-col gap-2" onSubmit={async (event) => {
            event.preventDefault();
            const problems = changeProblems({ kind: "add-note", body: note });
            if (problems.length) { setError(problems[0]); return; }
            setError("");
            await noteSave.queueOnce((key) => onQueue({ kind: "add-note", lead, body: note }, "Note saved on this device.", key));
            setNote("");
          }}>
            <label htmlFor="offline-note" className="text-[13px] font-semibold">Add a note</label>
            <Textarea id="offline-note" value={note} onChange={(event) => setNote(event.target.value)} rows={3} maxLength={2000} placeholder="What happened, what they want next" className="text-[14px]" />
            <Button type="submit" size="sm" className="self-start" disabled={noteSave.busy}>Save note</Button>
          </form>
          <form className="flex flex-col gap-2" onSubmit={async (event) => {
            event.preventDefault();
            setError("");
            await callSave.queueOnce((key) => onQueue({ kind: "log-call", lead, outcome, note: callNote }, "Call logged on this device.", key));
            setCallNote("");
          }}>
            <label htmlFor="offline-outcome" className="text-[13px] font-semibold">Log a call</label>
            <select id="offline-outcome" value={outcome} onChange={(event) => setOutcome(event.target.value as CallOutcome)} className={nativeField}>
              {OUTCOMES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
            </select>
            <Textarea value={callNote} onChange={(event) => setCallNote(event.target.value)} rows={2} maxLength={5000} placeholder="Notes from the call (optional)" aria-label="Call notes" className="text-[14px]" />
            <Button type="submit" size="sm" variant="secondary" className="self-start" disabled={callSave.busy}>Log call</Button>
          </form>
          {error && <p className="text-[13px] text-danger" role="alert">{error}</p>}
        </>
      )}
    </div>
  );
}

function AddLead({ onQueue }: { onQueue: (input: NewLeadInput, key: string) => Promise<void> }) {
  const empty: NewLeadInput = { name: "", phone: "", email: "", company: "", requirement: "" };
  const [form, setForm] = React.useState<NewLeadInput>(empty);
  const save = useQueueOnce();
  const [error, setError] = React.useState("");
  const field = (key: keyof NewLeadInput) => ({ value: form[key], onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setForm({ ...form, [key]: event.target.value }) });
  return (
    <form className="flex flex-col gap-3 px-4 py-4" onSubmit={async (event) => {
      event.preventDefault();
      const problems = changeProblems({ kind: "create-lead", lead: form });
      if (problems.length) { setError(problems[0]); return; }
      setError("");
      await save.queueOnce((key) => onQueue(form, key));
      setForm(empty);
    }}>
      <p className="text-[13px] text-muted-foreground">Saved on this device and added to Janus when you&apos;re online. If this person already has an open lead, Janus asks you before adding a second.</p>
      <label className="flex flex-col gap-1 text-[13px]">Name<Input {...field("name")} maxLength={160} autoComplete="off" className="h-10 text-[14px]" /></label>
      <label className="flex flex-col gap-1 text-[13px]">Mobile number<Input {...field("phone")} maxLength={64} inputMode="tel" placeholder="98111 22334" autoComplete="off" className="h-10 text-[14px]" /></label>
      <label className="flex flex-col gap-1 text-[13px]">Email<Input {...field("email")} maxLength={320} type="email" autoComplete="off" className="h-10 text-[14px]" /></label>
      <label className="flex flex-col gap-1 text-[13px]">Company<Input {...field("company")} maxLength={200} autoComplete="off" className="h-10 text-[14px]" /></label>
      <label className="flex flex-col gap-1 text-[13px]">Requirement<Textarea {...field("requirement")} maxLength={4000} rows={3} className="text-[14px]" /></label>
      {error && <p className="text-[13px] text-danger" role="alert">{error}</p>}
      <Button type="submit" className="self-start" disabled={save.busy}>Save lead</Button>
    </form>
  );
}

const STATUS_WORDS: Record<QueueItem["status"], string> = {
  waiting: "Waiting to send",
  sending: "Sending…",
  unsure: "Checking whether it reached Janus",
  "needs-you": "Not sent",
  synced: "Synced",
};

function SyncList({ now, items, scope, online, timeZone }: { now: number; items: QueueItem[]; scope: string; online: boolean; timeZone: string }) {
  const [busy, setBusy] = React.useState(false);
  if (!items.length) return <p className="p-6 text-sm text-muted-foreground">Nothing waiting. Changes you make here are listed until Janus has them.</p>;
  const at = (ms: number) => updatedWords(ms, now, timeZone);
  return (
    <div className="flex flex-col">
      {online && items.some((item) => item.status === "waiting" || item.status === "unsure") && (
        <div className="px-4 py-2"><Button size="sm" variant="outline" disabled={busy} onClick={async () => { setBusy(true); await syncChanges(scope, { now: true }).finally(() => setBusy(false)); }}>{busy ? <Loader2 className="animate-spin" aria-hidden /> : <RefreshCw aria-hidden />}Send now</Button></div>
      )}
      <ul className="divide-y divide-border border-t border-border">
        {items.map((item) => (
          <li key={item.key} className="flex flex-col gap-1.5 px-4 py-3 text-[13px]">
            <div className="flex items-start gap-2">
              {item.status === "needs-you" ? <CircleAlert className="mt-0.5 size-4 shrink-0 text-danger" aria-hidden /> : item.status === "synced" ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden /> : <CloudOff className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />}
              <div className="min-w-0 flex-1">
                <p className="font-medium">{item.label}</p>
                <p className="text-xs text-muted-foreground">{STATUS_WORDS[item.status]}{item.status === "synced" && item.syncedAt ? ` ${at(item.syncedAt)}` : ` · made ${at(item.createdAt)}`}{item.attempts > 1 && item.status !== "synced" ? ` · tried ${item.attempts} times` : ""}</p>
              </div>
            </div>
            {item.status === "needs-you" && (
              <div className="flex flex-col gap-2 border border-danger/30 bg-danger-muted p-2">
                <p>{item.problem?.message}</p>
                <div className="flex flex-wrap gap-2">
                  {item.kind === "create-lead" && item.problem?.code === "duplicate_contact_leads" && <Button size="sm" onClick={() => void resendAnyway(scope, item)}>Add anyway</Button>}
                  <Button size="sm" variant="outline" onClick={() => void retryChange(scope, item)}>Try again</Button>
                  <Button size="sm" variant="ghost" onClick={() => { if (window.confirm("Discard this change? It has not reached Janus and cannot be recovered.")) void discardChange(item.key); }}>Discard</Button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
