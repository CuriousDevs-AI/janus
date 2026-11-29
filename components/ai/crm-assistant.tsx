"use client";

import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight, Clock, Cpu, Handshake, KeyRound, Star, TrendingDown, TriangleAlert, UserRoundX } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { AiPageShell } from "@/components/ai/ai-shell";
import { AnswerSource, AssistantChat, ModelLine, sidebarLink, type ChatTurn, type Suggestion } from "@/components/ai/assistant-chat";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { SetupModelDialog, providerName, usePortfolioApi, type PortfolioModels } from "@/features/portfolio";
import { companyKeyTarget, type CompanyKey } from "@/components/ai/company-key";
import { PrivateChatFooter, RecentQuestions, useSavedChat, type SavedTurn } from "@/components/ai/saved-chat";

interface AssistantItem { label: string; detail: string; href: string }
interface AssistantAnswer { question: string; answer: string; mode: "rules" | "ai"; intent: string | null; items: AssistantItem[]; canAnswer: string[] }
type Turn = { id: string; q: string; a?: AssistantAnswer; pending?: boolean; error?: string };

/** What a salesperson asks most days, in their own words. */
const STARTERS: Suggestion[] = [
  { text: "Which deals are stuck?", icon: TriangleAlert },
  { text: "Aaj kaun se follow-up due hain?", icon: Clock },
  { text: "Who are my top leads?", icon: Star },
  { text: "Which new leads has nobody contacted?", icon: UserRoundX },
  { text: "How much have we won this month?", icon: Handshake },
  { text: "Why are we losing deals?", icon: TrendingDown },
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
  const [settingUp, setSettingUp] = React.useState(false);
  const saved = useSavedChat("crm-sales");
  // Coming back: the kept conversation, unless one is already open on this page.
  const hydrated = React.useRef(conversations.has(who));
  React.useEffect(() => {
    if (hydrated.current || !saved.turns) return;
    hydrated.current = true;
    setTurns(() => saved.turns!.slice(-20).map((turn) => ({ id: turn.id, q: turn.question, a: fromSaved(turn) })));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [saved.turns]);
  // Opened from Notifications with a question: ask it once.
  const search = useSearchParams();
  const asked = React.useRef(false);
  React.useEffect(() => {
    const q = search.get("ask");
    if (!q || asked.current) return;
    asked.current = true;
    void ask(q.slice(0, 500));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search]);
  const keys = useApi<CompanyKey[]>(manage ? "/ai/credentials" : null);
  const catalog = usePortfolioApi<PortfolioModels>(manage ? "/portfolio/intelligence/models" : null);
  const key = (keys.data ?? []).find((item) => item.enabled);
  const last = [...turns].reverse().find((turn) => turn.a)?.a;
  // Whether answers are written by AI: the saved key for those who manage it, else the last answer.
  const aiOn = manage ? Boolean(key) : last?.mode === "ai";

  async function ask(text: string) {
    const id = crypto.randomUUID();
    setTurns((current) => [...current, { id, q: text, pending: true }]);
    try {
      const a = await api<AssistantAnswer>("/crm/analytics/assistant", { method: "POST", body: JSON.stringify({ question: text.slice(0, 500) }) });
      setTurns((current) => current.map((turn) => turn.id === id ? { ...turn, a, pending: false } : turn));
      saved.reload();
    } catch (error) {
      setTurns((current) => current.map((turn) => turn.id === id ? { ...turn, error: message(error), pending: false } : turn));
    }
  }

  const chatTurns: ChatTurn[] = turns.map((turn) => ({
    id: turn.id, q: turn.q, pending: turn.pending, error: turn.error,
    body: turn.a && <AnswerBody answer={turn.a} onAsk={(text) => void ask(text)} />,
    copy: turn.a ? [turn.a.answer, ...turn.a.items.map((item) => `${item.label}: ${item.detail}`)].join("\n") : undefined,
    feedback: turn.a?.mode === "ai" ? "crm_assistant" : undefined,
  }));

  return (
    <AiPageShell page="assistant" title="Janus Intelligence"
      description="Ask about your leads, deals and follow-ups in plain words, in English or Hinglish. Answers come from your own CRM (your team's, if you manage one), with the records to open.">
      <AssistantChat
        name="Janus · CRM & Sales"
        subtitle="Your leads, deals and follow-ups · answers only from your records"
        welcome={{ title: "Ask about your sales", text: "Every answer lists the leads and deals behind it, ready to open, and says when the records cannot answer." }}
        suggestions={STARTERS}
        turns={chatTurns}
        onAsk={(text) => void ask(text)}
        onNewChat={() => setTurns(() => [])}
        sidebar={<RecentQuestions turns={saved.turns} onAsk={(text) => void ask(text)} disabled={turns.some((turn) => turn.pending)} />}
        model={<>
          <div className="flex items-center gap-1">
            <ModelLine className="flex-1">{manage && key ? `${providerName[key.provider]} · ${key.model}` : aiOn ? "The company's AI key" : "Janus rules (no AI) · free"}</ModelLine>
            {manage && <button type="button" className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-surface hover:text-foreground" disabled={!catalog.data} onClick={() => setSettingUp(true)} aria-label="Set up a model" title="Set up a model"><Cpu className="size-3.5" /></button>}
          </div>
          {manage && !key && keys.data && <button type="button" disabled={!catalog.data} onClick={() => setSettingUp(true)} className="mt-2 inline-flex items-center gap-1.5 text-[11px] font-medium text-accent hover:underline"><KeyRound className="size-3" />Add the company&apos;s AI key</button>}
          {!manage && !aiOn && <p className="mt-1.5 text-[11px] leading-snug text-muted-foreground">Your admin can add the company&apos;s AI key for written answers.</p>}
        </>}
        sidebarFooter={<>
          <PrivateChatFooter hasSaved={Boolean(saved.turns?.length)} onForget={() => void saved.forget().then((done) => { if (done) setTurns(() => []); })} />
          {manage && <button type="button" className={sidebarLink} disabled={!catalog.data} onClick={() => setSettingUp(true)}><Cpu className="size-3.5 shrink-0" />Manage AI key</button>}
        </>}
        placeholder="Ask about your leads, deals or follow-ups…"
        hint={`Enter to send · ${aiOn ? "written by the company's AI from your records" : "Janus rules · free"}`}
        thinking="Reading your CRM…"
        below={settingUp && catalog.data && <SetupModelDialog models={catalog.data} target={companyKeyTarget(keys.data ?? [])} onClose={() => setSettingUp(false)} onSaved={() => { setSettingUp(false); keys.reload(); }} />}
      />
    </AiPageShell>
  );
}

/** A kept answer, drawn as it was given. */
function fromSaved(turn: SavedTurn): AssistantAnswer {
  const meta = turn.meta as { mode?: "rules" | "ai"; intent?: string | null; items?: AssistantItem[] };
  return { question: turn.question, answer: turn.answer, mode: meta.mode ?? "rules", intent: meta.intent ?? "saved", items: meta.items ?? [], canAnswer: [] };
}

function AnswerBody({ answer, onAsk }: { answer: AssistantAnswer; onAsk: (text: string) => void }) {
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
    <AnswerSource>{answer.mode === "ai" ? "Written by the company's AI · from your records" : "Janus rules · free · from your records"}</AnswerSource>
  </>;
}
