"use client";

import * as React from "react";
import Link from "next/link";
import {
  CalendarPlus, ChevronDown, ChevronRight, Copy, Loader2, MessageCircle, Pause, Play, RotateCw,
  Search, Send, Sparkles, TriangleAlert,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { ActionOut } from "@/lib/ai/action-state";
import { companyDay, companyTimeToIso, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import { ActionCard } from "@/components/ai/action-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

/**
 * Recorded calls on a lead, deal or customer (backend/janus_api/callintel): each call's status
 * while Janus fetches and transcribes it, then the player (a link that works for 15 minutes), the
 * transcript with timestamps (click a line to hear it, search inside it), the AI summary, the
 * insights worked out by rules, and the proposed follow-ups. A task or a logged message is an
 * approval card (nothing is made until the person approves); a WhatsApp draft is only copied.
 */

type Status = "waiting" | "fetching" | "transcribing" | "summarizing" | "done" | "failed" | "no_ai_key" | "unreachable" | "no_link" | "off" | "skipped";
interface CallBrief {
  id: string; activityId: string; subject: string; at: string; provider: string; providerName: string;
  direction: string | null; answered: boolean | null; callSeconds: number | null; status: Status; statusLabel: string;
  working: boolean; reason: string | null; hasAudio: boolean; audioDeletedAt: string | null; agentName: string | null;
  leadId: string | null; contactId: string | null; sentiment: "positive" | "neutral" | "negative" | null;
  summaryText: string | null; trackerHits: number;
}
interface Segment { start: number; end: number; speaker: string | null; text: string }
interface Summary {
  text: string; needs: string[]; objections: string[]; nextSteps: { text: string; due: string | null }[];
  sentiment: "positive" | "neutral" | "negative"; followUp: { title: string; kind: "call" | "meeting" | "task" | "whatsapp" | "email"; due: string | null } | null;
  whatsapp: string | null; language: "en" | "hinglish"; writtenAt: string;
}
interface Insights {
  labelled: boolean; agentSeconds: number | null; customerSeconds: number | null; agentTalkPercent: number | null;
  longestAgentSeconds: number | null; longestCustomerSeconds: number | null; agentQuestions: number | null;
  customerQuestions: number | null; questions: number; fillerWords: number;
  trackers: { name: string; count: number; by: Record<string, number>; at: number[] }[];
}
interface CallDetail extends CallBrief {
  language: string | null; speakerMethod: "channels" | "estimated" | "none" | null; segments: Segment[];
  summary: Summary | null; insights: Insights | null; target: { kind: "lead" | "deal" | "customer"; id: string } | null;
  canRetry: boolean; canPropose: boolean; sttModel: string | null; audioSeconds: number | null;
}

const TONE: Record<Status, "success" | "info" | "danger" | "warning" | "neutral"> = {
  waiting: "info", fetching: "info", transcribing: "info", summarizing: "info", done: "success",
  failed: "danger", no_ai_key: "warning", unreachable: "warning", no_link: "neutral", off: "neutral", skipped: "neutral",
};
const MOOD = { positive: "success", neutral: "neutral", negative: "danger" } as const;

export function clock(seconds: number | null | undefined) {
  if (seconds === null || seconds === undefined) return "—";
  const whole = Math.max(0, Math.round(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

export function CallStatus({ call }: { call: { status: string; statusLabel: string; working: boolean } }) {
  return (
    <Badge variant={TONE[call.status as Status] ?? "neutral"} className="gap-1 text-[10px]">
      {call.working && <Loader2 className="size-3 animate-spin" aria-hidden />}{call.statusLabel}
    </Badge>
  );
}

/** The recorded calls of one record; nothing is shown when there are none. */
export function CallRecordings({ leadId, dealId, contactId, className }: { leadId?: string; dealId?: string; contactId?: string; className?: string }) {
  const query = leadId ? `lead_id=${leadId}` : dealId ? `deal_id=${dealId}` : contactId ? `contact_id=${contactId}` : null;
  const calls = useApi<CallBrief[]>(query ? `/call-intel/calls?${query}&limit=20` : null);
  const [open, setOpen] = React.useState<string | null>(null);
  const working = (calls.data ?? []).some((c) => c.working);
  const { reload } = calls;
  React.useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(reload, 8000);
    return () => window.clearInterval(timer);
  }, [working, reload]);
  if (!calls.data || calls.data.length === 0) return null;
  return (
    <section className={cn("border border-border bg-surface p-5 shadow-sm", className)} aria-label="Recorded calls">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">Recorded calls</h2>
        <span className="text-[11px] text-muted-foreground">Transcripts and summaries from your call provider&apos;s recordings and recorded browser calls</span>
      </div>
      <ul className="mt-3 divide-y divide-border border border-border">
        {calls.data.map((call) => (
          <li key={call.id}>
            <button type="button" className="flex w-full items-start gap-2.5 px-3 py-2.5 text-left text-xs hover:bg-surface-2/60"
              aria-expanded={open === call.id} onClick={() => setOpen(open === call.id ? null : call.id)}>
              {open === call.id ? <ChevronDown className="mt-0.5 size-3.5 shrink-0" aria-hidden /> : <ChevronRight className="mt-0.5 size-3.5 shrink-0" aria-hidden />}
              <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="font-medium">{call.subject}</span>
                  <CallStatus call={call} />
                  {call.sentiment && <Badge variant={MOOD[call.sentiment]} className="text-[10px] capitalize">{call.sentiment}</Badge>}
                </span>
                <span className="mt-0.5 block text-muted-foreground">
                  {formatDateTime(call.at)} · {call.providerName}{call.callSeconds ? ` · ${clock(call.callSeconds)}` : ""}{call.agentName ? ` · ${call.agentName}` : ""}
                </span>
                {call.summaryText && <span className="mt-1 line-clamp-2 block text-foreground/90">{call.summaryText}</span>}
              </span>
            </button>
            {open === call.id && <CallView id={call.id} onChanged={reload} />}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** One call: status, player, transcript, summary, insights and follow-ups (also on Activities). */
export function CallView({ id, onChanged }: { id: string; onChanged: () => void }) {
  const detail = useApi<CallDetail>(`/call-intel/calls/${id}`);
  const call = detail.data;
  const audioRef = React.useRef<HTMLAudioElement | null>(null);
  const [src, setSrc] = React.useState<string | null>(null);
  const [playing, setPlaying] = React.useState(false);
  const [loadingAudio, setLoadingAudio] = React.useState(false);
  const [retrying, setRetrying] = React.useState(false);
  const { reload } = detail;
  const working = Boolean(call?.working);
  React.useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(() => { reload(); onChanged(); }, 8000);
    return () => window.clearInterval(timer);
  }, [working, reload, onChanged]);

  async function ensureAudio(): Promise<HTMLAudioElement | null> {
    if (src && audioRef.current) return audioRef.current;
    setLoadingAudio(true);
    try {
      const link = await api<{ url: string }>(`/call-intel/calls/${id}/audio-link`, { method: "POST" });
      const audio = audioRef.current;
      if (audio) audio.src = link.url;
      setSrc(link.url);
      return audio;
    } catch (error) {
      toast.error(message(error));
      return null;
    } finally {
      setLoadingAudio(false);
    }
  }
  async function seek(at: number) {
    const audio = await ensureAudio();
    if (!audio) return;
    const go = () => { audio.currentTime = at; void audio.play().catch(() => undefined); };
    if (audio.readyState >= 1) go(); else audio.addEventListener("loadedmetadata", go, { once: true });
  }
  async function toggle() {
    const audio = await ensureAudio();
    if (!audio) return;
    if (audio.paused) void audio.play().catch(() => undefined); else audio.pause();
  }
  async function retry() {
    setRetrying(true);
    try {
      await api(`/call-intel/calls/${id}/retry`, { method: "POST" });
      toast.success("Janus will fetch and transcribe this call again.");
      reload(); onChanged();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setRetrying(false);
    }
  }

  if (detail.error) return <p role="alert" className="px-3 pb-3 text-xs text-danger">{detail.error}</p>;
  if (!call) return <p className="flex items-center gap-1.5 px-3 pb-3 text-xs text-muted-foreground"><Loader2 className="size-3 animate-spin" aria-hidden />Opening the call…</p>;

  return (
    <div className="flex flex-col gap-4 border-t border-border bg-surface-2/30 px-3 py-3 sm:px-4">
      {call.reason && (
        <p className={cn("flex items-start gap-1.5 text-xs", call.status === "done" || call.working ? "text-muted-foreground" : "text-warning")}>
          {call.status !== "done" && !call.working && <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />}{call.reason}
        </p>
      )}
      {call.status === "off" && <p className="text-xs text-muted-foreground">An admin can switch it on in <Link className="text-accent hover:underline" href="/call-settings">Call Transcription settings</Link>.</p>}
      {call.status === "no_ai_key" && <p className="text-xs text-muted-foreground">Keys are added in <Link className="text-accent hover:underline" href="/settings?tab=ai">Settings → AI</Link>.</p>}

      <div className="flex flex-wrap items-center gap-2">
        {call.hasAudio ? (
          <Button size="sm" variant="secondary" className="gap-1.5" disabled={loadingAudio} onClick={() => void toggle()}>
            {loadingAudio ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : playing ? <Pause className="size-3.5" aria-hidden /> : <Play className="size-3.5" aria-hidden />}
            {playing ? "Pause" : "Play recording"}
          </Button>
        ) : (
          <span className="text-[11px] text-muted-foreground">{call.audioDeletedAt ? `Audio removed on ${formatDateTime(call.audioDeletedAt)} (your company's retention). The transcript stays.` : "No audio stored in Janus for this call."}</span>
        )}
        {call.canRetry && (
          <Button size="sm" variant="ghost" className="gap-1.5" disabled={retrying} onClick={() => void retry()}>
            {retrying ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <RotateCw className="size-3.5" aria-hidden />}Transcribe again
          </Button>
        )}
        {call.sttModel && <span className="text-[11px] text-muted-foreground">Transcribed with {call.sttModel}{call.language ? ` · heard as ${call.language}` : ""}</span>}
      </div>
      {/* Always in the page so a click on a line can play at once; shown once it has a link. */}
      <audio ref={audioRef} controls preload="metadata" className={src ? "w-full" : "hidden"}
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}
        onError={() => { if (src) { setSrc(null); setPlaying(false); } }} />

      {call.summary && <SummaryView call={call} summary={call.summary} />}
      {call.insights && <InsightsView insights={call.insights} onSeek={(at) => void seek(at)} />}
      {call.segments.length > 0 && <Transcript call={call} onSeek={(at) => void seek(at)} />}
      {call.segments.length > 0 && <AskCall id={call.id} />}
    </div>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</p>
      <ul className="mt-1 flex flex-col gap-1 text-[13px]">
        {items.map((item, i) => <li key={i} className="flex gap-1.5"><span className="mt-2 size-1 shrink-0 bg-muted-foreground" aria-hidden />{item}</li>)}
      </ul>
    </div>
  );
}

function dueIso(day: string | null) {
  return companyTimeToIso(day ?? companyDay(new Date(), 1), "11:00");
}

function SummaryView({ call, summary }: { call: CallDetail; summary: Summary }) {
  const [task, setTask] = React.useState<ActionOut | null>(null);
  const [logged, setLogged] = React.useState<ActionOut | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [draft, setDraft] = React.useState(summary.whatsapp ?? "");
  const base = call.target ? `/crm/ai/records/${call.target.kind}/${call.target.id}` : null;
  async function propose() {
    if (!base || !summary.followUp) return;
    setBusy(true);
    try {
      setTask(await api<ActionOut>(`${base}/task`, { method: "POST", body: JSON.stringify({ kind: summary.followUp.kind, title: summary.followUp.title, dueAt: dueIso(summary.followUp.due) }) }));
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }
  async function logSent() {
    if (!base) return;
    try {
      setLogged(await api<ActionOut>(`${base}/log`, { method: "POST", body: JSON.stringify({ channel: "whatsapp", text: draft.trim() }) }));
    } catch (error) {
      toast.error(message(error));
    }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(draft); toast.success("Message copied. Send it yourself from WhatsApp or Chats."); } catch { toast.error("Could not copy. Select the text and copy it."); }
  }
  return (
    <div className="flex flex-col gap-3 border border-border bg-surface px-3 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <Sparkles className="size-3.5 text-accent" aria-hidden />
        <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Summary</p>
        <Badge variant={MOOD[summary.sentiment]} className="text-[10px] capitalize">{summary.sentiment}</Badge>
        <span className="text-[11px] text-muted-foreground">Written by your AI from the transcript · {summary.language === "hinglish" ? "Hinglish" : "English"}. Check before acting on it.</span>
      </div>
      <p className="text-[13px] leading-relaxed">{summary.text}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <List title="Customer needs" items={summary.needs} />
        <List title="Objections" items={summary.objections} />
      </div>
      <List title="Next steps" items={summary.nextSteps.map((s) => (s.due ? `${s.text} (by ${s.due})` : s.text))} />
      {summary.followUp && base && call.canPropose && (
        <div className="border border-border bg-surface-2/40 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Proposed follow-up</p>
          <p className="mt-0.5 text-[13px]">{summary.followUp.title}{summary.followUp.due ? ` · ${summary.followUp.due}` : " · tomorrow"}</p>
          {!task && (
            <Button size="sm" variant="secondary" className="mt-2 gap-1.5" disabled={busy} onClick={() => void propose()}>
              {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <CalendarPlus className="size-3.5" aria-hidden />}Prepare this task
            </Button>
          )}
          {task && <ActionCard action={task} onChange={setTask} />}
        </div>
      )}
      {summary.whatsapp && (
        <div className="flex flex-col gap-2 border border-border bg-surface-2/40 px-3 py-2">
          <p className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground"><MessageCircle className="size-3.5" aria-hidden />WhatsApp draft</p>
          <Textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={3} className="rounded-none text-[13px]" aria-label="WhatsApp draft" />
          <p className="text-[11px] text-muted-foreground">Janus never sends it for you.</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" className="gap-1.5" disabled={!draft.trim()} onClick={() => void copy()}><Copy className="size-3.5" aria-hidden />Copy</Button>
            {base && call.canPropose && !logged && <Button size="sm" variant="ghost" disabled={!draft.trim()} onClick={() => void logSent()}>Log as sent</Button>}
          </div>
          {logged && <ActionCard action={logged} onChange={setLogged} />}
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="border border-border bg-surface px-3 py-2">
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <p className="text-sm font-semibold tabular-nums">{value}</p>
      {hint && <p className="text-[10px] text-muted-foreground">{hint}</p>}
    </div>
  );
}

function InsightsView({ insights, onSeek }: { insights: Insights; onSeek: (at: number) => void }) {
  const ratio = insights.agentTalkPercent;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Insights <span className="font-normal normal-case">· counted from the transcript, filler words left out</span></p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Talk / listen" value={ratio === null ? "—" : `${ratio}% / ${100 - ratio}%`} hint={insights.labelled ? "Agent / customer" : "Speakers not known"} />
        <Stat label="Longest monologue" value={clock(insights.longestAgentSeconds)} hint={insights.longestCustomerSeconds !== null ? `Customer: ${clock(insights.longestCustomerSeconds)}` : undefined} />
        <Stat label="Questions asked" value={insights.agentQuestions === null ? String(insights.questions) : String(insights.agentQuestions)} hint={insights.agentQuestions === null ? "In the whole call" : `By the agent · customer ${insights.customerQuestions}`} />
        <Stat label="Filler words" value={String(insights.fillerWords)} hint="um, uh, hmm" />
      </div>
      {insights.trackers.length > 0 && (
        <div className="flex flex-wrap gap-1.5" aria-label="Trackers heard">
          {insights.trackers.map((t) => (
            <button key={t.name} type="button" onClick={() => t.at[0] !== undefined && onSeek(t.at[0])}
              className="inline-flex items-center gap-1 border border-accent-border bg-accent-muted px-2 py-0.5 text-[11px] text-accent hover:underline"
              title={`Heard at ${t.at.map((a) => clock(a)).join(", ")}`}>
              {t.name} <span className="tabular-nums">×{t.count}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function highlight(text: string, query: string) {
  if (!query) return text;
  const lower = text.toLocaleLowerCase();
  const needle = query.toLocaleLowerCase();
  const parts: React.ReactNode[] = [];
  let from = 0;
  let at = lower.indexOf(needle);
  while (at !== -1) {
    parts.push(text.slice(from, at), <mark key={at} className="bg-warning-muted text-foreground">{text.slice(at, at + needle.length)}</mark>);
    from = at + needle.length;
    at = lower.indexOf(needle, from);
  }
  parts.push(text.slice(from));
  return parts;
}

function Transcript({ call, onSeek }: { call: CallDetail; onSeek: (at: number) => void }) {
  const [query, setQuery] = React.useState("");
  const q = query.trim();
  const hits = q ? call.segments.filter((s) => s.text.toLocaleLowerCase().includes(q.toLocaleLowerCase())).length : 0;
  const shown = q ? call.segments.filter((s) => s.text.toLocaleLowerCase().includes(q.toLocaleLowerCase())) : call.segments;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Transcript</p>
        <div className="relative w-full sm:w-64">
          <Search className="absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search this call" aria-label="Search the transcript" className="h-8 rounded-none pl-7 text-xs" />
        </div>
      </div>
      {call.speakerMethod === "estimated" && <p className="text-[11px] text-muted-foreground">Who said each line is estimated by AI from what was said (the recording has one channel).</p>}
      {q && <p className="text-[11px] text-muted-foreground" aria-live="polite">{hits === 0 ? "Not said in this call." : `${hits} line${hits === 1 ? "" : "s"} found`}</p>}
      <ol className="max-h-96 overflow-y-auto border border-border bg-surface">
        {shown.map((s, i) => (
          <li key={`${s.start}-${i}`}>
            <button type="button" onClick={() => onSeek(s.start)} className="flex w-full gap-2.5 px-3 py-1.5 text-left text-[13px] hover:bg-surface-2/60" title="Play from here">
              <span className="w-10 shrink-0 pt-px text-[11px] tabular-nums text-accent">{clock(s.start)}</span>
              {s.speaker && <span className={cn("w-16 shrink-0 pt-px text-[11px] font-medium", s.speaker === "Agent" ? "text-info" : "text-foreground")}>{s.speaker}</span>}
              <span className="min-w-0 break-words">{highlight(s.text, q)}</span>
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}

function AskCall({ id }: { id: string }) {
  const [question, setQuestion] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [answer, setAnswer] = React.useState<{ question: string; answer: string; mode: "ai" | "rules" } | null>(null);
  async function ask(event: React.FormEvent) {
    event.preventDefault();
    if (question.trim().length < 2) return;
    setBusy(true);
    try {
      setAnswer(await api(`/call-intel/calls/${id}/ask`, { method: "POST", body: JSON.stringify({ question: question.trim() }) }));
      setQuestion("");
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={(e) => void ask(e)} className="flex flex-col gap-2">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Ask about this call</p>
      <div className="flex gap-2">
        <Input value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={500} placeholder="e.g. Customer ne kaunsa rate bola?" aria-label="Question about this call" className="h-8 rounded-none text-xs" />
        <Button type="submit" size="sm" className="gap-1.5" disabled={busy || question.trim().length < 2}>
          {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <Send className="size-3.5" aria-hidden />}Ask
        </Button>
      </div>
      {answer && (
        <div className="border border-border bg-surface px-3 py-2 text-[13px]">
          <p className="text-[11px] text-muted-foreground">{answer.question}</p>
          <p className="mt-1 whitespace-pre-wrap">{answer.answer}</p>
        </div>
      )}
    </form>
  );
}
