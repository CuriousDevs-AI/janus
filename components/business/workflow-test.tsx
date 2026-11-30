"use client";

import * as React from "react";
import { FlaskConical, Loader2, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { AutomationCatalog, RecordOption, TestResult } from "@/lib/api/automations-types";
import { AiLog } from "@/components/business/workflow-ai-forms";

/**
 * Testing the draft on a real record: pick one, and Janus runs every step as you without keeping
 * anything (no customer is messaged, nothing changes). Each step says what it would do. Give it a
 * `key` of the trigger type: another trigger means another kind of record, so it starts afresh.
 */
export function WorkflowTest({ workflowId, trigger, catalog, hasAi, beforeTest, onResult }: { workflowId: string; trigger: Record<string, unknown>; catalog?: AutomationCatalog | null; hasAi?: boolean; beforeTest: () => Promise<boolean>; onResult: (result: TestResult | null) => void }) {
  const record = catalog?.triggers.find((item) => item.type === trigger.type)?.record ?? null;
  const word = record ? catalog?.records[record] ?? record : null;
  const [query, setQuery] = React.useState("");
  const [term, setTerm] = React.useState("");
  const [chosen, setChosen] = React.useState<RecordOption | null>(null);
  const [running, setRunning] = React.useState(false);
  const [result, setResult] = React.useState<TestResult | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [tryAi, setTryAi] = React.useState(false);
  React.useEffect(() => { const timer = window.setTimeout(() => setTerm(query.trim()), 300); return () => window.clearTimeout(timer); }, [query]);
  const options = useApi<RecordOption[]>(record ? `/business/automation-records?type=${record}${term ? `&q=${encodeURIComponent(term)}` : ""}` : null);

  const run = async () => {
    setRunning(true); setError(null);
    try {
      if (!(await beforeTest())) { setRunning(false); return; }
      const out = await api<TestResult>(`/business/automations/${workflowId}/test`, { method: "POST", body: JSON.stringify({ ...(record && chosen ? { recordType: record, recordId: Number(chosen.id) } : {}), ...(hasAi && tryAi ? { tryAi: true } : {}) }) });
      setResult(out); onResult(out);
    } catch (problem) { setError(message(problem)); onResult(null); } finally { setRunning(false); }
  };

  return <div className="grid gap-3">
    <p className="text-xs text-muted-foreground">Runs the draft as you, on a real {word ?? "run"}, and keeps nothing: no customer is messaged, no record changes and the AI is not called unless you ask. Waits and approvals are passed over and said in words.</p>
    {hasAi && <label className="flex items-start gap-2 border border-border px-3 py-2 text-xs"><input type="checkbox" className="mt-0.5" checked={tryAi} onChange={(event) => setTryAi(event.target.checked)} disabled={catalog?.aiKey === false} /><span><span className="font-medium">Try with AI</span><span className="block text-muted-foreground">{catalog?.aiKey === false ? "Add the company's AI key first." : "Calls your company's AI key to show what the AI steps would return (it is counted in AI Usage & Cost). Nothing is saved."}</span></span></label>}
    {record && <div className="grid gap-2">
      <div className="relative"><Search className="absolute left-2.5 top-2.5 size-3.5 text-muted-foreground" aria-hidden /><Input aria-label={`Find a ${word}`} placeholder={`Find a ${word} by name${record === "lead" || record === "chat" ? " or phone" : ""}`} value={query} onChange={(event) => setQuery(event.target.value)} className="h-9 pl-8" /></div>
      <div className="max-h-48 overflow-y-auto border border-border">{options.loading && !options.data ? <p className="px-3 py-2 text-xs text-muted-foreground">Loading…</p> : !(options.data ?? []).length ? <p className="px-3 py-2 text-xs text-muted-foreground">No {word} found{term ? ` for “${term}”` : " yet"}.</p> : (options.data ?? []).map((item) => <button key={item.id} type="button" onClick={() => setChosen(item)} className={`block w-full border-b border-border px-3 py-2 text-left text-sm last:border-0 ${chosen?.id === item.id ? "bg-accent-muted" : "hover:bg-surface-2"}`}><span className="block font-medium">{item.label}</span>{item.detail && <span className="block text-xs text-muted-foreground">{item.detail}</span>}</button>)}</div>
    </div>}
    <Button size="sm" onClick={() => void run()} disabled={running || Boolean(record && !chosen)}>{running ? <Loader2 className="size-3.5 animate-spin" /> : <FlaskConical className="size-3.5" />}{record ? chosen ? `Test on ${chosen.label}` : `Choose a ${word} to test on` : "Test"}</Button>
    {error && <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-danger">{error}</p>}
    {result && <div className={`border px-3 py-2 text-xs ${result.status === "ok" ? "border-success/40 bg-success-muted" : "border-danger/30 bg-danger/5"}`}>
      <p className="font-medium">{result.status === "ok" ? `Every step would work${result.subject ? ` for ${result.subject}` : ""}.` : result.status === "refused" ? "This workflow has steps Janus does not carry out." : "A step would fail. See the red step on the canvas."}</p>
      <ol className="mt-1.5 grid gap-1">{result.steps.map((step, index) => <li key={`${step.path}-${index}`}><span className="font-medium">{step.label}</span>: <span className={step.status === "would_fail" || step.status === "refused" ? "text-danger" : ""}>{step.error?.message ?? step.detail}</span><AiLog step={step} /></li>)}</ol>
      {result.problems.length > 0 && <p className="mt-1.5 text-warning">Before it can be published: {result.problems.join(" ")}</p>}
    </div>}
  </div>;
}
