"use client";

import * as React from "react";
import { CheckCircle2, KeyRound, Loader2, Sparkles, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { SectionCard } from "@/components/settings/section-ui";
import { Button } from "@/components/ui/button";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { SetupModelDialog, providerName, type AiProvider, type PortfolioModels } from "@/features/portfolio";
import { companyKeyTarget, type CompanyKey } from "@/components/ai/company-key";
import { GuidedAiSetup, TurnOnAiCard, announceAiChanged, useOnAiChanged } from "@/components/ai/ai-setup";

interface Completion { text: string }

/**
 * Settings → AI: the company's own AI key. Chat suggestions and summaries, Janus Intelligence,
 * Knowledge answers and workflows' AI steps all use it; the provider bills the key's account and
 * Janus adds nothing. A key is tried as it is saved, so a wrong one is caught at once.
 */
export function AISection() {
  const session = useSession();
  const manage = can(session, "ai:manage");
  const keys = useApi<CompanyKey[]>(manage ? "/ai/credentials" : null);
  const catalog = useApi<PortfolioModels>(manage ? "/portfolio/intelligence/models" : null);
  // The "Turn on AI" card saves a key on its own: show it here at once.
  useOnAiChanged(keys.reload);
  const [editing, setEditing] = React.useState<AiProvider | "new" | null>(null);
  // Guided setup: a free key with a model picked for it, or a saved key's models (`provider`).
  const [guided, setGuided] = React.useState<{ provider?: AiProvider } | null>(null);
  const changed = () => { setEditing(null); setGuided(null); keys.reload(); announceAiChanged(); };

  if (!manage) {
    return <SectionCard title="AI" description="The company's AI key is set by an owner or admin."><p className="text-sm text-muted-foreground">Ask an owner or admin to add the company&apos;s AI key here. Until then, Janus answers from your records without writing answers itself.</p></SectionCard>;
  }
  const saved = keys.data ?? [];
  return (
    <SectionCard title="Your company's AI key" description="Chat suggestions and summaries, Janus Intelligence, Knowledge answers and workflows' AI steps use it. The provider bills the key's account; Janus adds no charge. Free keys (Gemini, Groq, OpenRouter and others) work too.">
      <div className="flex flex-col gap-4">
        {keys.error && <p role="alert" className="text-sm text-danger">The keys could not be read: {keys.error}</p>}
        {keys.loading && !keys.data && <p className="text-sm text-muted-foreground">Reading your keys…</p>}
        {keys.data && saved.length === 0 && editing === null && <>
          <TurnOnAiCard feature="the whole company" />
          <Button variant="outline" className="w-fit" disabled={!catalog.data} onClick={() => setEditing("new")}><KeyRound className="size-4" />Use a paid or another provider</Button>
        </>}
        {saved.length > 0 && <TurnOnAiCard feature="the whole company" />}
        {saved.length > 0 && <ul className="divide-y divide-border border border-border">
          {saved.map((key) => <SavedKey key={key.provider} credential={key} onChange={() => setEditing(key.provider)} onModels={() => setGuided({ provider: key.provider })} onChanged={changed} />)}
        </ul>}
        {saved.length > 0 && editing === null && <div className="flex flex-wrap gap-2">
          <Button variant="outline" className="w-fit" onClick={() => setGuided({})}><Sparkles className="size-4" />Add a free provider</Button>
          <Button variant="outline" className="w-fit" disabled={!catalog.data} onClick={() => setEditing("new")}><KeyRound className="size-4" />Add a paid or another provider</Button>
        </div>}
        {editing !== null && catalog.data && <SetupModelDialog models={catalog.data} target={companyKeyTarget(saved)} start={editing === "new" ? undefined : { provider: editing }}
          onClose={() => setEditing(null)} onSaved={changed} />}
        {guided && <GuidedAiSetup start={guided.provider} onClose={() => setGuided(null)} onDone={changed} onOtherProviders={() => { setGuided(null); setEditing("new"); }} />}
        <p className="text-xs text-muted-foreground">The first working key is used. AI help in chats, Janus Intelligence and Knowledge answers share one monthly budget, shown under AI Usage &amp; Cost.</p>
      </div>
    </SectionCard>
  );
}

function SavedKey({ credential, onChange, onModels, onChanged }: { credential: CompanyKey; onChange: () => void; onModels: () => void; onChanged: () => void }) {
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
          <Button size="sm" variant="outline" disabled={busy !== null} onClick={onModels} title="Ask the provider which models this key can use, and switch">Models</Button>
          <Button size="sm" variant="outline" disabled={busy !== null} onClick={onChange}>Change</Button>
          <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void remove()} aria-label={`Remove the ${providerName[credential.provider]} key`}><Trash2 className="size-3.5" /></Button>
        </div>
      </div>
      {result && <p role="status" className={result.ok ? "flex items-center gap-1.5 text-xs text-success" : "text-xs text-danger"}>{result.ok && <CheckCircle2 className="size-3.5" aria-hidden />}{result.text}</p>}
    </li>
  );
}
