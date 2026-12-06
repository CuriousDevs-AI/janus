"use client";

import * as React from "react";
import Link from "next/link";
import { CheckCircle2, History, Loader2, Plus, Save, ShieldAlert, Trash2, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { formatDateTime } from "@/lib/format";
import { istDay } from "@/lib/today";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

/**
 * CRM Management → Call Transcription (/v1/call-intel/settings, settings:manage): switch it on,
 * which calls, the spoken language, the summary language, how long audio is kept, trackers, and
 * whether in-app browser calls are recorded (always with the customer's consent, asked on the call
 * page; see backend/janus_api/calls/recording.py).
 */

interface Tracker { name: string; phrases: string[] }
interface SettingsOut {
  enabled: boolean; whichCalls: "all" | "connected"; minSeconds: number; language: "auto" | "hi" | "en";
  summaryLanguage: "en" | "hinglish"; keepAudioDays: number | null; recordBrowserCalls: boolean; trackers: Tracker[];
  updatedAt: string | null; speech: { ready: boolean; provider: string | null; model: string | null; message: string | null };
  summaryProvider: string | null; canSplitAudio: boolean; last30Days: Record<string, number>; monthlyBudgetUsd: string;
  requeued?: number;
}
interface BackfillOut {
  from: string; to: string; enabled: boolean; speechReady: boolean; speechMessage: string | null; withRecording: number;
  toQueue: number; noLink: number; skippedBySettings: number; audioMinutes: number; unknownLength: number; tooMany: boolean;
  maxCalls: number; monthlyBudgetUsd: string; spentThisMonthUsd: string; queued?: number;
}
interface Draft extends Omit<SettingsOut, "trackers"> { trackers: { name: string; phrases: string }[] }

const SUGGESTED: Tracker[] = [
  { name: "Price", phrases: ["price", "rate", "kitna", "कीमत", "दाम"] },
  { name: "Discount", phrases: ["discount", "chhoot", "kam karo", "छूट"] },
  { name: "Competitor", phrases: ["IndiaMART", "other supplier", "doosra vendor"] },
  { name: "Payment terms", phrases: ["advance", "credit", "udhaar", "payment"] },
];
const PROVIDER = { groq: "Groq", openai: "OpenAI" } as Record<string, string>;
const COUNT_LABELS: [string, string][] = [
  ["done", "Done"], ["waiting", "Waiting"], ["failed", "Failed"], ["no_ai_key", "Need an AI key"],
  ["unreachable", "Not reachable"], ["no_link", "No link from provider"], ["skipped", "Skipped"], ["off", "Arrived while off"],
];

function toDraft(s: SettingsOut): Draft {
  return { ...s, trackers: s.trackers.map((t) => ({ name: t.name, phrases: t.phrases.join(", ") })) };
}

function Row({ title, hint, children }: { title: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-2 border-b border-border px-4 py-3 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] sm:items-center">
      <div>
        <p className="text-[13px] font-medium">{title}</p>
        {hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

export function CallTranscriptionSettings() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const loaded = useApi<SettingsOut>(allowed ? "/call-intel/settings" : null);
  // What the admin changed and has not saved; until then the saved settings.
  const [edited, setDraft] = React.useState<Draft | null>(null);
  const [saving, setSaving] = React.useState(false);
  const current = loaded.data;
  const draft = edited ?? (current ? toDraft(current) : null);

  if (!allowed) return <EmptyState icon={ShieldAlert} title="Only admins change call transcription" description="Ask someone who manages settings in your company." />;
  if (loaded.error) return <p role="alert" className="text-xs text-danger">{loaded.error}</p>;
  if (!current || !draft) return <p className="flex items-center gap-1.5 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" aria-hidden />Loading…</p>;

  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch });
  const setTracker = (index: number, patch: Partial<Draft["trackers"][number]>) =>
    set({ trackers: draft.trackers.map((t, i) => (i === index ? { ...t, ...patch } : t)) });
  const names = new Set(draft.trackers.map((t) => t.name.trim().toLowerCase()));

  async function save() {
    if (!draft) return;
    const trackers = draft.trackers
      .map((t) => ({ name: t.name.trim(), phrases: t.phrases.split(",").map((p) => p.trim()).filter(Boolean) }))
      .filter((t) => t.name || t.phrases.length);
    const broken = trackers.find((t) => !t.name || !t.phrases.length);
    if (broken) { toast.error("Each tracker needs a name and at least one word."); return; }
    setSaving(true);
    try {
      const saved = await api<SettingsOut>("/call-intel/settings", {
        method: "PUT",
        body: JSON.stringify({
          enabled: draft.enabled, whichCalls: draft.whichCalls, minSeconds: draft.minSeconds, language: draft.language,
          summaryLanguage: draft.summaryLanguage, keepAudioDays: draft.keepAudioDays, recordBrowserCalls: draft.recordBrowserCalls, trackers,
        }),
      });
      setDraft(toDraft(saved));
      loaded.reload();
      toast.success(saved.requeued ? `Saved. ${saved.requeued} call(s) from the last week will be transcribed now.` : "Saved.");
    } catch (error) {
      toast.error(message(error));
    } finally {
      setSaving(false);
    }
  }

  const speech = current.speech;
  return (
    <div className="flex max-w-3xl flex-col gap-5 pb-8">
      <section className="border border-border bg-surface">
        <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold">Transcribe call recordings</h2>
            <p className="text-[11px] text-muted-foreground">For calls from Exotel, Tata Smartflo, Knowlarity and Ozonetel (Plugins → Telephony). MyOperator sends no recording link.</p>
          </div>
          <Switch checked={draft.enabled} onCheckedChange={(v) => set({ enabled: v })} aria-label="Transcribe call recordings" />
        </div>
        <div className="flex flex-col gap-1.5 px-4 py-3 text-xs">
          {speech.ready ? (
            <p className="flex items-center gap-1.5 text-success"><CheckCircle2 className="size-3.5" aria-hidden />Speech to text: {PROVIDER[speech.provider ?? ""] ?? speech.provider} · {speech.model}, with your key.</p>
          ) : (
            <p className="flex items-start gap-1.5 text-warning"><TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden /><span>{speech.message} <Link href="/settings?tab=ai" className="text-accent hover:underline">Open Settings → AI</Link></span></p>
          )}
          <p className="text-muted-foreground">
            Summaries: {current.summaryProvider ? `your ${PROVIDER[current.summaryProvider] ?? current.summaryProvider} chat model` : "need an AI key (transcripts and insights work without one)"}.
            {" "}Calls share a monthly AI budget of ${current.monthlyBudgetUsd}.
          </p>
          {!current.canSplitAudio && <p className="text-muted-foreground">This server cannot cut audio (no ffmpeg): recordings over 24 MB are not transcribed, and two-channel recordings are not split by speaker.</p>}
        </div>
      </section>

      <section className="border border-border bg-surface">
        <Row title="Which calls" hint="Short or unanswered calls rarely need a transcript.">
          <div className="flex flex-wrap items-center gap-2">
            <Select value={draft.whichCalls} onValueChange={(v) => set({ whichCalls: v as Draft["whichCalls"] })}>
              <SelectTrigger className="h-8 w-auto min-w-[170px] rounded-none text-xs" aria-label="Which calls"><SelectValue /></SelectTrigger>
              <SelectContent className="rounded-none">
                <SelectItem value="connected">Connected calls over</SelectItem>
                <SelectItem value="all">Every recorded call</SelectItem>
              </SelectContent>
            </Select>
            {draft.whichCalls === "connected" && (
              <span className="flex items-center gap-1.5 text-xs">
                <Input type="number" min={0} max={3600} value={draft.minSeconds} aria-label="Minimum seconds"
                  onChange={(e) => set({ minSeconds: Math.max(0, Math.min(3600, Number(e.target.value) || 0)) })} className="h-8 w-20 rounded-none text-xs" />
                seconds
              </span>
            )}
          </div>
        </Row>
        <Row title="Spoken language" hint="Janus keeps the words as spoken: Hindi stays Hindi, Hinglish stays Hinglish.">
          <Select value={draft.language} onValueChange={(v) => set({ language: v as Draft["language"] })}>
            <SelectTrigger className="h-8 w-full rounded-none text-xs sm:w-60" aria-label="Spoken language"><SelectValue /></SelectTrigger>
            <SelectContent className="rounded-none">
              <SelectItem value="auto">Detect on each call (Hindi, Hinglish, English)</SelectItem>
              <SelectItem value="hi">Mostly Hindi</SelectItem>
              <SelectItem value="en">Mostly English</SelectItem>
            </SelectContent>
          </Select>
        </Row>
        <Row title="Summary language" hint="The summary, next steps and WhatsApp draft.">
          <Select value={draft.summaryLanguage} onValueChange={(v) => set({ summaryLanguage: v as Draft["summaryLanguage"] })}>
            <SelectTrigger className="h-8 w-full rounded-none text-xs sm:w-60" aria-label="Summary language"><SelectValue /></SelectTrigger>
            <SelectContent className="rounded-none">
              <SelectItem value="en">English</SelectItem>
              <SelectItem value="hinglish">Hinglish (Hindi in Roman script)</SelectItem>
            </SelectContent>
          </Select>
        </Row>
        <Row title="Keep audio" hint="After this, the audio is deleted; the transcript, summary and insights stay.">
          <Select value={draft.keepAudioDays === null ? "keep" : String(draft.keepAudioDays)} onValueChange={(v) => set({ keepAudioDays: v === "keep" ? null : Number(v) })}>
            <SelectTrigger className="h-8 w-full rounded-none text-xs sm:w-60" aria-label="Keep audio"><SelectValue /></SelectTrigger>
            <SelectContent className="rounded-none">
              <SelectItem value="keep">Until the call is deleted</SelectItem>
              <SelectItem value="30">30 days</SelectItem>
              <SelectItem value="90">90 days</SelectItem>
              <SelectItem value="180">180 days</SelectItem>
              <SelectItem value="365">1 year</SelectItem>
            </SelectContent>
          </Select>
        </Row>
        <Row title="Record in-app browser calls" hint="Calls your team makes from Janus in the browser (Call → Call in the browser).">
          <div className="flex items-start gap-2">
            <Switch checked={draft.recordBrowserCalls} onCheckedChange={(v) => set({ recordBrowserCalls: v })} aria-label="Record in-app browser calls" />
            <p className="text-[11px] text-muted-foreground">
              Both sides are told. Your rep sees &ldquo;This call will be recorded&rdquo;; the customer reads a notice and must tick &ldquo;I agree&rdquo; before joining, or joins without recording. Their answer goes in the consent log.
              {draft.recordBrowserCalls && !draft.enabled ? " Recordings are kept but transcribed only while transcription is on." : ""}
            </p>
          </div>
        </Row>
      </section>

      <section className="border border-border bg-surface">
        <div className="border-b border-border px-4 py-3">
          <h2 className="text-sm font-semibold">Trackers</h2>
          <p className="text-[11px] text-muted-foreground">Words Janus counts in every call: write each way people say them, in English, Hinglish and Hindi, separated by commas.</p>
        </div>
        <ul className="divide-y divide-border">
          {draft.trackers.map((t, i) => (
            <li key={i} className="grid gap-2 px-4 py-2.5 sm:grid-cols-[160px_minmax(0,1fr)_auto] sm:items-center">
              <Input value={t.name} maxLength={60} placeholder="Name" aria-label="Tracker name" onChange={(e) => setTracker(i, { name: e.target.value })} className="h-8 rounded-none text-xs" />
              <Input value={t.phrases} placeholder="price, rate, कीमत" aria-label={`Words for ${t.name || "this tracker"}`} onChange={(e) => setTracker(i, { phrases: e.target.value })} className="h-8 rounded-none text-xs" />
              <Button size="sm" variant="ghost" className="h-8 gap-1 text-xs" onClick={() => set({ trackers: draft.trackers.filter((_, j) => j !== i) })} aria-label={`Remove ${t.name || "tracker"}`}><Trash2 className="size-3.5" aria-hidden /></Button>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-center gap-2 border-t border-border px-4 py-2.5">
          <Button size="sm" variant="secondary" className="gap-1.5" disabled={draft.trackers.length >= 30} onClick={() => set({ trackers: [...draft.trackers, { name: "", phrases: "" }] })}><Plus className="size-3.5" aria-hidden />Add tracker</Button>
          {SUGGESTED.filter((s) => !names.has(s.name.toLowerCase())).map((s) => (
            <Button key={s.name} size="sm" variant="ghost" className="text-xs" onClick={() => set({ trackers: [...draft.trackers, { name: s.name, phrases: s.phrases.join(", ") }] })}>+ {s.name}</Button>
          ))}
        </div>
      </section>

      <div className="flex flex-wrap items-center gap-3">
        <Button className="gap-1.5" disabled={saving} onClick={() => void save()}>
          {saving ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Save className="size-4" aria-hidden />}Save
        </Button>
        {current.updatedAt && <span className="text-[11px] text-muted-foreground">Last changed {formatDateTime(current.updatedAt)}</span>}
      </div>

      <OlderCalls savedOn={current.enabled} onQueued={loaded.reload} />

      <section className="border border-border bg-surface px-4 py-3">
        <h2 className="text-sm font-semibold">Last 30 days</h2>
        <dl className="mt-2 grid grid-cols-2 gap-x-6 gap-y-1 text-xs sm:grid-cols-4">
          {COUNT_LABELS.map(([key, label]) => (
            <div key={key} className="flex justify-between gap-2"><dt className="text-muted-foreground">{label}</dt><dd className="tabular-nums">{current.last30Days[key] ?? 0}</dd></div>
          ))}
        </dl>
      </section>
    </div>
  );
}

const MAX_BACK = 90;

/** Older telephony calls (logged before transcription was on) filed for transcription, by date. */
function OlderCalls({ savedOn, onQueued }: { savedOn: boolean; onQueued: () => void }) {
  const today = istDay();
  const earliest = istDay(new Date(), -MAX_BACK);
  const [from, setFrom] = React.useState(istDay(new Date(), -30));
  const [to, setTo] = React.useState(today);
  const [busy, setBusy] = React.useState(false);
  const valid = Boolean(from && to && from <= to && from >= earliest && to <= today);
  const preview = useApi<BackfillOut>(valid ? `/call-intel/backfill?from=${from}&to=${to}` : null);
  const p = preview.data;

  async function run() {
    if (!p || !window.confirm(`File ${p.toQueue} older call(s) for transcription? They use your AI key and this month's call AI budget.`)) return;
    setBusy(true);
    try {
      const done = await api<BackfillOut>("/call-intel/backfill", { method: "POST", body: JSON.stringify({ from, to }) });
      toast.success(done.queued ? `${done.queued} call(s) will be transcribed in turn.` : "No calls to file: they are already filed.");
      preview.reload();
      onQueued();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="border border-border bg-surface">
      <div className="border-b border-border px-4 py-3">
        <h2 className="text-sm font-semibold">Transcribe older calls</h2>
        <p className="text-[11px] text-muted-foreground">Calls your telephony plugin logged with a recording before transcription was on. Pick the days (up to {MAX_BACK} days back); each call is filed once, with the same rules as new calls.</p>
      </div>
      <div className="flex flex-col gap-3 px-4 py-3 text-xs">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1"><span className="text-muted-foreground">From</span>
            <Input type="date" min={earliest} max={to || today} value={from} onChange={(e) => setFrom(e.target.value)} className="h-8 w-40 rounded-none text-xs" />
          </label>
          <label className="flex flex-col gap-1"><span className="text-muted-foreground">To</span>
            <Input type="date" min={from || earliest} max={today} value={to} onChange={(e) => setTo(e.target.value)} className="h-8 w-40 rounded-none text-xs" />
          </label>
        </div>
        {!valid && <p role="alert" className="text-danger">Pick days between {earliest} and today, the first not after the last.</p>}
        {preview.error && <p role="alert" className="text-danger">{preview.error}</p>}
        {valid && !p && !preview.error && <p className="flex items-center gap-1.5 text-muted-foreground"><Loader2 className="size-3.5 animate-spin" aria-hidden />Counting calls…</p>}
        {p && (
          <>
            <p>
              <span className="font-semibold tabular-nums">{p.toQueue}</span> call(s) will be transcribed
              {p.toQueue > 0 ? ` (about ${p.audioMinutes} minutes of audio${p.unknownLength ? `, ${p.unknownLength} of unknown length` : ""})` : ""}.
              {p.withRecording > p.toQueue && (
                <span className="text-muted-foreground"> Not filed: {p.skippedBySettings} the rules above skip (not connected or too short), {p.noLink} whose provider gives no recording link.</span>
              )}
            </p>
            {p.tooMany && <p className="text-warning">More than {p.maxCalls} calls in these days: only the first {p.maxCalls} are counted. Pick fewer days and run it again for the rest.</p>}
            <p className="text-muted-foreground">
              AI budget: speech to text runs on your own AI key and is billed by your provider. Calls share a monthly budget of ${p.monthlyBudgetUsd} (${p.spentThisMonthUsd} used this month); when it runs out, transcripts wait and summaries stop until the 1st.
            </p>
            {!p.speechReady && <p className="text-warning">{p.speechMessage} Calls filed now will wait for a speech key.</p>}
            {!savedOn && <p className="text-warning">Switch transcription on and save before filing older calls.</p>}
          </>
        )}
        <div>
          <Button size="sm" variant="secondary" className="gap-1.5" disabled={busy || !p || !savedOn || p.toQueue === 0} onClick={() => void run()}>
            {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <History className="size-3.5" aria-hidden />}Transcribe older calls
          </Button>
        </div>
      </div>
    </section>
  );
}
