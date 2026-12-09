"use client";

import * as React from "react";
import Link from "next/link";
import { AlertTriangle, BookOpen, Building2, Cpu, FileCheck2, FileText, History, Landmark, Lock, Paperclip, Scale, Trash2, TrendingDown, TriangleAlert, X } from "lucide-react";
import { PrivateChatFooter, RecentQuestions, useSavedChat } from "@/components/ai/saved-chat";
import { AssistantChat, AnswerSource, sidebarLink, type ChatTurn, type Suggestion } from "@/components/ai/assistant-chat";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { toast } from "sonner";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useSession } from "@/components/auth/session-provider";
import { APIError, api, message } from "@/lib/api/client";
import { Markdown } from "@/components/ai/markdown";
import { markdownToPlain } from "@/lib/ai/markdown";
import { ReportView } from "@/components/ai/report-view";
import { NO_REPORT_TEXT, actedText, isReport, keepable, reportActionIn, reportTsv, type Report, type ReportAction } from "@/lib/ai/report";
import { answerFromKnowledge, answerLive, type Answer } from "@/features/portfolio/lib/answer";
import { isAdviceQuestion, type AdvisorOut } from "@/features/portfolio/lib/advisor";
import { PreviewRole } from "@/features/portfolio/lib/companies";
import { usePortfolioApi } from "@/features/portfolio/lib/use-portfolio-api";
import { KnowledgeCard, knowledgeChanged } from "@/features/portfolio/components/intelligence-setup";
import { SetupModelDialog } from "@/features/portfolio/components/ai-setup";
import type { PortfolioAsked, PortfolioCompany, PortfolioKnowledgeItem, PortfolioModels, PortfolioPeriod, PortfolioSource } from "@/features/portfolio/types";

const suggestions: [string, string, React.ComponentType<{ className?: string }>][] = [
  ["Which company needs immediate attention?", "Needs attention", TriangleAlert],
  ["Which company is performing worst this month, and why?", "Worst performer", TrendingDown],
  ["Compare profit across companies", "Compare profit", Scale],
  ["What are the biggest financial risks?", "Financial risks", Landmark],
  ["Who is my biggest customer?", "Biggest customer", Building2],
  ["Any GST or TDS due?", "GST / TDS due", FileCheck2],
];
/** The first questions for one business on its own: what an owner asks most days. */
const ownSuggestions: [string, string, React.ComponentType<{ className?: string }>][] = [
  ["What needs my attention?", "Needs attention", TriangleAlert],
  ["How can I improve the business?", "Improve business", CuriousdevsLogo],
  ["How is my sales team doing?", "Sales team", Building2],
  ["What is our conversion this month?", "Conversion", TrendingDown],
  ["How much profit did we make?", "Profit", Scale],
  ["Any GST or TDS due?", "GST / TDS due", FileCheck2],
];
/** Questions about one company that Janus rules can answer when the company is named. */
const about = (name: string): string[] => [
  `What needs attention at ${name}?`,
  `Why did ${name}'s sales change?`,
  `How much profit did ${name} make?`,
  `What is owed to ${name}?`,
  `Any GST or TDS due at ${name}?`,
];

const RULES = "rules";
const rulesOnly: PortfolioModels = { options: [{ id: RULES, label: "Janus rules (no AI)", provider: null, company: null, free: true, note: "Fixed answers from the figures on the page. Free, and works with no model." }], companies: [], free: [], portfolioKeys: [], canAddKeys: false };

/** A department's chat (HR, Finance…): its name, the questions it starts with, and the figures a
 * model should lead with. */
export type DepartmentChat = { name: string; topic?: "sales" | "people" | "finance" | "stock" | "support" | "projects"; questions: [string, React.ComponentType<{ className?: string }>][]; placeholder: string };

/** One turn: Janus rules answer on the page; a model answers on the server with the facts it cited.
 * `busy`: the model was busy or failed, so Janus rules answered instead, and the turn says so. */
type Turn = { id: string; q: string; rules?: Answer; ai?: PortfolioAsked; pending?: boolean; error?: string; savedModel?: string; busy?: boolean; report?: Report | null; action?: ReportAction | null };

/** The provider could not answer just now (limits, load, a failed call): Janus rules answer
 * instead. A wrong key or model, or Janus's own limits, still show as errors to fix. */
const PROVIDER_BUSY = new Set(["ai_rate_limited", "ai_busy", "ai_timeout", "ai_unreachable", "ai_empty_response", "ai_invalid_response", "ai_provider_error"]);

/** This page load's conversation, per person, so moving to another Portfolio page and back keeps it. */
const conversations = new Map<string, Turn[]>();
/** Conversations started afresh with "New chat": earlier saved answers stay saved, but out of view. */
const freshThreads = new Set<string>();
/** The model each person last answered with, kept in this browser so a reload or another tab keeps it. */
const modelKey = (who: string) => `janus.ai-model.${who}`;
function readModel(who: string) { try { return window.localStorage.getItem(modelKey(who)); } catch { return null; } }
function writeModel(who: string, id: string) { try { window.localStorage.setItem(modelKey(who), id); } catch { /* storage blocked: kept for this page only */ } }
/** A pick made in another tab shows here too. */
function onStorage(change: () => void) { window.addEventListener("storage", change); return () => window.removeEventListener("storage", change); }

/**
 * Janus answers questions from the Portfolio's figures and what it was told. Given one `company`
 * (Business Management), it answers about that company alone, and a model reads only its records.
 */
export function Intelligence({ list: all, period, company, department, offset, workspace }: { list: PortfolioCompany[]; period?: PortfolioPeriod; company?: PortfolioCompany; department?: DepartmentChat; offset?: number; workspace?: string }) {
  const list = company ? [company] : all;
  const previewRole = React.useContext(PreviewRole);
  const who = useSession().user.id;
  const models = usePortfolioApi<PortfolioModels>(previewRole ? null : "/portfolio/intelligence/models");
  const history = usePortfolioApi<PortfolioAsked[]>(previewRole ? null : "/portfolio/intelligence/history");
  const available = models.data ?? rulesOnly;
  // Janus rules answer from the records first, then from the facts and documents the owner approved.
  const knowledge = usePortfolioApi<PortfolioKnowledgeItem[]>(previewRole ? null : "/portfolio/knowledge");
  const reloadKnowledge = knowledge.reload;
  React.useEffect(() => { window.addEventListener(knowledgeChanged, reloadKnowledge); return () => window.removeEventListener(knowledgeChanged, reloadKnowledge); }, [reloadKnowledge]);
  // The person's own pick, kept per person; null until they pick one.
  // The server draws no pick (null), the browser then reads the saved one, so both draw the same first.
  const savedPick = React.useSyncExternalStore(onStorage, () => readModel(who), () => null);
  const [pickedNow, setPickedNow] = React.useState<string | null>(null);
  const chosen = pickedNow ?? savedPick;
  const setChosen = (id: string) => { setPickedNow(id); writeModel(who, id); };
  // With no pick of their own, a business's chat answers with that company's saved key, not rules.
  const companyKey = company ? available.options.find((option) => option.id.startsWith(`${company.id}:`))?.id : undefined;
  // A pick whose model has since gone falls back to the default too (once the list has loaded).
  const picked = chosen && (!models.data || available.options.some((option) => option.id === chosen)) ? chosen : companyKey ?? RULES;
  const model = available.options.find((option) => option.id === picked) ?? available.options[0];
  // Each department keeps its own conversation, apart from Janus Intelligence's, and a business's
  // chat is apart from the Portfolio's.
  const thread = `${who}:${workspace ?? ""}:${department?.name ?? ""}`;
  const [turns, setTurnsState] = React.useState<Turn[]>(() => conversations.get(thread) ?? []);
  const setTurns = (change: (current: Turn[]) => Turn[]) => setTurnsState((current) => { const next = change(current); conversations.set(thread, next); return next; });
  // A business's chat and a department's are kept on the server for the asker alone, like the CRM
  // chat, so a reload brings them back (the Portfolio's own history keeps model answers the same way).
  const saved = Boolean(workspace) && !previewRole;
  const store = useSavedChat(saved ? workspace! : null);
  const hydrated = React.useRef(conversations.has(thread));
  React.useEffect(() => {
    if (hydrated.current || !store.turns) return;
    hydrated.current = true;
    setTurns(() => store.turns!.slice(-20).map((turn) => ({ id: turn.id, q: turn.question, rules: { text: turn.answer, rows: (turn.meta.rows as [string, string][] | undefined) ?? undefined }, savedModel: typeof turn.meta.model === "string" ? turn.meta.model : undefined, report: isReport(turn.meta.report) ? turn.meta.report : null })));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store.turns]);
  const [files, setFiles] = React.useState<{ name: string; text: string }[]>([]);
  const fileRef = React.useRef<HTMLInputElement>(null);
  const [cleared, setCleared] = React.useState(false);
  const [fresh, setFresh] = React.useState(() => freshThreads.has(thread));
  const [panel, setPanel] = React.useState<"knowledge" | null>(null);
  const [settingUp, setSettingUp] = React.useState(false);
  const [focus, setFocus] = React.useState<string | null>(null);
  const focused = company ?? list.find((item) => item.id === focus);
  const tries: [string, string][] = department ? department.questions.map(([text]) => [text, text.length > 25 ? text.slice(0, 22) + "…" : text]) : company ? ownSuggestions.map(([text, short]) => [text, short]) : focused ? about(focused.name).map((text) => [text, text.length > 25 ? text.slice(0, 22) + "…" : text]) : suggestions.map(([text, short]) => [text, short]);
  // Saved questions are the whole business's; a department chat starts from its own.
  // An answer asked on this page is also in the saved history once it is reloaded: show it once.
  const asked = new Set(turns.map((turn) => turn.ai?.id).filter(Boolean));
  const earlier = cleared || fresh || department || saved ? [] : (history.data ?? []).filter((item) => !asked.has(item.id));
  const preview = Boolean(previewRole);
  const shown: Turn[] = [...earlier.map((item) => ({ id: item.id, q: item.question, ai: item })), ...turns];
  const busy = turns.some((turn) => turn.pending);


  const pickFile = (event: React.ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files;
    if (!picked) return;
    for (const file of Array.from(picked)) {
      if (file.size > 50_000) { toast.error(`${file.name} is too large. Keep files under 50 KB.`); continue; }
      const isText = /\.(txt|csv|md|json|log|tsv)$/i.test(file.name) || file.type.startsWith("text/");
      if (!isText) { toast.error(`${file.name}: only text files (.txt, .csv, .md) are supported for now.`); continue; }
      const reader = new FileReader();
      reader.onload = () => { if (typeof reader.result === "string") setFiles((prev) => [...prev, { name: file.name, text: reader.result as string }]); };
      reader.readAsText(file);
    }
    event.target.value = "";
  };

  const ask = async (text: string) => {
    const clean = text.trim();
    if (!clean || busy) return;
    const attached = files;
    setFiles([]);
    // Route by `picked` (the person's choice, or the company's key), not `model.id`, which falls
    // back to RULES while the models API is still loading.
    const turnId = crypto.randomUUID();
    const useRules = picked === RULES;
    /** Janus rules' answer: Advisor's findings for "how can I improve", else the page's figures. */
    const fromRules = async (): Promise<Answer> => {
      if (company && isAdviceQuestion(clean)) {
        const advice = await api<AdvisorOut>("/business/advisor");
        const top = advice.findings.slice(0, 3);
        return top.length
          ? { text: `${top.length === 1 ? "One thing" : `${top.length} things`} would help ${advice.company} most now, most serious first. Open Advisor to add them to your plan; I check each against your figures.`, rows: top.map((item): [string, string] => [item.title, `${item.sees} This week: ${item.action}`]) }
          : { text: `Nothing in ${advice.company}'s figures needs fixing right now. Keep the records current and I will say when something does.` };
      }
      const fromRecords = answerLive(clean, list, period);
      const mine = (knowledge.data ?? []).filter((item) => list.some((entry) => entry.id === item.companyId));
      return fromRecords.matched === false ? answerFromKnowledge(clean, mine, fromRecords) : fromRecords;
    };
    /** A report question: its table, worked out by Janus on the server (top customers, collected
     * and owed by month, sales by workspace, the CRM's reports); null when it asks for none. */
    const fromReports = async (): Promise<{ text: string; report: Report | null } | null> => {
      if (previewRole) return null;
      try {
        const asked = await api<{ text: string | null; report: Report | null }>("/portfolio/intelligence/report", { method: "POST", body: JSON.stringify({ question: clean.slice(0, 2000), period: period?.key ?? "month", ...(company ? { companyId: company.id } : {}) }) });
        return asked.text || asked.report ? { text: asked.text ?? "", report: asked.report } : null;
      } catch { return null; /* the page's own answer still comes */ }
    };
    const kept = (report: Report | null | undefined) => report ? { report: keepable(report) } : {};
    setTurns((current) => [...current, { id: turnId, q: clean, pending: true }]);
    const settle = (done: Partial<Turn>) => setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, ...done, pending: false } : turn));
    // "Export this", "make a chart", "as Excel": a report asked for with it, or the last one shown,
    // with no model call.
    const action = reportActionIn(clean);
    if (action) {
      const found = await fromReports();
      const last = found?.report ?? [...turns].reverse().map((turn) => turn.report ?? turn.ai?.report ?? null).find(Boolean) ?? null;
      const text = found?.report ? found.text : last ? actedText(last, action) : NO_REPORT_TEXT;
      settle({ rules: { text }, report: last, action: last ? action : null });
      void store.keep(clean, text, kept(last));
      return;
    }
    if (useRules) {
      try {
        const found = await fromReports();
        const rules = found ? { text: found.text } : await fromRules();
        settle({ rules, report: found?.report ?? null });
        void store.keep(clean, rules.text, { rows: "rows" in rules ? rules.rows ?? [] : [], ...kept(found?.report) });
      } catch (error) {
        settle({ error: message(error) });
      }
      return;
    }
    try {
      const modelId = picked;
      const withFiles = attached.length ? `${attached.map((f) => `[File: ${f.name}]\n${f.text}`).join("\n\n")}\n\n${clean}` : clean;
      const question = withFiles.slice(0, 2000);
      const answer = await api<PortfolioAsked>("/portfolio/intelligence/ask", { method: "POST", body: JSON.stringify({ question, model: modelId, period: period?.key ?? "month", ...(company ? { companyId: company.id } : {}), ...(department?.topic ? { topic: department.topic } : {}) }) });
      settle({ ai: answer, report: answer.report ?? null });
      void store.keep(clean, answer.answer, { model: answer.model, ...kept(answer.report) });
    } catch (error) {
      if (!(error instanceof APIError && PROVIDER_BUSY.has(error.code))) { settle({ error: message(error) }); return; }
      // The AI could not answer just now: Janus rules answer, and the turn says why.
      try {
        const rules = await fromRules();
        settle({ rules, busy: true });
        void store.keep(clean, rules.text, { rows: rules.rows ?? [] });
      } catch {
        settle({ error: message(error) });
      }
    }
  };

  const forget = async () => {
    try { await api("/portfolio/intelligence/history", { method: "DELETE" }); setCleared(true); setTurns((current) => current.filter((turn) => !turn.ai)); toast.success("Janus no longer remembers your earlier questions."); }
    catch (error) { toast.error(message(error)); }
  };

  const chatTurns: ChatTurn[] = shown.map((turn) => ({
    id: turn.id, q: turn.q, pending: turn.pending, error: turn.error,
    body: turn.rules ? <RulesAnswer answer={turn.rules} model={turn.savedModel} busy={turn.busy} report={turn.report} action={turn.action} /> : turn.ai ? <ModelAnswer answer={turn.ai} /> : undefined,
    feedback: turn.ai ? "portfolio_question" : undefined,
    copy: turn.ai ? [markdownToPlain(turn.ai.answer), ...(turn.ai.report ? [reportTsv(turn.ai.report)] : [])].join("\n") : turn.rules ? [markdownToPlain(turn.rules.text), ...(turn.rules.rows ?? []).map(([label, value]) => `${label.replace(/^↳\s*/, "")}: ${value}`), ...(turn.report ? [reportTsv(turn.report)] : [])].join("\n") : undefined,
  }));
  const offered: Suggestion[] = department ? department.questions.map(([text, icon]) => ({ text, icon }))
    : company ? ownSuggestions.map(([text, , icon]) => ({ text, icon }))
    : focused ? tries.map(([text]) => ({ text })) : suggestions.map(([text, , icon]) => ({ text, icon }));

  return <AssistantChat
    offset={offset}
    name={department ? `Janus · ${department.name}` : "Janus"}
    subtitle={`${company ? company.name : `Across ${list.length} ${list.length === 1 ? "company" : "companies"}`}${period ? ` · ${period.label}` : ""} · answers only from your figures`}
    welcome={{
      title: department && company ? `Ask about ${department.name} at ${company.name}` : company ? `Ask about ${company.name}` : list.length === 1 ? `Ask about ${list[0].name}` : `Ask about all ${list.length} companies`,
      text: company ? "Every answer gives the figure behind it, and says when the records cannot answer." : "Every answer names the company and the figure behind it, and says when the records cannot answer.",
    }}
    suggestions={offered}
    turns={chatTurns}
    onAsk={(text) => void ask(text)}
    onNewChat={() => { setTurns(() => []); freshThreads.add(thread); setFresh(true); }}
    model={<div className="flex items-center gap-1">
      <Select value={model.id} onValueChange={setChosen} disabled={preview}>
        <SelectTrigger aria-label="Answer with" className="h-8 flex-1 rounded-md border-border bg-surface text-xs font-medium"><SelectValue /></SelectTrigger>
        <SelectContent>{available.options.map((option) => <SelectItem key={option.id} value={option.id}>{option.label}{option.company ? ` · ${option.company}` : ""}{option.free ? " · free" : ""}</SelectItem>)}</SelectContent>
      </Select>
      {!preview && <button type="button" className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-surface hover:text-foreground" disabled={!models.data} onClick={() => setSettingUp(true)} aria-label="Set up a model" title="Set up a model"><Cpu className="size-3.5" /></button>}
    </div>}
    sidebar={<>
      {!company && list.length > 1 && <div>
        <p className="mb-1.5 px-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Ask about</p>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Ask about">
          <button type="button" aria-pressed={!focused} onClick={() => setFocus(null)} className={`rounded-full border px-2.5 py-0.5 text-[11px] transition-colors ${!focused ? "border-accent bg-accent/10 font-medium text-accent" : "border-border text-muted-foreground hover:bg-surface-2"}`}>All</button>
          {list.map((item) => <button key={item.id} type="button" aria-pressed={focus === item.id} onClick={() => setFocus(focus === item.id ? null : item.id)} className={`rounded-full border px-2.5 py-0.5 text-[11px] transition-colors ${focus === item.id ? "border-accent bg-accent/10 font-medium text-accent" : "border-border text-muted-foreground hover:bg-surface-2"}`}>{item.name}</button>)}
        </div>
      </div>}
      {!preview && earlier.length > 0 && <ChatHistory items={earlier} onSelect={(text) => void ask(text)} />}
      {!preview && saved && <RecentQuestions turns={store.turns} onAsk={(text) => void ask(text)} disabled={busy} />}
    </>}
    sidebarFooter={preview ? undefined : <>
      <button type="button" className={sidebarLink} aria-expanded={panel === "knowledge"} onClick={() => setPanel(panel === "knowledge" ? null : "knowledge")}><BookOpen className="size-3.5 shrink-0" />{panel === "knowledge" ? "Hide knowledge" : "Knowledge"}</button>
      {saved ? <PrivateChatFooter hasSaved={Boolean(store.turns?.length)} onForget={() => void store.forget().then((done) => { if (done) setTurns(() => []); })} />
        : <>
          <p className="flex items-start gap-2 px-2.5 py-1.5 text-[11px] leading-snug text-muted-foreground"><Lock className="mt-0.5 size-3 shrink-0" aria-hidden />Only you can see your questions here.</p>
          {(history.data ?? []).length > 0 && !cleared && <button type="button" className={sidebarLink} onClick={forget}><Trash2 className="size-3.5 shrink-0" />Forget history</button>}
        </>}
      {available.options.length > 1 && <Link className={sidebarLink} href="/portfolio?view=ai-keys"><Cpu className="size-3.5 shrink-0" />Manage AI keys</Link>}
    </>}
    placeholder={department ? department.placeholder : company ? "Ask about sales, profit, money owed, customers or filings…" : "Ask about sales, profit, money owed, filings or a company…"}
    hint={`Enter to send · ${model.label}${model.company ? ` (${model.company})` : ""}${model.free ? " · free" : ""}`}
    thinking={company ? `Reading ${company.name}'s records…` : "Reading your companies…"}
    composerTools={<>
      <input ref={fileRef} type="file" accept=".txt,.csv,.md,.json,.log,.tsv" multiple className="hidden" onChange={pickFile} />
      <button type="button" onClick={() => fileRef.current?.click()} className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground" title="Attach a text file (.txt, .csv, .md)" aria-label="Attach a text file"><Paperclip className="size-4" /></button>
    </>}
    attachments={files.length > 0 && <div className="mb-2 flex flex-wrap gap-1.5">{files.map((f, i) => <span key={i} className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-2.5 py-1 text-[12px] text-foreground">
      <FileText className="size-3.5 shrink-0 text-accent" aria-hidden />{f.name}<button type="button" onClick={() => setFiles((prev) => prev.filter((_, j) => j !== i))} className="rounded p-0.5 text-muted-foreground hover:text-foreground" aria-label={`Remove ${f.name}`}><X className="size-3" /></button>
    </span>)}</div>}
    below={<>
      {!preview && panel === "knowledge" && <KnowledgeCard list={list} />}
      {settingUp && models.data && <SetupModelDialog models={models.data} onClose={() => setSettingUp(false)} onSaved={(id) => { setSettingUp(false); setChosen(id); models.reload(); }} />}
    </>}
  />;
}

function Rows({ rows }: { rows: [string, string][] }) {
  return <dl className="mt-3 overflow-hidden rounded-lg border border-border bg-surface">{rows.map(([label, value], row) => <div key={row} className={`grid gap-x-4 gap-y-0.5 px-3 py-2 sm:grid-cols-[minmax(140px,0.35fr)_1fr] ${row ? "border-t border-border" : ""} ${label.startsWith("↳") ? "bg-surface-2/60 pl-6" : ""}`}><dt className="font-medium">{label.replace(/^↳\s*/, "")}</dt><dd className="text-muted-foreground">{value}</dd></div>)}</dl>;
}

/** A Janus rules answer, or a model's answer kept from an earlier visit (`model`: who wrote it).
 * `busy`: the model could not answer just now, so Janus rules did. */
function RulesAnswer({ answer, model, busy, report, action }: { answer: Answer; model?: string; busy?: boolean; report?: Report | null; action?: ReportAction | null }) {
  return <>
    {busy && <p className="mb-2 flex items-center gap-1.5 text-xs text-warning"><AlertTriangle className="size-3.5 shrink-0" aria-hidden />The AI was busy, so this answer comes from Janus rules. Ask again in a minute for a written answer.</p>}
    {model ? <Markdown text={answer.text} /> : <p className="whitespace-pre-line leading-relaxed">{answer.text}</p>}
    {answer.rows && answer.rows.length > 0 && <Rows rows={answer.rows} />}
    {report && <ReportView report={report} action={action} />}
    <AnswerSource>{model ? `${model} · kept from earlier` : `Janus rules · free · ${answer.knowledge ? "quoted from what you told Janus" : "from your records"}`}</AnswerSource>
  </>;
}

const kindWord: Record<PortfolioSource["kind"], string> = { figure: "Portfolio figure", knowledge: "Approved fact", document: "Document" };

function ModelAnswer({ answer }: { answer: PortfolioAsked }) {
  return <>
    <Markdown text={answer.answer} />
    {!answer.grounded && <p className="mt-2 flex items-center gap-1.5 text-xs text-warning"><AlertTriangle className="size-3.5" aria-hidden />This answer cites none of your figures. Check it before relying on it.</p>}
    {answer.sources.length > 0 && <details className="mt-3 rounded-lg border border-border bg-surface px-3 py-2">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">Sources ({answer.sources.length})</summary>
      <ul className="mt-2 flex flex-col gap-1.5">{answer.sources.map((source) => <li key={source.id} className="flex gap-2 text-xs"><span className="shrink-0 rounded border border-border px-1 font-mono">{source.id}</span><span><span className="text-muted-foreground">{kindWord[source.kind]}{source.title ? `, ${source.title}` : ""}: </span>{source.text}</span></li>)}</ul>
    </details>}
    {answer.report && <ReportView report={answer.report} />}
    {answer.suggested.length > 0 && <p className="mt-2 text-xs text-muted-foreground">Janus suggests remembering: {answer.suggested.join("; ")}. It waits for approval on the Knowledge page.</p>}
    <AnswerSource>{answer.model}{answer.costUsd ? ` · about $${Number(answer.costUsd).toFixed(4)}` : ""}</AnswerSource>
  </>;
}

function ChatHistory({ items, onSelect }: { items: PortfolioAsked[]; onSelect: (question: string) => void }) {
  const grouped = React.useMemo(() => {
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const yesterday = today - 86400000;
    const weekAgo = today - 7 * 86400000;
    const groups: { label: string; items: PortfolioAsked[] }[] = [
      { label: "Today", items: [] },
      { label: "Yesterday", items: [] },
      { label: "This week", items: [] },
      { label: "Earlier", items: [] },
    ];
    for (const item of items) {
      const t = new Date(item.createdAt).getTime();
      if (t >= today) groups[0].items.push(item);
      else if (t >= yesterday) groups[1].items.push(item);
      else if (t >= weekAgo) groups[2].items.push(item);
      else groups[3].items.push(item);
    }
    return groups.filter((g) => g.items.length > 0);
  }, [items]);
  if (!grouped.length) return null;
  return <div>
    <p className="mb-1.5 flex items-center gap-1.5 px-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground"><History className="size-3" aria-hidden />Recent</p>
    <nav className="flex flex-col gap-2" aria-label="Chat history">{grouped.map((group) => <div key={group.label}>
      <p className="mb-0.5 px-2 text-[10px] font-medium text-muted-foreground/60">{group.label}</p>
      <ul className="flex flex-col">{group.items.map((item) => <li key={item.id}>
        <button type="button" onClick={() => onSelect(item.question)} className="w-full truncate rounded-lg px-2 py-1.5 text-left text-[12px] text-foreground/80 transition-colors hover:bg-surface-2 hover:text-foreground" title={item.question}>{item.question}</button>
      </li>)}</ul>
    </div>)}</nav>
  </div>;
}
