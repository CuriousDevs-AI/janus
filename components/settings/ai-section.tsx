"use client";

import * as React from "react";
import { CheckCircle2, ExternalLink, KeyRound, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { SectionCard } from "@/components/settings/section-ui";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { freeChoices, paidProviders, providerName, type AiChoice, type AiProvider, type PortfolioModels } from "@/features/portfolio";

interface Credential { id: string; provider: AiProvider; model: string; keyLastFour: string; baseUrl: string | null; enabled: boolean; updatedAt: string }
interface Completion { text: string }

const select = "h-9 w-full border border-input bg-surface-2 px-2.5 text-sm text-foreground";

/**
 * Settings → AI: the company's own AI key. Chat suggestions and summaries, Janus Intelligence,
 * Knowledge answers and workflows' AI steps all use it; the provider bills the key's account and
 * Janus adds nothing. A key is tried as it is saved, so a wrong one is caught at once.
 */
export function AISection() {
  const session = useSession();
  const manage = can(session, "ai:manage");
  const keys = useApi<Credential[]>(manage ? "/ai/credentials" : null);
  const catalog = useApi<PortfolioModels>(manage ? "/portfolio/intelligence/models" : null);
  // One entry per provider: a provider with a free tier (Gemini) is listed once, as free.
  const choices = React.useMemo<AiChoice[]>(() => {
    const free = freeChoices(catalog.data?.free ?? []);
    return [...free, ...paidProviders.filter((p) => !free.some((f) => f.provider === p.provider))];
  }, [catalog.data]);
  const [editing, setEditing] = React.useState<AiProvider | "new" | null>(null);

  if (!manage) {
    return <SectionCard title="AI" description="The company's AI key is set by an owner or admin."><p className="text-sm text-muted-foreground">Ask an owner or admin to add the company&apos;s AI key here. Until then, Janus answers from your records without writing answers itself.</p></SectionCard>;
  }
  const saved = keys.data ?? [];
  return (
    <SectionCard title="Your company's AI key" description="Chat suggestions and summaries, Janus Intelligence, Knowledge answers and workflows' AI steps use it. The provider bills the key's account; Janus adds no charge. Free keys (Gemini, Groq, OpenRouter and others) work too.">
      <div className="flex flex-col gap-4">
        {keys.error && <p role="alert" className="text-sm text-danger">The keys could not be read: {keys.error}</p>}
        {keys.loading && !keys.data && <p className="text-sm text-muted-foreground">Reading your keys…</p>}
        {keys.data && saved.length === 0 && editing === null && (
          <div className="flex flex-col items-start gap-3 border border-dashed border-border px-4 py-5">
            <p className="text-sm">No AI key yet. Janus still answers from your records; with a key it also writes answers and suggestions.</p>
            <Button onClick={() => setEditing("new")}><KeyRound className="size-4" />Add a key</Button>
          </div>
        )}
        {saved.length > 0 && <ul className="divide-y divide-border border border-border">
          {saved.map((key) => <SavedKey key={key.provider} credential={key} onChange={() => setEditing(key.provider)} onChanged={keys.reload} />)}
        </ul>}
        {saved.length > 0 && editing === null && <Button variant="outline" className="w-fit" onClick={() => setEditing("new")}><KeyRound className="size-4" />Add another provider</Button>}
        {editing !== null && <KeyForm choices={choices} existing={editing === "new" ? undefined : saved.find((k) => k.provider === editing)} loadingChoices={catalog.loading && !catalog.data}
          onDone={() => { setEditing(null); keys.reload(); }} onCancel={() => setEditing(null)} />}
        <p className="text-xs text-muted-foreground">The first working key is used. AI help in chats, Janus Intelligence and Knowledge answers share one monthly budget, shown under AI Usage &amp; Cost.</p>
      </div>
    </SectionCard>
  );
}

function SavedKey({ credential, onChange, onChanged }: { credential: Credential; onChange: () => void; onChanged: () => void }) {
  const [busy, setBusy] = React.useState<"test" | "remove" | null>(null);
  const [result, setResult] = React.useState<{ ok: boolean; text: string } | null>(null);
  async function test() {
    setBusy("test"); setResult(null);
    try {
      const answer = await api<Completion>(`/ai/credentials/${credential.provider}/test`, { method: "POST" });
      setResult({ ok: true, text: `${credential.model} answered: “${answer.text.slice(0, 100)}”` });
    } catch (error) { setResult({ ok: false, text: message(error) }); } finally { setBusy(null); }
  }
  async function remove() {
    setBusy("remove");
    try {
      await api(`/ai/credentials/${credential.provider}`, { method: "DELETE" });
      toast.success(`${providerName[credential.provider]} key removed.`);
      onChanged();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }
  return (
    <li className="flex flex-col gap-2 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="text-sm font-medium">{providerName[credential.provider]}</p>
          <p className="text-xs text-muted-foreground">{credential.model} · key ending {credential.keyLastFour}{credential.enabled ? "" : " · switched off"}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={busy !== null} onClick={() => void test()}>{busy === "test" ? <Loader2 className="size-3.5 animate-spin" /> : null}Test</Button>
          <Button size="sm" variant="outline" disabled={busy !== null} onClick={onChange}>Change</Button>
          <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void remove()} aria-label={`Remove the ${providerName[credential.provider]} key`}><Trash2 className="size-3.5" /></Button>
        </div>
      </div>
      {result && <p role="status" className={result.ok ? "flex items-center gap-1.5 text-xs text-success" : "text-xs text-danger"}>{result.ok && <CheckCircle2 className="size-3.5" aria-hidden />}{result.text}</p>}
    </li>
  );
}

function KeyForm({ choices, existing, loadingChoices, onDone, onCancel }: { choices: AiChoice[]; existing?: Credential; loadingChoices: boolean; onDone: () => void; onCancel: () => void }) {
  const [provider, setProvider] = React.useState<AiProvider | "">(existing?.provider ?? "");
  const choice = choices.find((c) => c.provider === provider);
  const [model, setModel] = React.useState(existing?.model ?? "");
  const [key, setKey] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState("");
  const chosenModel = model || choice?.models[0] || "";

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!provider || !chosenModel) return;
    if (!existing && key.trim().length < 8) { setProblem("Paste the provider's API key."); return; }
    setBusy(true); setProblem("");
    try {
      await api(`/ai/credentials/${provider}`, { method: "PUT", body: JSON.stringify({ model: chosenModel.trim(), ...(key.trim() ? { apiKey: key.trim() } : {}) }) });
      try {
        const answer = await api<Completion>(`/ai/credentials/${provider}/test`, { method: "POST" });
        toast.success(`${providerName[provider]} is working: “${answer.text.slice(0, 60)}”`);
      } catch (error) {
        toast.warning(`Saved, but the test call failed: ${message(error)}`);
      }
      onDone();
    } catch (error) {
      setProblem(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save} className="flex flex-col gap-3 border border-border bg-surface-2/50 p-4">
      <p className="text-sm font-medium">{existing ? `Change the ${providerName[existing.provider]} key` : "Add a key"}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="ai-provider">Provider</Label>
          <select id="ai-provider" className={select} value={provider} disabled={!!existing} onChange={(e) => { setProvider(e.target.value as AiProvider); setModel(""); }}>
            <option value="">{loadingChoices ? "Loading providers…" : "Choose a provider"}</option>
            {choices.map((c) => <option key={c.provider} value={c.provider}>{c.name}{c.free ? " (free key)" : ""}</option>)}
          </select>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="ai-model">Model</Label>
          <Input id="ai-model" list="ai-models" value={chosenModel} onChange={(e) => setModel(e.target.value)} placeholder="Model name" />
          <datalist id="ai-models">{(choice?.models ?? []).map((m) => <option key={m} value={m} />)}</datalist>
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="ai-key">API key {existing && <span className="font-normal text-muted-foreground">(leave empty to keep the one ending {existing.keyLastFour})</span>}</Label>
        <Input id="ai-key" type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="Paste the key" />
        {choice && <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">{choice.note} <a href={choice.keyUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">Get a key<ExternalLink className="size-3" /></a></p>}
      </div>
      {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy || !provider}>{busy ? "Saving and testing…" : "Save and test"}</Button>
        <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}
