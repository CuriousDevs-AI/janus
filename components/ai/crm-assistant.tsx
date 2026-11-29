"use client";

import * as React from "react";
import Link from "next/link";
import { AlertTriangle, ArrowRight, ArrowUp, Check, Clock, Copy, Cpu, Download, Handshake, KeyRound, MessageSquarePlus, Star, TrendingDown, TriangleAlert, UserRoundX } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { AiPageShell } from "@/components/ai/ai-shell";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { Button } from "@/components/ui/button";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { SetupModelDialog, providerName, usePortfolioApi, type AiProvider, type KeyTarget, type PortfolioModels } from "@/features/portfolio";

interface AssistantItem { label: string; detail: string; href: string }
interface AssistantAnswer { question: string; answer: string; mode: "rules" | "ai"; intent: string | null; items: AssistantItem[]; canAnswer: string[] }
interface Credential { provider: AiProvider; model: string; keyLastFour: string; enabled: boolean }
type Turn = { id: string; q: string; a?: AssistantAnswer; pending?: boolean; error?: string };

/** What a salesperson asks most days, in their own words. */
const STARTERS: [string, React.ComponentType<{ className?: string }>][] = [
  ["Which deals are stuck?", TriangleAlert],
  ["Aaj kaun se follow-up due hain?", Clock],
  ["Who are my top leads?", Star],
  ["Which new leads has nobody contacted?", UserRoundX],
  ["How much have we won this month?", Handshake],
  ["Why are we losing deals?", TrendingDown],
];

/** This page load's conversation, per person, so leaving the page and coming back keeps it. */
const conversations = new Map<string, Turn[]>();

/**
 * Janus Intelligence in CRM & Sales: the salesperson's questions, answered from their own CRM
 * (a rep's own leads and deals, a manager's team's, an owner's everyone's), with the records
 * themselves to open. With the company's AI key, the answer is written from the same records.
 */
export function CrmAssistant() {
  const session = useSession();
  const manage = can(session, "ai:manage");
  const who = `${session.user.id}:crm`;
  const [turns, setTurnsState] = React.useState<Turn[]>(() => conversations.get(who) ?? []);
  const setTurns = (change: (current: Turn[]) => Turn[]) => setTurnsState((current) => { const next = change(current); conversations.set(who, next); return next; });
  const [q, setQ] = React.useState("");
  const [settingUp, setSettingUp] = React.useState(false);
  const keys = useApi<Credential[]>(manage ? "/ai/credentials" : null);
  const catalog = usePortfolioApi<PortfolioModels>(manage ? "/portfolio/intelligence/models" : null);
  const key = (keys.data ?? []).find((item) => item.enabled);
  const last = [...turns].reverse().find((turn) => turn.a)?.a;
  // Whether answers are written by AI: the saved key for those who manage it, else the last answer.
  const aiOn = manage ? Boolean(key) : last?.mode === "ai";
  const busy = turns.some((turn) => turn.pending);
  const scroller = React.useRef<HTMLDivElement>(null);
  const box = React.useRef<HTMLTextAreaElement>(null);
  React.useEffect(() => { if (turns.length) scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [turns.length, busy]);

  const target: KeyTarget = {
    path: "/ai/credentials",
    keys: keys.data ?? [],
    description: "Janus sends the provider only the CRM records behind each question, and answers only from them.",
    note: "The key is the company's. Chat suggestions, Janus Intelligence, Knowledge answers and workflows' AI steps all use it; the provider bills the key's account and Janus adds no charge.",
    ready: (name) => `${name} is ready. Janus Intelligence now writes its answers with it.`,
    optionId: (provider) => provider,
  };

  async function ask(text: string) {
    const clean = text.trim();
    if (clean.length < 2 || busy) return;
    const id = crypto.randomUUID();
    setQ("");
    if (box.current) box.current.style.height = "auto";
    box.current?.focus({ preventScroll: true });
    setTurns((current) => [...current, { id, q: clean, pending: true }]);
    try {
      const a = await api<AssistantAnswer>("/crm/analytics/assistant", { method: "POST", body: JSON.stringify({ question: clean.slice(0, 500) }) });
      setTurns((current) => current.map((turn) => turn.id === id ? { ...turn, a, pending: false } : turn));
    } catch (error) {
      setTurns((current) => current.map((turn) => turn.id === id ? { ...turn, error: message(error), pending: false } : turn));
    }
  }

  function exportThread() {
    const lines = turns.flatMap((t) => [`Q: ${t.q}`, `A: ${t.a ? [t.a.answer, ...t.a.items.map((i) => `  ${i.label}: ${i.detail}`)].join("\n") : t.error ?? ""}`, ""]);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" }));
    link.download = "janus-sales-thread.txt";
    link.click();
    URL.revokeObjectURL(link.href);
  }

  return (
    <AiPageShell page="assistant" title="Janus Intelligence"
      description="Ask about your leads, deals and follow-ups in plain words, in English or Hinglish. Answers come from your own CRM records (your team's, if you manage one), with the records to open. Janus does not guess.">
      <div className="grid gap-4 xl:grid-cols-[280px_minmax(0,1fr)]">
        {/* ── Left: new chat, model, suggestions ── */}
        <aside className="flex h-[calc(100vh-220px)] min-h-[520px] flex-col overflow-y-auto rounded-xl border border-border bg-surface">
          <div className="flex flex-col gap-2 p-3">
            <Button size="sm" variant="outline" className="w-full justify-start gap-2 border-dashed text-sm font-medium" disabled={busy} onClick={() => setTurns(() => [])}><MessageSquarePlus className="size-4" />New chat</Button>
            {turns.length > 0 && <Button size="sm" variant="ghost" className="w-full justify-start gap-2 text-xs text-muted-foreground" onClick={exportThread}><Download className="size-3.5" />Export thread</Button>}
            <div className="rounded-lg bg-surface-2/70 p-2">
              <div className="mb-1 flex items-center justify-between">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Model</span>
                {manage && <button type="button" className="rounded-md p-0.5 text-muted-foreground transition-colors hover:bg-surface hover:text-foreground" disabled={!catalog.data} onClick={() => setSettingUp(true)} aria-label="Set up a model"><Cpu className="size-3" /></button>}
              </div>
              <p className="flex h-8 items-center rounded-md border border-border bg-surface px-2.5 text-xs font-medium">
                {manage && key ? `${providerName[key.provider]} · ${key.model}` : aiOn ? "The company's AI key" : "Janus rules (no AI) · free"}
              </p>
              {manage && !key && keys.data && <button type="button" disabled={!catalog.data} onClick={() => setSettingUp(true)} className="mt-2 inline-flex items-center gap-1.5 text-[11px] font-medium text-accent hover:underline"><KeyRound className="size-3" />Add the company&apos;s AI key</button>}
              {!manage && !aiOn && <p className="mt-1.5 text-[11px] leading-snug text-muted-foreground">Your admin can add the company&apos;s AI key for written answers.</p>}
            </div>
          </div>
          <div className="mx-3 h-px bg-border" />
          <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-3">
            <div>
              <p className="mb-1.5 px-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Suggestions</p>
              <div className="flex flex-wrap gap-1.5">
                {STARTERS.map(([text, Icon]) => <button key={text} type="button" disabled={busy} onClick={() => void ask(text)} title={text} className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface-2/50 px-2 py-1.5 text-[11px] text-muted-foreground transition-all hover:border-accent/40 hover:bg-accent-muted hover:text-accent disabled:opacity-40"><Icon className="size-3 shrink-0 opacity-70" aria-hidden />{text.length > 25 ? text.slice(0, 22) + "…" : text}</button>)}
              </div>
            </div>
          </div>
          {manage && <div className="mt-auto border-t border-border p-2">
            <Link className="flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground" href="/settings?tab=ai"><Cpu className="size-3.5 shrink-0" />Manage AI key</Link>
          </div>}
        </aside>

        {/* ── Right: the conversation ── */}
        <section aria-label="Conversation with Janus" className="flex h-[calc(100vh-220px)] min-h-[520px] flex-col overflow-hidden rounded-xl border border-border bg-surface">
          <header className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
            <div className="flex min-w-0 items-center gap-2.5">
              <CuriousdevsLogo className="size-7 shrink-0 text-accent" animate />
              <div className="min-w-0"><p className="text-sm font-semibold">Janus · CRM &amp; Sales</p><p className="truncate text-xs text-muted-foreground">Your leads, deals and follow-ups · answers only from your records</p></div>
            </div>
          </header>

          <div ref={scroller} className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
            {turns.length === 0 ? <Welcome onAsk={(text) => void ask(text)} />
              : <ol className="mx-auto flex max-w-3xl flex-col gap-6" aria-live="polite">{turns.map((turn) => <li key={turn.id} className="flex flex-col gap-3">
                <p className="max-w-[85%] self-end whitespace-pre-line rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-sm text-accent-foreground">{turn.q}</p>
                <div className="flex items-start gap-3">
                  <CuriousdevsLogo className="mt-0.5 size-5 shrink-0 text-accent" animate />
                  <div className="min-w-0 flex-1 rounded-2xl rounded-tl-md border border-border bg-surface-2 px-4 py-3 text-sm">
                    {turn.pending && <Thinking />}
                    {turn.error && <p className="flex items-start gap-2 text-danger"><AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />{turn.error}</p>}
                    {turn.a && <AnswerBody answer={turn.a} onAsk={(text) => void ask(text)} />}
                  </div>
                </div>
              </li>)}</ol>}
          </div>

          <form className="border-t border-border bg-surface-2/30 p-3" onSubmit={(event) => { event.preventDefault(); void ask(q); }}>
            <div className="flex items-end gap-2 rounded-xl border border-input bg-surface px-3 py-2 shadow-sm focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
              <textarea ref={box} aria-label="Ask Janus" rows={1} value={q} maxLength={500} placeholder="Ask about your leads, deals or follow-ups…"
                onChange={(event) => { setQ(event.target.value); event.target.style.height = "auto"; event.target.style.height = `${Math.min(event.target.scrollHeight, 140)}px`; }}
                onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void ask(q); } }}
                className="max-h-[140px] min-h-[24px] flex-1 resize-none bg-transparent py-1 text-sm outline-none placeholder:text-muted-foreground" />
              <Button type="submit" size="icon" className="size-8 shrink-0 rounded-lg bg-accent text-accent-foreground shadow-sm hover:bg-accent/90" disabled={q.trim().length < 2 || busy} aria-label="Send"><ArrowUp className="size-4" /></Button>
            </div>
            <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">Enter to send · {aiOn ? "written by the company's AI from your records" : "Janus rules · free"}</p>
          </form>
        </section>
      </div>
      {settingUp && catalog.data && <SetupModelDialog models={catalog.data} target={target} onClose={() => setSettingUp(false)} onSaved={() => { setSettingUp(false); keys.reload(); }} />}
    </AiPageShell>
  );
}

function Welcome({ onAsk }: { onAsk: (text: string) => void }) {
  return <div className="mx-auto flex min-h-full max-w-2xl flex-col items-center justify-center gap-8 py-10 text-center">
    <div className="flex flex-col items-center gap-3">
      <CuriousdevsLogo className="size-14 text-accent" loading />
      <h2 className="text-xl font-semibold tracking-tight">Ask about your sales</h2>
      <p className="max-w-md text-sm leading-relaxed text-muted-foreground">Every answer lists the leads and deals behind it, ready to open, and says when the records cannot answer.</p>
    </div>
    <div className="grid w-full gap-2.5 sm:grid-cols-2">{STARTERS.map(([text, Icon]) => <button key={text} type="button" onClick={() => onAsk(text)} className="group flex items-start gap-3 rounded-xl border border-border bg-surface px-4 py-3.5 text-left text-[13px] transition-all hover:border-accent/30 hover:bg-accent-muted hover:shadow-sm">
      <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-lg bg-accent/10 text-accent transition-colors group-hover:bg-accent/20"><Icon className="size-3.5" aria-hidden /></span><span className="pt-0.5 leading-snug">{text}</span>
    </button>)}</div>
  </div>;
}

function AnswerBody({ answer, onAsk }: { answer: AssistantAnswer; onAsk: (text: string) => void }) {
  const text = [answer.answer, ...answer.items.map((item) => `${item.label}: ${item.detail}`)].join("\n");
  return <>
    <p className="whitespace-pre-line leading-relaxed">{answer.answer}</p>
    {answer.items.length > 0 && <ul className="mt-3 overflow-hidden rounded-lg border border-border bg-surface">{answer.items.map((item, row) => <li key={item.href + item.label} className={row ? "border-t border-border" : ""}>
      <Link href={item.href} className="group grid gap-x-4 gap-y-0.5 px-3 py-2 hover:bg-surface-2 sm:grid-cols-[minmax(140px,0.35fr)_1fr_auto] sm:items-center">
        <span className="truncate font-medium">{item.label}</span>
        <span className="truncate text-muted-foreground">{item.detail}</span>
        <ArrowRight className="hidden size-3.5 text-muted-foreground group-hover:text-accent sm:block" aria-hidden />
      </Link>
    </li>)}</ul>}
    {!answer.intent && <div className="mt-3 flex flex-wrap gap-1.5">{answer.canAnswer.map((s) => <button key={s} type="button" onClick={() => onAsk(s)} className="rounded-lg border border-border bg-surface px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:border-accent/40 hover:text-accent">{s}</button>)}</div>}
    <p className="mt-2.5 text-[11px] text-muted-foreground">{answer.mode === "ai" ? "Written by the company's AI · from your records" : "Janus rules · free · from your records"}</p>
    <CopyAnswer text={text} />
  </>;
}

function CopyAnswer({ text }: { text: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }
    catch { toast.error("Could not copy. Select the answer and copy it instead."); }
  };
  return <button type="button" onClick={() => void copy()} className="mt-2 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-surface hover:text-foreground">{copied ? <><Check className="size-3" aria-hidden />Copied</> : <><Copy className="size-3" aria-hidden />Copy answer</>}</button>;
}

function Thinking() {
  return <p className="flex items-center gap-2 text-muted-foreground" role="status"><span className="flex gap-1" aria-hidden>{[0, 1, 2].map((dot) => <span key={dot} className="size-1.5 animate-bounce rounded-full bg-muted-foreground" style={{ animationDelay: `${dot * 120}ms` }} />)}</span>Reading your CRM…</p>;
}
