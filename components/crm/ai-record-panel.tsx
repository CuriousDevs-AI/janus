"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  CalendarPlus, Copy, Loader2, Mail, MessageCircle, MessageSquareText, RotateCw, Send, Sparkles,
  TriangleAlert,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { can } from "@/lib/permissions";
import { formatDateTime } from "@/lib/utils";
import type { ActionNeeds, ActionOut } from "@/lib/ai/action-state";
import { useSession } from "@/components/auth/session-provider";
import { ActionCard, NeedsChoices } from "@/components/ai/action-card";
import { Markdown } from "@/components/ai/markdown";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

/**
 * Janus Intelligence on one lead, deal or customer (/v1/crm/ai/records/…): a brief with risk
 * flags, the next step (one click makes it a task proposal), a WhatsApp or email draft to copy,
 * and a question box with this record pinned. Nothing here changes the record or messages the
 * customer: a task or a logged message is a card the person approves.
 *
 * The brief from Janus rules shows at once. On a record's own page the AI brief is then written
 * on its own (once, and kept until the record changes); in a drawer, where people flick through
 * many records, it waits for "Write with AI" so a quick look costs no model call.
 */

type RecordKind = "lead" | "deal" | "customer";
type Fallback = "rate_limited" | "provider_error" | "budget" | "unreadable";

interface Line { text: string; refs: string[] }
interface Risk { code: string; text: string; severity: "high" | "medium" }
interface NextStep { text: string; taskKind: "call" | "meeting" | "task" | "whatsapp" | "email" | null; taskTitle: string | null; dueAt: string | null; refs: string[] }
interface Source { ref: string; kind: string; label: string; at: string | null; href: string }
interface ContactInfo { id: string; name: string; hasPhone: boolean; email: string | null; doNotContact: boolean; whatsappOptIn: boolean; emailOptIn: boolean }
interface Brief {
  kind: RecordKind; id: string; title: string; href: string;
  mode: "rules" | "ai"; aiAvailable: boolean; cached: boolean; fallback: Fallback | null; notice: string | null;
  open: boolean; summary: Line[]; risks: Risk[]; nextStep: NextStep | null; sources: Source[];
  contact: ContactInfo; canPropose: boolean; generatedAt: string;
}
interface Draft {
  channel: "whatsapp" | "email"; language: "en" | "hinglish"; mode: "rules" | "ai"; fallback: Fallback | null;
  notice: string | null; subject: string | null; text: string; warnings: string[]; contact: ContactInfo;
}
interface Answer {
  question: string; answer: string; mode: "rules" | "ai"; fallback: Fallback | null;
  items: { label: string; detail: string; href: string }[]; proposals: ActionOut[]; needs: ActionNeeds | null;
}

const NOUN: Record<RecordKind, string> = { lead: "lead", deal: "deal", customer: "customer" };

export function AIRecordPanel(props: {
  kind: RecordKind;
  id: string;
  /** "page" writes the AI brief by itself; "drawer" waits for "Write with AI". */
  variant?: "page" | "drawer";
  className?: string;
}) {
  const session = useSession();
  if (!can(session, "leads:read_own")) return null;
  // A new record starts fresh: its own brief, drafts and answers.
  return <RecordPanel key={`${props.kind}-${props.id}`} {...props} />;
}

function RecordPanel({ kind, id, variant = "page", className }: {
  kind: RecordKind; id: string; variant?: "page" | "drawer"; className?: string;
}) {
  const base = `/crm/ai/records/${kind}/${encodeURIComponent(id)}`;
  const [brief, setBrief] = React.useState<Brief | null>(null);
  const [state, setState] = React.useState<"loading" | "ready" | "hidden" | "error">("loading");
  const [writing, setWriting] = React.useState(false);
  const autoTried = React.useRef(false);

  const writeWithAI = React.useCallback(async () => {
    setWriting(true);
    try {
      setBrief(await api<Brief>(`${base}/brief`, { method: "POST" }));
    } catch (error) {
      toast.error(message(error));
    } finally {
      setWriting(false);
    }
  }, [base]);

  const show = React.useCallback((got: Brief) => {
    setBrief(got);
    setState("ready");
    // On the record's own page, the rules brief shows first and the AI one replaces it.
    if (variant === "page" && !autoTried.current && got.mode === "rules" && got.aiAvailable && !got.fallback) {
      autoTried.current = true;
      void writeWithAI();
    }
  }, [variant, writeWithAI]);
  const failed = React.useCallback((error: unknown) => {
    const status = (error as { status?: number }).status;
    // Not theirs to see (or CRM is off): the panel is simply not there, like the record.
    setState(status === 403 || status === 404 ? "hidden" : "error");
  }, []);
  const load = () => {
    setState("loading");
    api<Brief>(`${base}/brief`).then(show, failed);
  };

  React.useEffect(() => {
    const controller = new AbortController();
    api<Brief>(`${base}/brief`, { signal: controller.signal }).then(show, (error) => {
      if (!controller.signal.aborted) failed(error);
    });
    return () => controller.abort();
  }, [base, show, failed]);

  if (state === "hidden") return null;

  return (
    <section aria-label="Janus Intelligence on this record" className={cn("min-w-0 border border-accent/30 bg-surface text-sm", className)}>
      <header className="flex items-center gap-2 border-b border-border px-3 py-2">
        <Sparkles className="size-4 shrink-0 text-accent" aria-hidden />
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">Janus Intelligence</h2>
        {brief && <Badge variant={brief.mode === "ai" ? "info" : "neutral"} className="text-[10px]">{brief.mode === "ai" ? "AI" : "Rules"}</Badge>}
        <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Refresh the brief" title="Refresh"
          disabled={state === "loading" || writing} onClick={() => { autoTried.current = true; load(); }}>
          <RotateCw className="size-3.5" aria-hidden />
        </Button>
      </header>

      {state === "loading" && <BriefSkeleton />}
      {state === "error" && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-3 text-[13px] text-muted-foreground">
          Could not load the brief.
          <Button size="sm" variant="secondary" onClick={load}>Try again</Button>
        </div>
      )}
      {state === "ready" && brief && (
        <>
          <BriefBody brief={brief} writing={writing} onWrite={() => void writeWithAI()} onChanged={() => { api<Brief>(`${base}/brief`).then(show, () => undefined); }} base={base} />
          <Drafts base={base} brief={brief} />
          <Ask base={base} noun={NOUN[kind]} />
        </>
      )}
    </section>
  );
}

function BriefSkeleton() {
  return (
    <div className="flex flex-col gap-2 px-3 py-3" aria-busy="true" aria-label="Loading the brief">
      <div className="flex gap-1.5"><Skeleton className="h-5 w-24 rounded-none" /><Skeleton className="h-5 w-20 rounded-none" /></div>
      <Skeleton className="h-3.5 w-full rounded-none" />
      <Skeleton className="h-3.5 w-11/12 rounded-none" />
      <Skeleton className="h-3.5 w-4/5 rounded-none" />
      <Skeleton className="mt-1 h-14 w-full rounded-none" />
    </div>
  );
}

function Refs({ refs, sources }: { refs: string[]; sources: Source[] }) {
  if (!refs.length) return null;
  return <>{refs.map((ref) => {
    const n = sources.findIndex((s) => s.ref === ref);
    if (n < 0) return null;
    const source = sources[n];
    return <a key={ref} href={`#ai-src-${source.ref}`} title={source.label}
      className="ml-0.5 inline-block border border-border px-1 align-[1px] text-[10px] leading-4 text-muted-foreground hover:border-accent/40 hover:text-accent">{n + 1}</a>;
  })}</>;
}

function BriefBody({ brief, writing, onWrite, onChanged, base }: {
  brief: Brief; writing: boolean; onWrite: () => void; onChanged: () => void; base: string;
}) {
  const [proposal, setProposal] = React.useState<ActionOut | null>(null);
  const [proposing, setProposing] = React.useState(false);
  const step = brief.nextStep;
  const cited = new Set([...brief.summary.flatMap((l) => l.refs), ...(step?.refs ?? [])]);
  const shown = brief.sources.filter((s) => cited.has(s.ref));
  const offerTask = Boolean(step?.taskKind && step.taskTitle && step.dueAt && brief.canPropose && !brief.contact.doNotContact);

  async function createTask() {
    if (!step?.taskKind || !step.taskTitle || !step.dueAt) return;
    setProposing(true);
    try {
      setProposal(await api<ActionOut>(`${base}/task`, {
        method: "POST",
        body: JSON.stringify({ kind: step.taskKind, title: step.taskTitle, dueAt: step.dueAt }),
      }));
    } catch (error) {
      toast.error(message(error));
    } finally {
      setProposing(false);
    }
  }

  return (
    <div className="flex flex-col gap-3 px-3 py-3">
      {brief.risks.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Risks">
          {brief.risks.map((risk) => (
            <li key={risk.code + risk.text}>
              <Badge variant={risk.severity === "high" ? "danger" : "warning"} className="gap-1 text-[11px]">
                <TriangleAlert className="size-3" aria-hidden />{risk.text}
              </Badge>
            </li>
          ))}
        </ul>
      )}

      <ul className={cn("flex flex-col gap-1.5 text-[13px] leading-relaxed", writing && "opacity-60")}>
        {brief.summary.map((line, index) => (
          <li key={index} className="flex gap-1.5">
            <span className="mt-2 size-1 shrink-0 bg-muted-foreground" aria-hidden />
            <span className="min-w-0 break-words">{line.text}<Refs refs={line.refs} sources={shown} /></span>
          </li>
        ))}
      </ul>

      {step && (
        <div className="border border-border bg-surface-2/40 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Next step</p>
          <p className="mt-0.5 text-[13px] leading-snug">{step.text}<Refs refs={step.refs} sources={shown} /></p>
          {offerTask && !proposal && (
            <Button size="sm" variant="secondary" className="mt-2 gap-1.5" disabled={proposing} onClick={() => void createTask()}>
              {proposing ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <CalendarPlus className="size-3.5" aria-hidden />}
              Create this task
            </Button>
          )}
          {proposal && <ActionCard action={proposal} onChange={(next) => { setProposal(next); if (next.status === "done") onChanged(); }} />}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground" aria-live="polite">
        {writing ? <span className="inline-flex items-center gap-1"><Loader2 className="size-3 animate-spin" aria-hidden />Writing with AI…</span>
          : <span>{brief.notice ?? (brief.cached ? `Written by AI · kept since the record last changed` : "Written by AI from this record. Check before relying on it.")}</span>}
        {!writing && brief.mode === "rules" && brief.aiAvailable && (
          <Button size="sm" variant="ghost" className="h-6 gap-1 px-1.5 text-[11px]" onClick={onWrite}>
            <Sparkles className="size-3" aria-hidden />{brief.fallback ? "Try AI again" : "Write with AI"}
          </Button>
        )}
      </div>

      {shown.length > 0 && (
        <details className="text-[12px]">
          <summary className="cursor-pointer text-muted-foreground hover:text-foreground">Sources ({shown.length})</summary>
          <ol className="mt-1.5 flex flex-col gap-1">
            {shown.map((source) => {
              const n = brief.sources.filter((s) => cited.has(s.ref)).indexOf(source) + 1;
              return (
                <li key={source.ref} id={`ai-src-${source.ref}`} className="flex gap-1.5">
                  <span className="shrink-0 text-muted-foreground">{n}.</span>
                  <Link href={source.href} className="min-w-0 break-words hover:text-accent hover:underline">{source.label}</Link>
                  {source.at && <span className="shrink-0 text-muted-foreground">· {formatDateTime(source.at)}</span>}
                </li>
              );
            })}
          </ol>
        </details>
      )}
    </div>
  );
}

function Drafts({ base, brief }: { base: string; brief: Brief }) {
  const session = useSession();
  const router = useRouter();
  const [language, setLanguage] = React.useState<"auto" | "en" | "hinglish">("auto");
  const [busy, setBusy] = React.useState<"whatsapp" | "email" | null>(null);
  const [draft, setDraft] = React.useState<Draft | null>(null);
  const [text, setText] = React.useState("");
  const [subject, setSubject] = React.useState("");
  const [opening, setOpening] = React.useState(false);
  const [logged, setLogged] = React.useState<ActionOut | null>(null);
  const canWrite = can(session, "leads:write");

  async function make(channel: "whatsapp" | "email") {
    setBusy(channel);
    setLogged(null);
    try {
      const got = await api<Draft>(`${base}/draft`, { method: "POST", body: JSON.stringify({ channel, language }) });
      setDraft(got);
      setText(got.text);
      setSubject(got.subject ?? "");
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(null);
    }
  }

  const full = draft?.channel === "email" && subject ? `Subject: ${subject}\n\n${text}` : text;
  async function copy() {
    try { await navigator.clipboard.writeText(full); toast.success("Copied"); } catch { toast.error("Could not copy. Select the text and copy it."); }
  }
  async function openChat() {
    setOpening(true);
    try {
      try { await navigator.clipboard.writeText(text); } catch { /* still open the chat */ }
      const conversation = await api<{ id: string }>("/whatsapp/conversations", { method: "POST", body: JSON.stringify({ contactId: brief.contact.id }) });
      toast.success("Message copied. Paste it in the chat and send it yourself.");
      router.push(`/inbox?c=${conversation.id}`);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setOpening(false);
    }
  }
  async function logSent() {
    if (!draft) return;
    try {
      setLogged(await api<ActionOut>(`${base}/log`, { method: "POST", body: JSON.stringify({ channel: draft.channel, text: full }) }));
    } catch (error) {
      toast.error(message(error));
    }
  }
  const mailto = draft?.channel === "email" && brief.contact.email
    ? `mailto:${encodeURIComponent(brief.contact.email)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(text)}`
    : null;

  return (
    <div className="flex flex-col gap-2 border-t border-border px-3 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="secondary" className="gap-1.5" disabled={Boolean(busy)} onClick={() => void make("whatsapp")}>
          {busy === "whatsapp" ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <MessageCircle className="size-3.5" aria-hidden />}Draft WhatsApp
        </Button>
        <Button size="sm" variant="secondary" className="gap-1.5" disabled={Boolean(busy)} onClick={() => void make("email")}>
          {busy === "email" ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <Mail className="size-3.5" aria-hidden />}Draft email
        </Button>
        <Select value={language} onValueChange={(v) => setLanguage(v as typeof language)}>
          <SelectTrigger className="h-8 w-auto min-w-[132px] gap-1.5 whitespace-nowrap rounded-none text-xs" aria-label="Draft language"><SelectValue /></SelectTrigger>
          <SelectContent className="rounded-none">
            <SelectItem value="auto">Auto language</SelectItem>
            <SelectItem value="en">English</SelectItem>
            <SelectItem value="hinglish">Hinglish</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {busy && !draft && <div className="flex flex-col gap-1.5" aria-busy="true"><Skeleton className="h-3.5 w-full rounded-none" /><Skeleton className="h-3.5 w-3/4 rounded-none" /></div>}

      {draft && (
        <div className={cn("flex flex-col gap-2", busy && "opacity-60")}>
          {draft.warnings.map((w) => (
            <p key={w} className="flex items-start gap-1.5 text-[12px] text-warning"><TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />{w}</p>
          ))}
          {draft.channel === "email" && (
            <Input value={subject} onChange={(e) => setSubject(e.target.value)} aria-label="Email subject" placeholder="Subject" className="rounded-none" maxLength={150} />
          )}
          <Textarea value={text} onChange={(e) => setText(e.target.value)} aria-label={draft.channel === "email" ? "Email text" : "WhatsApp message"}
            rows={draft.channel === "email" ? 8 : 4} className="rounded-none text-[13px]" />
          <p className="text-[11px] text-muted-foreground">
            {draft.notice ?? ""} {draft.language === "hinglish" ? "Hinglish." : "English."} Janus never sends it for you.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" className="gap-1.5" onClick={() => void copy()} disabled={!text.trim()}><Copy className="size-3.5" aria-hidden />Copy</Button>
            {draft.channel === "whatsapp" && canWrite && brief.contact.hasPhone && (
              <Button size="sm" variant="secondary" className="gap-1.5" disabled={opening || !text.trim()} onClick={() => void openChat()}>
                {opening ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <MessageSquareText className="size-3.5" aria-hidden />}Open in Chats
              </Button>
            )}
            {mailto && <Button size="sm" variant="secondary" className="gap-1.5" asChild><a href={mailto}><Send className="size-3.5" aria-hidden />Open email</a></Button>}
            {brief.canPropose && !logged && (
              <Button size="sm" variant="ghost" className="gap-1.5" disabled={!text.trim()} onClick={() => void logSent()}>Log as sent</Button>
            )}
          </div>
          {logged && <ActionCard action={logged} onChange={setLogged} />}
        </div>
      )}
    </div>
  );
}

function Ask({ base, noun }: { base: string; noun: string }) {
  const [question, setQuestion] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [answer, setAnswer] = React.useState<Answer | null>(null);
  const inputId = React.useId();

  async function ask(text: string) {
    const q = text.trim();
    if (q.length < 2 || busy) return;
    setBusy(true);
    try {
      setAnswer(await api<Answer>(`${base}/ask`, { method: "POST", body: JSON.stringify({ question: q }) }));
      setQuestion("");
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2 border-t border-border px-3 py-3">
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void ask(question); }}>
        <label htmlFor={inputId} className="sr-only">Ask about this {noun}</label>
        <Input id={inputId} value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={500}
          placeholder={`Ask about this ${noun}…`} className="min-w-0 flex-1 rounded-none" disabled={busy} />
        <Button type="submit" size="sm" className="shrink-0 gap-1.5" disabled={busy || question.trim().length < 2}>
          {busy ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <Send className="size-3.5" aria-hidden />}Ask
        </Button>
      </form>
      {busy && <div className="flex flex-col gap-1.5" aria-busy="true"><Skeleton className="h-3.5 w-full rounded-none" /><Skeleton className="h-3.5 w-2/3 rounded-none" /></div>}
      {answer && !busy && (
        <div className="flex flex-col gap-1 text-[13px]" aria-live="polite">
          <p className="text-[11px] text-muted-foreground">“{answer.question}” · {answer.mode === "ai" ? "answered by AI" : "Janus rules"}</p>
          <Markdown text={answer.answer} />
          {answer.items.length > 0 && (
            <ul className="mt-1 flex flex-col gap-0.5 text-[12px]">
              {answer.items.map((item) => <li key={item.href + item.label}><Link href={item.href} className="hover:text-accent hover:underline">{item.label}</Link> <span className="text-muted-foreground">· {item.detail}</span></li>)}
            </ul>
          )}
          {answer.proposals.map((p) => (
            <ActionCard key={p.id} action={p} onChange={(next) => setAnswer((a) => a && { ...a, proposals: a.proposals.map((x) => (x.id === next.id ? next : x)) })} />
          ))}
          {answer.needs && <NeedsChoices needs={answer.needs} onAsk={(text) => void ask(text)} disabled={busy} />}
        </div>
      )}
    </div>
  );
}
