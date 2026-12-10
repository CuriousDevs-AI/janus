"use client";

import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight, ArrowRightLeft, ChartColumn, CalendarPlus, ChartLine, Clock, Cpu, Handshake, KeyRound, PhoneCall, Star, TrendingDown, TriangleAlert, UserRoundX } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { AiPageShell } from "@/components/ai/ai-shell";
import { AnswerSource, AssistantChat, ModelLine, sidebarLink, type ChatTurn, type Suggestion } from "@/components/ai/assistant-chat";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { SetupModelDialog, providerName, usePortfolioApi, type PortfolioModels } from "@/features/portfolio";
import { companyKeyTarget, type CompanyKey } from "@/components/ai/company-key";
import { PrivateChatFooter, RecentQuestions, useSavedChat, type SavedTurn } from "@/components/ai/saved-chat";
import { ActionCard, NeedsChoices } from "@/components/ai/action-card";
import { actionsForIds, savedProposalIds, savedProposals, type ActionNeeds, type ActionOut } from "@/lib/ai/action-state";
import { Markdown } from "@/components/ai/markdown";
import { markdownToPlain } from "@/lib/ai/markdown";
import { ReportView } from "@/components/ai/report-view";
import { isReport, reportTsv, type Report, type ReportAction } from "@/lib/ai/report";

interface AssistantItem { label: string; detail: string; href: string }
/** POST /crm/analytics/assistant (AssistantOut). `proposals` are changes Janus prepared and has not
 * made; `needs` asks which record was meant. A kept answer also carries its proposals' ids. */
interface AssistantAnswer {
  question: string; answer: string; mode: "rules" | "ai"; intent: string | null; items: AssistantItem[]; canAnswer: string[];
  proposals?: ActionOut[]; needs?: ActionNeeds | null; proposalIds?: string[];
  /** The table (and chart) under the answer, worked out by Janus; kept with the answer. */
  report?: Report | null;
  /** "export this", "make a chart": done once when the answer arrives, never after a reload. */
  reportAction?: ReportAction | null;
}
type Turn = { id: string; q: string; a?: AssistantAnswer; pending?: boolean; error?: string };

/** What a salesperson asks most days, in their own words. */
const STARTERS: Suggestion[] = [
  { text: "Which deals are stuck?", icon: TriangleAlert },
  { text: "Aaj kaun se follow-up due hain?", icon: Clock },
  { text: "Who are my top leads?", icon: Star },
  { text: "Which new leads has nobody contacted?", icon: UserRoundX },
  { text: "How much have we won this month?", icon: Handshake },
  { text: "Why are we losing deals?", icon: TrendingDown },
  // Reports: a table and a chart under the answer, to download or copy.
  { text: "Sales by rep this month, compared with last month", icon: ChartColumn },
  { text: "Won value by month this financial year", icon: ChartLine },
  // Asks Janus to do the work: each comes back as a card to approve, nothing changes before that.
  { text: "Add a call task for my newest lead tomorrow 11am", icon: CalendarPlus },
  { text: "Log a call with my newest lead: interested, send quote", icon: PhoneCall },
  { text: "Move my biggest open deal to Negotiation", icon: ArrowRightLeft },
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
    const kept = saved.turns.slice(-20).map((turn) => ({ id: turn.id, q: turn.question, a: fromSaved(turn) }));
    setTurns(() => kept);
    // Kept proposals may have been approved, cancelled or expired since: ask the server how they stand.
    const ids = [...new Set(kept.flatMap((turn) => turn.a.proposalIds ?? []))];
    if (ids.length) void api<ActionOut[]>(`/ai/actions?ids=${ids.slice(0, 100).join(",")}`)
      .then((fresh) => setTurns((current) => current.map((turn) => turn.a?.proposalIds?.length
        ? { ...turn, a: { ...turn.a, proposals: actionsForIds(turn.a.proposalIds, turn.a.proposals ?? [], fresh) } } : turn)))
      .catch(() => { /* the kept copies stay; approving one still asks the server */ });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [saved.turns]);
  /** A card changed (approved, cancelled, failed): keep it in its answer, so it stays after leaving the page. */
  const updateAction = (next: ActionOut) => setTurns((current) => current.map((turn) => turn.a?.proposals?.some((action) => action.id === next.id)
    ? { ...turn, a: { ...turn.a, proposals: turn.a.proposals.map((action) => action.id === next.id ? next : action) } } : turn));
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
    body: turn.a && <AnswerBody answer={turn.a} onAsk={(text) => void ask(text)} onAction={updateAction} busy={turns.some((other) => other.pending)} />,
    copy: turn.a ? [markdownToPlain(turn.a.answer), ...(turn.a.report ? [reportTsv(turn.a.report)] : turn.a.items.map((item) => `${item.label}: ${item.detail}`)),
      ...(turn.a.proposals ?? []).map((action) => `${action.status === "done" ? "Saved" : action.status === "proposed" ? "Proposed, not saved" : "Not saved"}: ${action.summary}`)].join("\n") : undefined,
    feedback: turn.a?.mode === "ai" ? "crm_assistant" : undefined,
  }));

  return (
    <AiPageShell page="assistant" title="Janus Intelligence"
      description="Ask about your leads, deals and follow-ups, or ask Janus to add a task, log a call, add a lead or move a deal, in English or Hinglish. Answers come from your own CRM (your team's, if you manage one); nothing changes until you approve it.">
      <AssistantChat
        name="Janus · CRM & Sales"
        subtitle="Answers from your records · changes only after you approve"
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
  const meta = turn.meta as { mode?: "rules" | "ai"; intent?: string | null; items?: AssistantItem[]; needs?: ActionNeeds | null; report?: unknown };
  const proposalIds = savedProposalIds(turn.meta);
  return {
    question: turn.question, answer: turn.answer, mode: meta.mode ?? "rules", intent: meta.intent ?? "saved", items: meta.items ?? [], canAnswer: [],
    proposals: actionsForIds(proposalIds, savedProposals(turn.meta), []), proposalIds, needs: meta.needs ?? null,
    report: isReport(meta.report) ? meta.report : null,
  };
}

function AnswerBody({ answer, onAsk, onAction, busy }: { answer: AssistantAnswer; onAsk: (text: string) => void; onAction: (next: ActionOut) => void; busy: boolean }) {
  const needs = answer.needs;
  return <>
    <Markdown text={answer.answer} />
    {(answer.proposals ?? []).map((action) => <ActionCard key={action.id} action={action} onChange={onAction} />)}
    {needs && <NeedsChoices needs={needs} onAsk={onAsk} disabled={busy} showQuestion={!answer.answer.includes(needs.question)} />}
    {answer.report && <ReportView report={answer.report} action={answer.reportAction} openInBuilder />}
    {!answer.report && answer.items.length > 0 && <ul className="mt-3 overflow-hidden rounded-lg border border-border bg-surface">{answer.items.map((item, row) => <li key={item.href + item.label} className={row ? "border-t border-border" : ""}>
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
