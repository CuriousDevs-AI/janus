"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Loader2, Sparkles } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { AiPageShell } from "@/components/ai/ai-shell";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";

interface AssistantItem { label: string; detail: string; href: string }
interface AssistantAnswer { question: string; answer: string; mode: "rules" | "ai"; intent: string | null; items: AssistantItem[]; canAnswer: string[] }

const STARTERS = ["Which deals are stuck?", "Aaj kaun se follow-up due hain?", "Who are my top leads?", "Which new leads has nobody contacted?", "How much have we won this month?"];

/**
 * Janus Intelligence in CRM & Sales: the salesperson's questions, answered from their own CRM
 * (a rep's own leads and deals, a manager's team's, an owner's everyone's), with the records
 * themselves to open. With the company's AI key, the answer is written from the same records.
 */
export function CrmAssistant() {
  const session = useSession();
  const [question, setQuestion] = React.useState("");
  const [asked, setAsked] = React.useState<(AssistantAnswer & { at: number })[]>([]);
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState("");
  const aiOff = asked.length > 0 && asked[0].mode === "rules";

  async function ask(q: string) {
    const text = q.trim();
    if (text.length < 2 || busy) return;
    setBusy(true);
    setProblem("");
    try {
      const found = await api<AssistantAnswer>("/crm/analytics/assistant", { method: "POST", body: JSON.stringify({ question: text }) });
      setAsked((list) => [{ ...found, at: Date.now() }, ...list]);
      setQuestion("");
    } catch (error) {
      setProblem(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AiPageShell page="assistant" title="Janus Intelligence"
      description="Ask about your leads, deals and follow-ups in plain words, in English or Hinglish. Answers come from your own CRM records (your team's, if you manage one), with the records to open. Janus does not guess.">
      <div className="flex flex-col gap-4">
        <form className="flex flex-col gap-2 border border-border bg-surface p-4" onSubmit={(event) => { event.preventDefault(); void ask(question); }}>
          <div className="flex gap-2">
            <Input aria-label="Your question" value={question} maxLength={500} onChange={(event) => setQuestion(event.target.value)} placeholder="e.g. Which deals are stuck?" className="flex-1" />
            <Button type="submit" disabled={busy || question.trim().length < 2}>{busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowRight className="size-4" />}Ask</Button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {STARTERS.map((s) => <button key={s} type="button" disabled={busy} onClick={() => void ask(s)} className="border border-border px-2.5 py-1 text-xs text-muted-foreground hover:border-accent hover:text-accent">{s}</button>)}
          </div>
          {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}
        </form>

        {aiOff && <p className="border border-border bg-surface-2 px-3 py-2 text-xs text-muted-foreground">
          AI writing is off, so answers come straight from your records.{" "}
          {can(session, "ai:manage") ? <Link href="/settings?tab=ai" className="text-accent hover:underline">Add your company&apos;s AI key</Link> : "Your admin can add the company's AI key"} to get written answers that also use your Sales knowledge.
        </p>}

        {asked.map((a) => (
          <article key={a.at} className="border border-border bg-surface">
            <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface-2 px-4 py-2.5">
              <p className="text-sm font-medium">{a.question}</p>
              <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">{a.mode === "ai" ? <><Sparkles className="size-3" aria-hidden />Written by AI from your records</> : "From your records"}</span>
            </header>
            <div className="flex flex-col gap-3 px-4 py-3 text-sm">
              <p className="whitespace-pre-line">{a.answer}</p>
              {a.items.length > 0 && <ul className="divide-y divide-border border border-border">
                {a.items.map((item) => <li key={item.href + item.label}>
                  <Link href={item.href} className="flex items-center justify-between gap-3 px-3 py-2 hover:bg-surface-2">
                    <span className="min-w-0"><span className="block truncate font-medium">{item.label}</span><span className="block truncate text-xs text-muted-foreground">{item.detail}</span></span>
                    <ArrowRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                  </Link>
                </li>)}
              </ul>}
              {!a.intent && <div className="flex flex-wrap gap-1.5">{a.canAnswer.map((s) => <button key={s} type="button" onClick={() => void ask(s)} className="border border-border px-2 py-0.5 text-xs text-muted-foreground hover:border-accent hover:text-accent">{s}</button>)}</div>}
            </div>
          </article>
        ))}
        {!asked.length && <p className="text-sm text-muted-foreground">Ask a question above, or pick one to start.</p>}
      </div>
    </AiPageShell>
  );
}
