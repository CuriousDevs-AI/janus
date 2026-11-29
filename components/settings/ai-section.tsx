"use client";

import * as React from "react";
import { CheckCircle2, KeyRound, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { SectionCard } from "@/components/settings/section-ui";
import { Button } from "@/components/ui/button";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { SetupModelDialog, providerName, type AiProvider, type KeyTarget, type PortfolioModels } from "@/features/portfolio";

interface Credential { id: string; provider: AiProvider; model: string; keyLastFour: string; baseUrl: string | null; enabled: boolean; updatedAt: string }
interface Completion { text: string }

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
            <Button disabled={!catalog.data} onClick={() => setEditing("new")}><KeyRound className="size-4" />Set up a model</Button>
          </div>
        )}
        {saved.length > 0 && <ul className="divide-y divide-border border border-border">
          {saved.map((key) => <SavedKey key={key.provider} credential={key} onChange={() => setEditing(key.provider)} onChanged={keys.reload} />)}
        </ul>}
        {saved.length > 0 && editing === null && <Button variant="outline" className="w-fit" disabled={!catalog.data} onClick={() => setEditing("new")}><KeyRound className="size-4" />Add another provider</Button>}
        {editing !== null && catalog.data && <SetupModelDialog models={catalog.data} target={target(saved)} start={editing === "new" ? undefined : { provider: editing }}
          onClose={() => setEditing(null)} onSaved={() => { setEditing(null); keys.reload(); }} />}
        <p className="text-xs text-muted-foreground">The first working key is used. AI help in chats, Janus Intelligence and Knowledge answers share one monthly budget, shown under AI Usage &amp; Cost.</p>
      </div>
    </SectionCard>
  );
}

/** The company's key, set up with the same dialog as the Portfolio's. */
function target(keys: Credential[]): KeyTarget {
  return {
    path: "/ai/credentials",
    keys,
    description: "Janus sends the provider only the records behind each question, and answers only from them.",
    note: "The key is the company's. Chat suggestions, Janus Intelligence, Knowledge answers and workflows' AI steps all use it; the provider bills the key's account and Janus adds no charge.",
    ready: (name) => `${name} is ready for the whole company.`,
    optionId: (provider) => provider,
  };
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
