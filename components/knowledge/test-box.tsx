"use client";

import { TurnOnAiCard } from "@/components/ai/ai-setup";
import * as React from "react";
import Link from "next/link";
import { Search, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, message } from "@/lib/api/client";
import type { KnowledgeAnswer, KnowledgeCitation, KnowledgeSearch } from "@/lib/api/knowledge-types";
import { BasedOn, Highlight, InternalBadge, KindIcon, sourceHref } from "@/components/knowledge/knowledge-ui";

/** The answer's [S1] markers as links to the passage they cite. */
function Cited({ text, sources, workspace }: { text: string; sources: KnowledgeCitation[]; workspace: string | null }) {
  const byRef = new Map(sources.map((source) => [source.ref, source]));
  const parts = text.split(/(\[[SP]\d{1,2}\])/g);
  return <>{parts.map((part, index) => {
    const ref = part.match(/^\[([SP]\d{1,2})\]$/)?.[1];
    const source = ref ? byRef.get(ref) : undefined;
    if (!source?.sourceId) return <React.Fragment key={index}>{ref ? "" : part}</React.Fragment>;
    return <Link key={index} href={sourceHref(source.sourceId, workspace, source.passageId)} title={`${source.name}${source.where ? `, ${source.where}` : ""}`} className="mx-0.5 align-super text-[10px] font-semibold text-accent hover:underline">[{ref?.slice(1)}]</Link>;
  })}</>;
}

/** Before trusting AI with it: ask a question and see the passages that match (free), and the
 * AI's answer from them with its citations when the company has an AI key. */
export function TestBox({ workspace, area, asker, examples, aiConfigured, empty }: { workspace: string | null; area: string | null; asker: string; examples: string; aiConfigured: boolean; empty: boolean }) {
  const [q, setQ] = React.useState("");
  const [found, setFound] = React.useState<KnowledgeSearch | null>(null);
  const [answer, setAnswer] = React.useState<KnowledgeAnswer | null>(null);
  const [busy, setBusy] = React.useState<"search" | "ask" | null>(null);
  const [problem, setProblem] = React.useState<string | null>(null);

  const run = async (mode: "search" | "ask") => {
    const question = q.trim();
    if (!question || busy) return;
    setBusy(mode); setProblem(null);
    if (mode === "search") setAnswer(null);
    try {
      if (mode === "search") {
        setFound(await api<KnowledgeSearch>("/knowledge/search", { method: "POST", body: JSON.stringify({ q: question, ...(area ? { area } : {}) }) }));
      } else {
        const result = await api<KnowledgeAnswer>("/knowledge/ask", { method: "POST", body: JSON.stringify({ q: question, ...(area ? { area } : {}) }) });
        setAnswer(result);
        setFound(result);
      }
    } catch (error) {
      setProblem(message(error));
    } finally {
      setBusy(null);
    }
  };

  const asked = found?.q;
  return (
    <section aria-labelledby="knowledge-test" className="flex flex-col gap-3 border border-border bg-surface p-4">
      <div>
        <h2 id="knowledge-test" className="text-sm font-semibold">Test a question</h2>
        <p className="text-xs text-muted-foreground">Ask what {asker} would ask, in English, Hindi or Hinglish. Matching passages are free; the AI answer uses your company&apos;s AI key.</p>
      </div>
      <form className="flex flex-col gap-2 sm:flex-row" onSubmit={(event) => { event.preventDefault(); void run("search"); }}>
        <label htmlFor="knowledge-q" className="sr-only">Question</label>
        <Input id="knowledge-q" placeholder={examples} value={q} maxLength={500} onChange={(event) => setQ(event.target.value)} className="flex-1" />
        <div className="flex gap-2">
          <Button type="submit" variant="secondary" disabled={!q.trim() || !!busy} className="flex-1 sm:flex-none"><Search className="size-3.5" />{busy === "search" ? "Searching…" : "Search"}</Button>
          <Button type="button" disabled={!q.trim() || !!busy} onClick={() => void run("ask")} className="flex-1 sm:flex-none" title={aiConfigured ? "An answer from these passages, with citations" : "Needs your company's AI key (Settings → AI)"}><Sparkles className="size-3.5" />{busy === "ask" ? "Answering…" : "Answer with AI"}</Button>
        </div>
      </form>
      {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}

      {answer && <div className="flex flex-col gap-2 border border-accent-border bg-accent-muted/40 p-3" aria-live="polite">
        {answer.answer
          ? <>
            <p className="whitespace-pre-line text-sm"><Cited text={answer.answer} sources={answer.sources} workspace={workspace} /></p>
            <BasedOn sources={answer.sources} workspace={workspace} empty="The answer cites none of the passages: check it before you trust it." />
          </>
          : answer.reason === "ai_not_configured"
            ? <><TurnOnAiCard feature="answers from your knowledge" compact /><p className="text-xs text-muted-foreground">The passages below are what AI would answer from.</p></>
            : <p className="text-sm">Not in your knowledge yet, so AI would say it will check instead of guessing. Add a fact or a document that answers it.</p>}
      </div>}

      {found && <div className="flex flex-col gap-2" aria-live="polite">
        {found.hits.length === 0
          ? !answer && <p className="text-sm text-muted-foreground">Nothing in your knowledge matches “{asked}”. {empty ? "Add your price list or FAQ first." : "Add a fact or a document that answers it, and AI will use it."}</p>
          : <>
            <p className="text-xs text-muted-foreground">{found.hits.length} passage{found.hits.length === 1 ? "" : "s"} match “{asked}”, best first</p>
            <ol className="flex flex-col divide-y divide-border border border-border">
              {found.hits.map((hit, index) => (
                <li key={hit.passageId} className="flex flex-col gap-1 p-3">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-semibold tabular-nums text-muted-foreground">{index + 1}</span>
                    <KindIcon source={{ type: hit.sourceType, format: null }} className="size-3.5" />
                    <Link href={sourceHref(hit.sourceId, workspace, hit.passageId)} className="font-medium hover:underline">{hit.sourceName}</Link>
                    {hit.where && <span className="text-muted-foreground">{hit.where}</span>}
                    {hit.internal && <InternalBadge />}
                    {hit.match === "meaning" && <span className="border border-border px-1.5 text-[10px] text-muted-foreground" title="Found by meaning: it shares no words with the question">by meaning</span>}
                  </div>
                  <p className="line-clamp-4 whitespace-pre-line break-words text-[13px] leading-5"><Highlight text={hit.text} words={found.words} /></p>
                </li>
              ))}
            </ol>
          </>}
      </div>}
    </section>
  );
}
