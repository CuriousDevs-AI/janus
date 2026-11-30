"use client";

import * as React from "react";
import { CheckCircle2, ExternalLink, Gauge, Loader2, RefreshCw, Sparkles, XCircle } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { providerName, type AiProvider, type PortfolioModels } from "@/features/portfolio";

/** Whether AI is on for the company (GET /ai/status): every AI surface asks the same question. */
export interface AiStatus {
  on: boolean;
  provider: AiProvider | null;
  model: string | null;
  canManage: boolean;
  problem: { code: "model_retired"; provider: AiProvider; model: string; message: string } | null;
  semantic: boolean;
}

/** What guided setup did: the model it picked, the provider's own list, and the honest limits. */
export interface AiSetupResult {
  model: string;
  listedBy: "provider" | "catalog";
  models: { id: string; tools: boolean | null }[];
  tried: { model: string; error: string }[];
  tools: boolean | null;
  limits: string | null;
  limitsUrl: string | null;
  tight: boolean;
  lighter: string | null;
  hint: string | null;
  embeddings: boolean;
}

/** The free providers offered first, in this order (ai/catalog.py marks them featured). */
const GUIDED: AiProvider[] = ["groq", "gemini", "openrouter", "cerebras"];
const CHANGED = "janus:ai-changed";
const select = "h-9 w-full border border-input bg-surface-2 px-2 text-sm text-foreground";

/** Tells every "Turn on AI" card on the page that the company's AI changed. */
export function announceAiChanged() {
  window.dispatchEvent(new Event(CHANGED));
}

/** Runs `reload` whenever the company's AI changes anywhere on the page (a card's setup, a key). */
export function useOnAiChanged(reload: () => void) {
  React.useEffect(() => {
    window.addEventListener(CHANGED, reload);
    return () => window.removeEventListener(CHANGED, reload);
  }, [reload]);
}

export function useAiStatus() {
  const status = useApi<AiStatus>("/ai/status");
  const { reload } = status;
  React.useEffect(() => {
    window.addEventListener(CHANGED, reload);
    return () => window.removeEventListener(CHANGED, reload);
  }, [reload]);
  return status;
}

/**
 * The one card every AI surface shows when the company has no AI key, or its model was retired:
 * friendly, never a dead end. A person who may manage AI turns it on right here (guided, free
 * keys first); anyone else is told who can. Renders nothing while AI works.
 */
export function TurnOnAiCard({ feature, compact, className }: { feature: string; compact?: boolean; className?: string }) {
  const status = useAiStatus();
  const [open, setOpen] = React.useState(false);
  const [switching, setSwitching] = React.useState(false);
  const data = status.data;
  if (!data || (data.on && !data.problem)) return null;

  async function switchModel(problem: NonNullable<AiStatus["problem"]>) {
    setSwitching(true);
    try {
      const result = await api<AiSetupResult>(`/ai/setup/${problem.provider}`, { method: "POST", body: JSON.stringify({ avoid: [problem.model] }) });
      toast.success(`Switched to ${result.model}. AI is working again.`);
      announceAiChanged();
    } catch (error) { toast.error(message(error)); }
    setSwitching(false);
  }

  const problem = data.problem;
  return <div role="status" className={`flex flex-col gap-3 border border-accent-border bg-accent-muted/40 ${compact ? "p-3" : "p-4"} ${className ?? ""}`}>
    <div className="flex items-start gap-3">
      <span className="flex size-8 shrink-0 items-center justify-center bg-accent text-white"><Sparkles className="size-4" aria-hidden /></span>
      <div className="min-w-0">
        {problem ? <>
          <p className="text-sm font-medium">The AI model needs changing</p>
          <p className="mt-1 text-xs text-muted-foreground">{problem.message}</p>
        </> : <>
          <p className="text-sm font-medium">Turn on AI for {feature}</p>
          <p className="mt-1 text-xs text-muted-foreground">Janus works without AI, from your own records. With a free AI key (Groq, Google Gemini, OpenRouter or Cerebras) it also writes answers, drafts and summaries. Setup takes about two minutes and costs nothing.</p>
        </>}
      </div>
    </div>
    {data.canManage ? <div className="flex flex-wrap gap-2">
      {problem
        ? <Button size="sm" disabled={switching} onClick={() => void switchModel(problem)}>{switching ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}Switch to a working model</Button>
        : <Button size="sm" onClick={() => setOpen(true)}><Sparkles className="size-3.5" />Turn on AI, free</Button>}
      {problem && <Button size="sm" variant="outline" onClick={() => setOpen(true)}>Pick another model</Button>}
    </div> : <p className="text-xs text-muted-foreground">Ask an owner or admin to turn on AI in Settings → AI. It is free with a Groq or Gemini key.</p>}
    {open && <GuidedAiSetup start={problem?.provider} avoid={problem ? [problem.model] : []} onClose={() => setOpen(false)} onDone={() => { setOpen(false); announceAiChanged(); }} />}
  </div>;
}

/**
 * Guided setup: pick a free provider, open its key page, paste the key. Janus asks the provider
 * which models the key can use, tries them in a sensible order until one answers, saves it, and
 * shows the free limits as the provider publishes them. `start` opens on one provider (its saved
 * key is used when none is pasted), for switching away from a retired model.
 */
export function GuidedAiSetup({ start, avoid = [], onClose, onDone, onOtherProviders }: { start?: AiProvider; avoid?: string[]; onClose: () => void; onDone: (result: AiSetupResult) => void; onOtherProviders?: () => void }) {
  const catalog = useApi<PortfolioModels>("/portfolio/intelligence/models");
  const saved = useApi<{ provider: AiProvider; keyLastFour: string }[]>("/ai/credentials");
  const [provider, setProvider] = React.useState<AiProvider | null>(start ?? null);
  const [key, setKey] = React.useState("");
  const [busy, setBusy] = React.useState<"setup" | "switch" | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [result, setResult] = React.useState<AiSetupResult | null>(null);
  const [choice, setChoice] = React.useState("");

  const free = catalog.data?.free ?? [];
  const offered = [...GUIDED.map((id) => free.find((item) => item.provider === id)).filter((item) => item !== undefined), ...free.filter((item) => !GUIDED.includes(item.provider as AiProvider) && item.provider === start)];
  const current = free.find((item) => item.provider === provider);
  const hasKey = saved.data?.find((item) => item.provider === provider);

  async function run(body: Record<string, unknown>, kind: "setup" | "switch") {
    if (!provider) return;
    setBusy(kind); setError(null);
    try {
      const done = await api<AiSetupResult>(`/ai/setup/${provider}`, { method: "POST", body: JSON.stringify(body) });
      setResult(done); setChoice(done.model); setKey("");
      toast.success(`AI is on with ${providerName[provider]} (${done.model}).`);
      announceAiChanged();
    } catch (failure) { setError(message(failure)); }
    setBusy(null);
  }

  return <Dialog open onOpenChange={(open) => !open && !busy && (result ? onDone(result) : onClose())}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2"><Sparkles className="size-4 text-accent" aria-hidden />Turn on AI</DialogTitle>
        <DialogDescription>Pick a free provider, get a key from them and paste it here. Janus finds a model that works with your key. Only the records behind each question are sent to the provider.</DialogDescription>
      </DialogHeader>

      {!result && <div className="grid gap-4">
        <ol className="grid gap-1 text-xs text-muted-foreground sm:grid-cols-3">
          <li className={provider ? "text-foreground" : "font-medium text-foreground"}>1. Pick a provider</li>
          <li className={provider && !key ? "font-medium text-foreground" : ""}>2. Get a key and paste it</li>
          <li>3. Janus tests it and picks a model</li>
        </ol>
        {catalog.error && <p role="alert" className="text-sm text-danger">{catalog.error}</p>}
        {catalog.loading && !catalog.data && <p className="text-sm text-muted-foreground">Loading the free providers…</p>}
        <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Free AI provider">
          {offered.map((item) => { const on = provider === item.provider; return <button key={item.provider} type="button" role="radio" aria-checked={on} onClick={() => { setProvider(item.provider as AiProvider); setError(null); }} className={`flex flex-col gap-1 border p-3 text-left ${on ? "border-accent bg-accent-muted" : "border-border bg-surface hover:bg-surface-2"}`}>
            <span className="flex items-center justify-between gap-2 text-sm font-medium">{item.name}<Badge variant="neutral">Free</Badge></span>
            <span className="text-xs text-muted-foreground">{item.limits}</span>
          </button>; })}
        </div>
        {current && <form className="grid gap-3 border border-border bg-surface-2 p-3" onSubmit={(event) => { event.preventDefault(); void run({ apiKey: key.trim() || undefined, avoid }, "setup"); }}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium">{current.name}</p>
            <a className="inline-flex items-center gap-1 text-sm font-medium text-accent hover:underline" href={current.keyUrl} target="_blank" rel="noreferrer">Open {current.name}&apos;s key page<ExternalLink className="size-3.5" /></a>
          </div>
          <p className="text-xs text-muted-foreground">Sign in there, create an API key, copy it, and paste it below.</p>
          <label className="grid gap-1 text-xs font-medium text-muted-foreground">API key
            <Input aria-label="API key" type="password" autoComplete="off" value={key} placeholder={hasKey ? `Saved key …${hasKey.keyLastFour}. Leave empty to keep it` : `Paste your ${current.name} key`} onChange={(event) => setKey(event.target.value)} />
            <span className="text-[11px] font-normal">Kept encrypted. Janus shows only its last four characters afterwards.</span>
          </label>
          {busy === "setup" && <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" />Asking {current.name} which models your key can use, then trying them…</p>}
          {error && <p role="alert" className="flex items-start gap-2 bg-danger-muted px-2.5 py-2 text-xs text-danger"><XCircle className="mt-0.5 size-3.5 shrink-0" />{error}</p>}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="submit" disabled={busy !== null || (!key.trim() && !hasKey)}>{busy === "setup" ? "Testing…" : "Test and turn on"}</Button>
          </div>
        </form>}
        <DialogFooter className="gap-2 sm:justify-between">
          {onOtherProviders ? <Button type="button" variant="ghost" onClick={onOtherProviders}>Paid or another provider</Button> : <span />}
          <Button type="button" variant="outline" disabled={busy !== null} onClick={onClose}>Not now</Button>
        </DialogFooter>
      </div>}

      {result && provider && <div className="grid gap-4">
        <p role="status" className="flex items-start gap-2 bg-success-muted px-3 py-2 text-sm text-success"><CheckCircle2 className="mt-0.5 size-4 shrink-0" />AI is on with {providerName[provider]}, model {result.model}.</p>
        {result.tried.length > 0 && <div className="text-xs text-muted-foreground"><p>Models that did not answer, skipped:</p><ul className="mt-1 list-disc pl-5">{result.tried.map((item) => <li key={item.model}><span className="font-mono">{item.model}</span>: {item.error}</li>)}</ul></div>}
        {result.limits && <div className="flex items-start gap-2 border border-border p-3 text-xs">
          <Gauge className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <div className="grid gap-1"><p><span className="font-medium">Free limits: </span>{result.limits}</p>
            {result.limitsUrl && <a className="inline-flex w-fit items-center gap-1 text-accent hover:underline" href={result.limitsUrl} target="_blank" rel="noreferrer">Your account&apos;s limits<ExternalLink className="size-3" /></a>}</div>
        </div>}
        {result.tight && result.hint && <div className="grid gap-2 border border-warning/40 bg-warning-muted p-3 text-xs">
          <p>{result.hint}</p>
          {result.lighter && result.models.some((m) => m.id === result.lighter) && <Button size="sm" variant="outline" className="w-fit" disabled={busy !== null} onClick={() => void run({ model: result.lighter }, "switch")}>{busy === "switch" ? <Loader2 className="size-3.5 animate-spin" /> : null}Use {result.lighter} instead</Button>}
        </div>}
        {result.tools === false && <p className="text-xs text-warning">This model does not take tools, so Janus Intelligence answers but cannot act on records with it. Pick one marked &quot;acts&quot; below.</p>}
        <p className="text-xs text-muted-foreground">{result.embeddings ? "This key also gives embeddings: Knowledge search now understands meaning, not only words." : "Knowledge search stays word-based with this key. A Google Gemini or Mistral key (free) adds search by meaning."}</p>
        <form className="grid gap-2" onSubmit={(event) => { event.preventDefault(); void run({ model: choice }, "switch"); }}>
          <label className="grid gap-1 text-xs font-medium text-muted-foreground">{result.listedBy === "provider" ? `Models ${providerName[provider]} offers your key` : "Suggested models (the provider could not be asked)"}
            <select className={select} aria-label="Model" value={choice} onChange={(event) => setChoice(event.target.value)}>{result.models.map((item) => <option key={item.id} value={item.id}>{item.id}{item.tools === true ? " · acts" : ""}{item.id === result.model ? " · in use" : ""}</option>)}</select>
          </label>
          {error && <p role="alert" className="text-xs text-danger">{error}</p>}
          <Button type="submit" size="sm" variant="outline" className="w-fit" disabled={busy !== null || choice === result.model}>{busy === "switch" ? <Loader2 className="size-3.5 animate-spin" /> : null}Use this model</Button>
        </form>
        <DialogFooter><Button type="button" onClick={() => onDone(result)}>Done</Button></DialogFooter>
      </div>}
    </DialogContent>
  </Dialog>;
}
