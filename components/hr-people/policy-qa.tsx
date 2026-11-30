"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { KnowledgeAnswer, KnowledgeSource, KnowledgeSources } from "@/lib/api/knowledge-types";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { loadHrFile, useHrDocumentStore } from "@/lib/stores/hr-document-store";
import { useHrOperationsStore, type HrPolicyQuestion } from "@/lib/stores/hr-operations-store";
import { actorDisplayName, canManageHr } from "@/lib/hr-people-access";
import { answerQuestion, refusePersonal, settingsSource, type Answer } from "@/lib/hr-policy-qa";
import { sourceHref } from "@/components/knowledge/knowledge-ui";
import { HrEmpty, HrField, HrModal, HrPanel, HrStats, HrStatus } from "@/components/hr-people/operations-ui";
import type { HrDemoRole } from "@/lib/types";
import { formatDateTime } from "@/lib/format";
import { TurnOnAiCard } from "@/components/ai/ai-setup";

const suggestions = ["How many sick days do I get?", "Who approves my leave?", "When am I marked late?", "How do I claim a reimbursement?", "What should I do if I lose my laptop?"];
const when = (value: string) => formatDateTime(value, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const HR = "hr-people";

/**
 * One question and what answered it: HR knowledge (the policies, handbook and rules added to
 * Knowledge for HR, and the company-wide), and the live rules in HR Settings (leave days, grace
 * time), which always match what the app enforces.
 */
interface Asked {
  id: string;
  question: string;
  at: string;
  refused?: string;
  knowledge?: KnowledgeAnswer;
  failed?: string;
  settings: Answer;
}

const answered = (item: Asked) => !!item.knowledge?.answer || (item.knowledge?.hits.length ?? 0) > 0 || item.settings.kind === "answer";

export function HrPolicyQaView({ role, actorId }: { role: HrDemoRole; actorId: string }) {
  const { employees } = useHrPeopleStore();
  const { settings, policyQuestions, addPolicyQuestion, replyPolicyQuestion } = useHrOperationsStore();
  const [tab, setTab] = React.useState<"ask" | "mine" | "inbox">("ask");
  const [text, setText] = React.useState("");
  const [asked, setAsked] = React.useState<Asked[]>([]);
  const [busy, setBusy] = React.useState(false);
  const [escalating, setEscalating] = React.useState<Asked | null>(null);
  const manager = canManageHr(role);
  const actor = employees.find((item) => item.id === actorId);
  const actorName = actorDisplayName(actor?.name);
  const knowledge = useApi<KnowledgeSources>(`/knowledge/sources?area=${HR}`);
  const ready = (knowledge.data?.sources ?? []).filter((source) => source.status === "ready");
  const live = React.useMemo(() => settingsSource(settings), [settings]);
  const mine = policyQuestions.filter((item) => item.employeeId === actorId);
  const open = policyQuestions.filter((item) => item.status === "open");
  const gaps = policyQuestions.filter((item) => item.gap);

  async function ask(question: string) {
    const q = question.trim();
    if (q.length < 3 || busy) return;
    const entry: Asked = { id: crypto.randomUUID(), question: q, at: new Date().toISOString(), settings: answerQuestion(q, [live], employees, actorName) };
    const refused = refusePersonal(q, employees, actorName);
    setText("");
    if (refused) { setAsked((current) => [{ ...entry, refused }, ...current]); return; }
    setBusy(true);
    try {
      entry.knowledge = await api<KnowledgeAnswer>("/knowledge/ask", { method: "POST", body: JSON.stringify({ q, area: HR }) });
    } catch (error) {
      entry.failed = message(error);
    } finally {
      setBusy(false);
      setAsked((current) => [entry, ...current]);
    }
  }

  return <div className="space-y-5">
    <HrStats items={[{ label: "HR knowledge searched", value: ready.length, hint: `${ready.reduce((sum, item) => sum + item.passages, 0)} passages, plus HR Settings` }, { label: "My questions to HR", value: mine.length, hint: `${mine.filter((item) => item.status === "open").length} waiting for a reply` }, ...(manager ? [{ label: "Open employee questions", value: open.length, hint: "Waiting for an HR reply" }, { label: "Policy gaps", value: gaps.length, hint: "Questions nothing answered" }] : [])]} />
    <div role="tablist" className="flex gap-1 border-b border-border">{([["ask", "Ask a question"], ["mine", `My questions${mine.length ? ` (${mine.length})` : ""}`], ...(manager ? [["inbox", `Employee questions${open.length ? ` (${open.length})` : ""}`]] : [])] as [typeof tab, string][]).map(([key, label]) => <button key={key} id={`pqa-tab-${key}`} role="tab" aria-selected={tab === key} aria-controls="pqa-panel" tabIndex={tab === key ? 0 : -1} onClick={() => setTab(key)} onKeyDown={(event) => { const keys = ["ask", "mine", ...(manager ? ["inbox"] : [])] as (typeof tab)[]; const at = keys.indexOf(tab); if (event.key === "ArrowRight") setTab(keys[(at + 1) % keys.length]); if (event.key === "ArrowLeft") setTab(keys[(at - 1 + keys.length) % keys.length]); }} className={`px-4 py-2 text-sm ${tab === key ? "border-b-2 border-accent font-medium" : "text-muted-foreground"}`}>{label}</button>)}</div>

    <div id="pqa-panel" role="tabpanel" aria-labelledby={`pqa-tab-${tab}`} className="space-y-5">
    {tab === "ask" && <>
      <HrPanel title="Ask about company policy" description="Answers quote your company's HR knowledge and HR Settings, with sources you can open. In English, Hindi or Hinglish. This is not legal advice.">
        <form className="space-y-3 p-5" onSubmit={(event) => { event.preventDefault(); void ask(text); }}>
          <div className="flex gap-2"><Input aria-label="Your question" value={text} maxLength={500} onChange={(event) => setText(event.target.value)} placeholder="e.g. How many casual leaves do I get?" className="rounded-none" /><Button disabled={text.trim().length < 3 || busy}>{busy ? "Looking…" : "Ask"}</Button></div>
          <div className="flex flex-wrap gap-2">{suggestions.map((item) => <button key={item} type="button" disabled={busy} onClick={() => void ask(item)} className="border border-border px-2.5 py-1 text-xs text-muted-foreground hover:border-accent hover:text-accent">{item}</button>)}</div>
        </form>
      </HrPanel>
      {asked.map((item) => <AnswerCard key={item.id} item={item} onAskHr={() => setEscalating(item)} />)}
      {!asked.length && <HrEmpty>Ask a question above, or pick one of the examples.</HrEmpty>}
      <HrPanel title="What I search" description="HR knowledge and the company-wide knowledge, and the live rules in HR Settings. Personal records such as salary or leave balances are never read here."
        >
        <ul className="divide-y divide-border text-sm">
          {ready.map((source) => <li key={source.id} className="flex items-center justify-between gap-3 px-5 py-2"><Link href={sourceHref(source.id, HR)} className="hover:underline">{source.name}</Link><span className="text-xs text-muted-foreground">{source.area === "company" ? "Company-wide · " : ""}{source.passages} passages</span></li>)}
          <li className="flex items-center justify-between gap-3 px-5 py-2"><span>{live.title}</span><span className="text-xs text-muted-foreground">live · {live.paragraphs.length} rules</span></li>
          {knowledge.error && <li className="px-5 py-2 text-xs text-danger">HR knowledge could not be read: {knowledge.error}</li>}
        </ul>
        {manager && <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-5 py-3">
          <p className="text-xs text-muted-foreground">Add policies, the handbook and rules to HR knowledge; answers use them at once.</p>
          <Button asChild size="sm" variant="outline"><Link href={`/knowledge?workspace=${HR}`}>Manage HR knowledge</Link></Button>
        </div>}
      </HrPanel>
      {manager && <PolicyImport existing={knowledge.data?.sources ?? []} onDone={knowledge.reload} />}
    </>}

    {tab === "mine" && <HrPanel title="My questions to HR" description="Questions you sent to HR and their replies.">{mine.length ? <ul className="divide-y divide-border">{mine.map((item) => <QuestionRow key={item.id} item={item} />)}</ul> : <HrEmpty>You haven&apos;t asked HR anything yet. Use &quot;Ask HR&quot; under an answer.</HrEmpty>}</HrPanel>}

    {tab === "inbox" && manager && <>
      <HrPanel title="Employee questions" description="Reply to questions the policy search couldn't settle.">{policyQuestions.length ? <ul className="divide-y divide-border">{policyQuestions.map((item) => <QuestionRow key={item.id} item={item} name={employees.find((person) => person.id === item.employeeId)?.name} onReply={(reply) => { replyPolicyQuestion(item.id, reply, actorId); toast.success("Reply sent"); }} />)}</ul> : <HrEmpty>No questions yet.</HrEmpty>}</HrPanel>
      {gaps.length > 0 && <HrPanel title="Policy gaps" description="Questions nothing answered. Add the answer to HR knowledge so the next person gets it."><ul className="divide-y divide-border text-sm">{gaps.map((item) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 px-5 py-2"><span>{item.question}<span className="ml-2 text-xs text-muted-foreground">{when(item.createdAt)}</span></span><Link href={`/knowledge?workspace=${HR}`} className="text-xs text-accent hover:underline">Add the answer</Link></li>)}</ul></HrPanel>}
    </>}
    </div>
    {escalating && <AskHrDialog question={escalating.question} onClose={() => setEscalating(null)} onSend={(note) => {
      const shown = escalating.knowledge?.answer ?? (escalating.settings.kind === "answer" ? escalating.settings.lines.map((line) => line.text).join(" ") : null);
      const sources = [...(escalating.knowledge?.sources ?? []).map((source) => source.name), ...(escalating.settings.kind === "answer" ? [live.title] : [])];
      addPolicyQuestion({ id: `pq-${crypto.randomUUID()}`, employeeId: actorId, question: escalating.question, note, answerGiven: shown, sources, gap: !answered(escalating), status: "open", createdAt: new Date().toISOString() });
      toast.success("Sent to HR. You'll see the reply under My questions.");
      setEscalating(null); setTab("mine");
    }} />}
  </div>;
}

/** The answer: the AI's summary citing HR knowledge when the company has an AI key, else the
 * matching passages themselves; and any live rule from HR Settings. Never a guess. */
function AnswerCard({ item, onAskHr }: { item: Asked; onAskHr: () => void }) {
  const k = item.knowledge;
  const hits = k && !k.answer ? k.hits.slice(0, 3) : [];
  const fromSettings = item.settings.kind === "answer" ? item.settings.lines : [];
  const found = answered(item);
  return <article aria-label={`Answer to ${item.question}`} className="border border-border bg-surface">
    <header className="border-b border-border bg-surface-2 px-5 py-3"><p className="text-sm font-medium">{item.question}</p><p className="text-[11px] text-muted-foreground">{when(item.at)}</p></header>
    <div className="space-y-3 px-5 py-4 text-sm">
      {item.refused ? <p>{item.refused}</p> : item.failed ? <p className="text-danger">The policies could not be searched: {item.failed}</p> : <>
        {k?.answer && k.answer !== "This is not in your knowledge yet." && <div className="space-y-2">
          <p className="text-xs text-muted-foreground">From your HR knowledge:</p>
          <p className="whitespace-pre-line">{k.answer}</p>
          {k.sources.length > 0 && <div className="flex flex-wrap gap-2 border-t border-border pt-3">{k.sources.map((source) => <Link key={source.ref} href={source.sourceId ? sourceHref(source.sourceId, HR, source.passageId) : "#"} className="border border-border px-2 py-1 text-xs hover:border-accent"><span className="font-semibold text-accent">[{source.ref.slice(1)}]</span> {source.name}{source.where ? ` · ${source.where}` : ""}</Link>)}</div>}
        </div>}
        {k?.reason === "ai_not_configured" && hits.length > 0 && <TurnOnAiCard feature="short answers from your HR policies" compact />}
        {hits.length > 0 && <div className="space-y-2">
          <p className="text-xs text-muted-foreground">{k?.reason === "ai_not_configured" ? "These passages of your HR knowledge match:" : "These passages match:"}</p>
          <ul className="space-y-2">{hits.map((hit) => <li key={hit.passageId} className="border-l-2 border-accent bg-accent-muted px-3 py-2"><p className="line-clamp-4">{hit.text}</p><Link href={sourceHref(hit.sourceId, HR, hit.passageId)} className="mt-1 block text-xs text-accent hover:underline">{hit.sourceName}{hit.where ? ` · ${hit.where}` : ""}</Link></li>)}</ul>
        </div>}
        {fromSettings.length > 0 && <div className="space-y-1.5">
          <p className="text-xs text-muted-foreground">From HR Settings (what the app applies):</p>
          <ul className="space-y-1.5">{fromSettings.map((line, index) => <li key={index} className="flex gap-2"><span className="mt-1.5 size-1.5 shrink-0 bg-accent" aria-hidden />{line.text}</li>)}</ul>
        </div>}
        {!found && <div className="space-y-1"><p>Nothing in your company&apos;s HR knowledge answers this yet.</p><p className="text-xs text-muted-foreground">I won&apos;t guess. HR can answer it and add it to HR knowledge.</p></div>}
      </>}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3"><p className="text-[11px] text-muted-foreground">Answers quote the policy. Check the source before relying on them.</p><Button size="sm" variant={found ? "outline" : "default"} onClick={onAskHr}>{found ? "Not what you need? Ask HR" : "Ask HR"}</Button></div>
    </div>
  </article>;
}

/** HR policies written or uploaded in the Document Center that are not in HR knowledge yet:
 * add them once, and "Ask about policy" (and the HR assistant) answer from them. */
function PolicyImport({ existing, onDone }: { existing: KnowledgeSource[]; onDone: () => void }) {
  const { policies, extras } = useHrDocumentStore();
  const [busy, setBusy] = React.useState(false);
  const known = new Set(existing.map((source) => source.name.trim().toLowerCase()));
  const missing = policies.filter((policy) => policy.status !== "archived" && !known.has(policy.name.trim().toLowerCase()) && (policy.body.trim() || extras[policy.id]?.fileKey));
  if (!missing.length) return null;
  async function add() {
    setBusy(true);
    let added = 0;
    const failed: string[] = [];
    for (const policy of missing) {
      try {
        const extra = extras[policy.id];
        if (extra?.fileKey) {
          const blob = await loadHrFile(extra.fileKey);
          if (!blob) throw new Error("file missing");
          const form = new FormData();
          form.append("file", new File([blob], extra.fileName ?? `${policy.name}.pdf`, { type: extra.mime ?? blob.type }));
          form.append("name", policy.name);
          form.append("area", HR);
          await api("/knowledge/sources/file", { method: "POST", body: form });
        } else {
          await api("/knowledge/sources/text", { method: "POST", body: JSON.stringify({ name: policy.name, body: policy.body, area: HR }) });
        }
        added += 1;
      } catch (error) {
        failed.push(`${policy.name} (${message(error)})`);
      }
    }
    setBusy(false);
    onDone();
    if (added) toast.success(`Added ${added} ${added === 1 ? "policy" : "policies"} to HR knowledge.`);
    if (failed.length) toast.error(`Not added: ${failed.join(", ")}`);
  }
  return <HrPanel title="Policies not in HR knowledge yet" description="These are in the Document Center but answers cannot use them until they are added.">
    <ul className="divide-y divide-border text-sm">{missing.map((policy) => <li key={policy.id} className="flex items-center justify-between gap-3 px-5 py-2"><span>{policy.name}</span><span className="text-xs text-muted-foreground">v{policy.version}{extras[policy.id]?.fileKey ? " · file" : ""}</span></li>)}</ul>
    <div className="flex justify-end border-t border-border px-5 py-3"><Button size="sm" disabled={busy} onClick={() => void add()}>{busy ? "Adding…" : `Add ${missing.length} to HR knowledge`}</Button></div>
  </HrPanel>;
}

function QuestionRow({ item, name, onReply }: { item: HrPolicyQuestion; name?: string; onReply?: (reply: string) => void }) {
  const [reply, setReply] = React.useState("");
  return <li className="space-y-2 px-5 py-3 text-sm">
    <div className="flex flex-wrap items-start justify-between gap-2"><div><p className="font-medium">{item.question}</p><p className="text-xs text-muted-foreground">{name ? `${name} · ` : ""}{when(item.createdAt)}{item.gap ? " · nothing answered this" : ""}</p></div>{item.status === "open" ? <HrStatus status="pending" /> : <span className="border border-success/30 bg-success-muted px-2 py-0.5 text-xs text-success">Answered</span>}</div>
    {item.note && <p className="text-xs text-muted-foreground">Note: {item.note}</p>}
    {item.answerGiven && <p className="border border-border bg-surface-2 px-3 py-2 text-xs"><span className="font-medium">Answer shown:</span> {item.answerGiven}</p>}
    {item.reply ? <p className="border border-success/30 bg-success-muted px-3 py-2 text-xs text-success"><span className="font-medium">HR reply:</span> {item.reply}</p> : onReply ? <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); if (reply.trim().length >= 5) { onReply(reply.trim()); setReply(""); } }}><Textarea aria-label={`Reply to ${item.question}`} rows={2} maxLength={500} value={reply} onChange={(event) => setReply(event.target.value)} className="rounded-none text-sm" placeholder="Write a reply" /><Button disabled={reply.trim().length < 5}>Reply</Button></form> : <p className="text-xs text-muted-foreground">Waiting for HR to reply.</p>}
  </li>;
}

function AskHrDialog({ question, onClose, onSend }: { question: string; onClose: () => void; onSend: (note: string) => void }) {
  const [note, setNote] = React.useState("");
  return <HrModal open onOpenChange={(value) => !value && onClose()} title="Ask HR" description="HR sees your question and the answer you were shown. They'll reply here.">
    <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); onSend(note.trim()); }}>
      <p className="border border-border bg-surface-2 px-3 py-2 text-sm font-medium">{question}</p>
      <HrField label="Anything HR should know? · optional"><Textarea maxLength={400} value={note} onChange={(event) => setNote(event.target.value)} className="rounded-none" placeholder="e.g. My situation is different because…" /></HrField>
      <p className="text-xs text-muted-foreground">Don&apos;t include passwords, bank details or other sensitive numbers.</p>
      <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>Cancel</Button><Button>Send to HR</Button></div>
    </form>
  </HrModal>;
}
