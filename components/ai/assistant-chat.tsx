"use client";

import * as React from "react";
import { AlertTriangle, ArrowUp, Check, Copy, Download, MessageSquarePlus, ThumbsDown, ThumbsUp } from "lucide-react";
import { api } from "@/lib/api/client";
import { toast } from "sonner";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * Janus Intelligence's one chat, the same in every workspace: a side panel (new chat, model,
 * suggestions) and the conversation (welcome, questions and answers, the box to ask in). Each
 * workspace brings only what differs: where answers come from and how an answer is drawn.
 */

export type Suggestion = { text: string; icon?: React.ComponentType<{ className?: string }> };

/** One question and its answer, drawn by the workspace that answered it. */
/** One question and its answer, drawn by the workspace that answered it. `feedback` names the AI
 * feature that wrote it, so people can say whether it helped (shown only for AI-written answers). */
export type ChatTurn = { id: string; q: string; pending?: boolean; error?: string; body?: React.ReactNode; copy?: string; feedback?: string };

export function AssistantChat({
  name, subtitle, welcome, suggestions, turns, onAsk, onNewChat, model, sidebar, sidebarFooter,
  placeholder, hint, thinking = "Reading your records…", composerTools, attachments, locked, below, offset = 220,
}: {
  /** "Janus · CRM & Sales" */
  name: string;
  subtitle: string;
  welcome: { title: string; text: string };
  suggestions: Suggestion[];
  turns: ChatTurn[];
  onAsk: (question: string) => void;
  onNewChat: () => void;
  /** The Model box's content: what answers, and how to change it. */
  model: React.ReactNode;
  /** More of the side panel under the suggestions (companies to ask about, history). */
  sidebar?: React.ReactNode;
  sidebarFooter?: React.ReactNode;
  placeholder: string;
  /** Under the box: "Enter to send · Janus rules · free". */
  hint: string;
  thinking?: string;
  composerTools?: React.ReactNode;
  attachments?: React.ReactNode;
  /** Why this person cannot ask here; the chat shows it instead of the box. */
  locked?: React.ReactNode;
  below?: React.ReactNode;
  /** How much of the screen sits above the chat (header, tabs), so the box to ask in stays in view. */
  offset?: number;
}) {
  const [q, setQ] = React.useState("");
  const busy = turns.some((turn) => turn.pending);
  const scroller = React.useRef<HTMLDivElement>(null);
  const box = React.useRef<HTMLTextAreaElement>(null);
  // Keep the newest message in view as the conversation grows.
  React.useEffect(() => { if (turns.length) scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [turns.length, busy]);

  const send = (text: string) => {
    if (!text.trim() || busy || locked) return;
    onAsk(text.trim());
    setQ("");
    if (box.current) box.current.style.height = "auto";
    box.current?.focus({ preventScroll: true });
  };

  const exportThread = () => {
    const lines = turns.flatMap((turn) => [`Q: ${turn.q}`, `A: ${turn.copy ?? turn.error ?? ""}`, ""]);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" }));
    link.download = "janus-thread.txt";
    link.click();
    URL.revokeObjectURL(link.href);
  };

  return <div className="flex flex-col gap-4" style={{ "--chat-offset": `${offset}px` } as React.CSSProperties}>
    <div className="grid gap-4 xl:grid-cols-[280px_minmax(0,1fr)]">
      <aside className="flex flex-col overflow-y-auto rounded-xl border border-border bg-surface xl:h-[calc(100dvh-var(--chat-offset))] xl:min-h-[480px]">
        <div className="flex flex-col gap-2 p-3">
          <Button size="sm" variant="outline" className="w-full justify-start gap-2 border-dashed text-sm font-medium" disabled={busy || !turns.length} onClick={onNewChat}><MessageSquarePlus className="size-4" />New chat</Button>
          {turns.some((turn) => turn.copy) && <Button size="sm" variant="ghost" className="w-full justify-start gap-2 text-xs text-muted-foreground" onClick={exportThread}><Download className="size-3.5" />Export thread</Button>}
          <div className="rounded-lg bg-surface-2/70 p-2">
            <p className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Model</p>
            {model}
          </div>
        </div>
        <div className="mx-3 h-px bg-border" />
        <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-3">
          {suggestions.length > 0 && <div>
            <p className="mb-1.5 px-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Suggestions</p>
            <div className="flex flex-col gap-1">
              {suggestions.map(({ text, icon: Icon }) => <button key={text} type="button" disabled={busy || Boolean(locked)} onClick={() => send(text)}
                className="flex items-start gap-2 rounded-lg px-2 py-1.5 text-left text-[12px] leading-snug text-muted-foreground transition-colors hover:bg-accent-muted hover:text-accent disabled:opacity-40">
                {Icon && <Icon className="mt-0.5 size-3.5 shrink-0 opacity-70" aria-hidden />}<span>{text}</span>
              </button>)}
            </div>
          </div>}
          {sidebar}
        </div>
        {sidebarFooter && <div className="mt-auto border-t border-border p-2">{sidebarFooter}</div>}
      </aside>

      <section aria-label="Conversation with Janus" className="flex h-[calc(100dvh-200px)] min-h-[480px] flex-col overflow-hidden rounded-xl border border-border bg-surface xl:h-[calc(100dvh-var(--chat-offset))] xl:min-h-[480px]">
        <header className="flex items-center gap-2.5 border-b border-border px-4 py-3">
          <CuriousdevsLogo className="size-7 shrink-0 text-accent" animate />
          <div className="min-w-0"><p className="text-sm font-semibold">{name}</p><p className="truncate text-xs text-muted-foreground">{subtitle}</p></div>
        </header>

        <div ref={scroller} className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          {turns.length === 0 ? <Welcome welcome={welcome} suggestions={locked ? [] : suggestions} onAsk={send} locked={locked} />
            : <ol className="mx-auto flex max-w-3xl flex-col gap-6" aria-live="polite">{turns.map((turn) => <li key={turn.id} className="flex flex-col gap-3">
              <p className="max-w-[85%] self-end whitespace-pre-line rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-sm text-accent-foreground">{turn.q}</p>
              <div className="flex items-start gap-3">
                <CuriousdevsLogo className="mt-0.5 size-5 shrink-0 text-accent" animate />
                <div className="min-w-0 flex-1 rounded-2xl rounded-tl-md border border-border bg-surface-2 px-4 py-3 text-sm">
                  {turn.pending && <Thinking text={thinking} />}
                  {turn.error && <p className="flex items-start gap-2 text-danger"><AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />{turn.error}</p>}
                  {turn.body}
                  {turn.copy && !turn.pending && <div className="mt-2 flex flex-wrap items-center gap-1"><CopyAnswer text={turn.copy} />{turn.feedback && <Feedback feature={turn.feedback} />}</div>}
                </div>
              </div>
            </li>)}</ol>}
        </div>

        {!locked && <form className="border-t border-border bg-surface-2/30 p-3" onSubmit={(event) => { event.preventDefault(); send(q); }}>
          {attachments}
          <div className="flex items-end gap-2 rounded-xl border border-input bg-surface px-3 py-2 focus-within:border-accent">
            {composerTools && <div className="flex shrink-0 gap-0.5 pb-0.5">{composerTools}</div>}
            <textarea ref={box} aria-label="Ask Janus" rows={1} value={q} maxLength={2000} placeholder={placeholder}
              onChange={(event) => { setQ(event.target.value); event.target.style.height = "auto"; event.target.style.height = `${Math.min(event.target.scrollHeight, 140)}px`; }}
              onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(q); } }}
              className="max-h-[140px] min-h-[24px] flex-1 resize-none bg-transparent py-1 text-sm outline-none placeholder:text-muted-foreground" />
            <Button type="submit" size="icon" className="size-8 shrink-0 rounded-lg" disabled={!q.trim() || busy} aria-label="Send"><ArrowUp className="size-4" /></Button>
          </div>
          <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">{hint}</p>
        </form>}
      </section>
    </div>
    {below}
  </div>;
}

function Welcome({ welcome, suggestions, onAsk, locked }: { welcome: { title: string; text: string }; suggestions: Suggestion[]; onAsk: (text: string) => void; locked?: React.ReactNode }) {
  return <div className="mx-auto flex min-h-full max-w-2xl flex-col items-center justify-center gap-8 py-10 text-center">
    <div className="flex flex-col items-center gap-3">
      <CuriousdevsLogo className="size-14 text-accent" loading />
      <h2 className="text-xl font-semibold tracking-tight">{welcome.title}</h2>
      <p className="max-w-md text-sm leading-relaxed text-muted-foreground">{welcome.text}</p>
    </div>
    {locked && <div className="max-w-md rounded-lg border border-border bg-surface-2 px-4 py-3 text-sm text-muted-foreground">{locked}</div>}
    {suggestions.length > 0 && <div className="grid w-full gap-2.5 sm:grid-cols-2">{suggestions.map(({ text, icon: Icon }) => <button key={text} type="button" onClick={() => onAsk(text)}
      className="group flex items-start gap-3 rounded-xl border border-border bg-surface px-4 py-3.5 text-left text-[13px] transition-colors hover:border-accent/30 hover:bg-accent-muted">
      {Icon && <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-lg bg-accent/10 text-accent group-hover:bg-accent/20"><Icon className="size-3.5" aria-hidden /></span>}<span className="pt-0.5 leading-snug">{text}</span>
    </button>)}</div>}
  </div>;
}

/** Whether an AI answer helped. Only the verdict is kept, never the question or the answer; the
 * AI Dashboard scores each feature from these. */
function Feedback({ feature }: { feature: string }) {
  const [said, setSaid] = React.useState<boolean | null>(null);
  const say = async (helpful: boolean) => {
    setSaid(helpful);
    try { await api("/ai/feedback", { method: "POST", body: JSON.stringify({ feature, helpful }) }); }
    catch { setSaid(null); toast.error("Could not send that. Try again."); }
  };
  if (said !== null) return <span className="px-1.5 text-[11px] text-muted-foreground">{said ? "Glad it helped." : "Thanks, noted."}</span>;
  return <span className="inline-flex items-center gap-0.5 text-[11px] text-muted-foreground">Helpful?
    <button type="button" onClick={() => void say(true)} className="rounded-md p-1 hover:bg-surface hover:text-foreground" aria-label="Yes, it helped"><ThumbsUp className="size-3" /></button>
    <button type="button" onClick={() => void say(false)} className="rounded-md p-1 hover:bg-surface hover:text-foreground" aria-label="No, it did not help"><ThumbsDown className="size-3" /></button>
  </span>;
}

/** Copies an answer, so it can go into a message or a note. */
function CopyAnswer({ text }: { text: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }
    catch { toast.error("Could not copy. Select the answer and copy it instead."); }
  };
  return <button type="button" onClick={() => void copy()} className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-surface hover:text-foreground">{copied ? <><Check className="size-3" aria-hidden />Copied</> : <><Copy className="size-3" aria-hidden />Copy answer</>}</button>;
}

function Thinking({ text }: { text: string }) {
  return <p className="flex items-center gap-2 text-muted-foreground" role="status"><span className="flex gap-1" aria-hidden>{[0, 1, 2].map((dot) => <span key={dot} className="size-1.5 animate-bounce rounded-full bg-muted-foreground" style={{ animationDelay: `${dot * 120}ms` }} />)}</span>{text}</p>;
}

/** An answer's source line: "Janus rules · free · from your records". */
export function AnswerSource({ children }: { children: React.ReactNode }) {
  return <p className="mt-2.5 text-[11px] text-muted-foreground">{children}</p>;
}

/** The Model box's plain line, for a chat whose model is set elsewhere. */
export function ModelLine({ children, className }: { children: React.ReactNode; className?: string }) {
  return <p className={cn("flex min-h-8 items-center rounded-md border border-border bg-surface px-2.5 py-1 text-xs font-medium", className)}>{children}</p>;
}

/** A link or button in the side panel's footer. */
export const sidebarLink = "flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground";
