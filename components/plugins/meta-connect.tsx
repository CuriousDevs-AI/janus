"use client";
import { useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, XCircle } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { MetaBackfill, MetaChannel, MetaPage, MetaPagesSaved, MetaPurpose } from "@/lib/api/meta-types";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** Which Meta sign-in a plugin uses. */
export const META_PURPOSE: Record<string, MetaPurpose> = {
  meta_lead_ads: "leads",
  messenger: "messenger",
  instagram_dm: "instagram",
};

const WHAT: Record<MetaPurpose, string> = {
  leads: "In the Facebook window, pick the business and the Pages whose Instant Form leads Janus should receive. Back here you choose Pages and forms; the last 90 days come in too.",
  messenger: "In the Facebook window, pick the Pages Janus should answer messages for. Each Page becomes a chat channel in Chats.",
  instagram: "In the Facebook window, pick the Pages linked to your Instagram professional accounts. Each account becomes a chat channel in Chats.",
};

/** "Connect with Facebook": Facebook Login for Business, then back to /plugins/meta/callback. */
export function MetaConnect({ purpose, again = false }: { purpose: MetaPurpose; again?: boolean }) {
  const [busy, setBusy] = useState(false);
  async function start() {
    setBusy(true);
    try {
      const { url } = await api<{ url: string }>("/plugins/meta/login", { method: "POST", body: JSON.stringify({ purpose }) });
      window.location.assign(url);
    } catch (error) {
      toast.error(message(error));
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-col gap-2 border border-border p-3">
      <p className="text-xs leading-relaxed text-muted-foreground">{WHAT[purpose]}</p>
      <Button className="self-start" disabled={busy} onClick={() => void start()}>
        {busy ? "Opening Facebook…" : again ? "Connect with Facebook again" : "Connect with Facebook"}
      </Button>
    </div>
  );
}

/** What a Messenger / Instagram sign-in made, account by account. */
export function MetaChannels({ channels }: { channels: MetaChannel[] }) {
  return (
    <ul className="flex flex-col gap-1.5 border border-border p-3 text-xs">
      {channels.map((c, i) => (
        <li key={`${c.channel}-${c.name}-${i}`} className="flex items-start gap-1.5">
          {c.ok ? <CheckCircle2 className="mt-px size-3.5 shrink-0 text-success" /> : <XCircle className="mt-px size-3.5 shrink-0 text-danger" />}
          <span>{c.name && <span className="font-medium">{c.name}: </span>}{c.detail}</span>
        </li>
      ))}
    </ul>
  );
}

/** A Meta Lead Ads account's Pages: which send leads, which forms, and the 90-day backfill. */
export function MetaPages({ connectionId, initial, onChanged }: { connectionId: string; initial?: MetaPage[]; onChanged?: () => void }) {
  const base = `/plugins/meta/connections/${connectionId}`;
  const listed = useApi<MetaPage[]>(initial ? null : `${base}/pages`);
  const [pages, setPages] = useState<MetaPage[] | null>(initial ?? null);
  const shown = pages ?? listed.data ?? null;
  const [draft, setDraft] = useState<Record<string, { leads: boolean; formIds: string[] }>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<MetaBackfill | null>(null);

  const choice = (p: MetaPage) => draft[p.pageId] ?? { leads: initial && !p.leads ? p.canLeads && p.status === "active" : p.leads, formIds: p.formIds };
  const set = (p: MetaPage, next: Partial<{ leads: boolean; formIds: string[] }>) =>
    setDraft((d) => ({ ...d, [p.pageId]: { ...choice(p), ...next } }));

  async function run<T>(action: () => Promise<T>) {
    setBusy(true);
    try {
      return await action();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!shown) return;
    const saved = await run(() =>
      api<MetaPagesSaved>(`${base}/pages`, {
        method: "PUT",
        body: JSON.stringify({
          pages: shown.filter((p) => p.status !== "removed").map((p) => ({ pageId: p.pageId, ...choice(p) })),
          backfill: true,
        }),
      }),
    );
    if (saved) {
      setPages(saved.pages);
      setDraft({});
      setResult(saved.backfill);
      toast.success("Saved. New leads from these Pages now come to Janus.");
      onChanged?.();
    }
  }

  async function refresh() {
    const fresh = await run(() => api<MetaPage[]>(`${base}/pages?refresh=true`));
    if (fresh) { setPages(fresh); setDraft({}); }
  }

  async function more() {
    const got = await run(() => api<MetaBackfill>(`${base}/backfill`, { method: "POST" }));
    if (got) { setResult(got); onChanged?.(); }
  }

  if (listed.error && !shown) return <p role="alert" className="text-xs text-danger">{listed.error}</p>;
  if (!shown) return <p role="status" className="text-xs text-muted-foreground">Loading Pages…</p>;
  const active = shown.filter((p) => p.status !== "removed");
  const backfillOpen = active.some((p) => p.leads && !p.backfillDone);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Pages ({active.length})</h4>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void refresh()}>Check Pages and forms again</Button>
      </div>
      {active.length === 0 && (
        <p className="border border-dashed border-border p-3 text-xs text-muted-foreground">
          No Page was shared with Janus. Connect with Facebook again and pick at least one Page.
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {active.map((p) => {
          const c = choice(p);
          return (
            <li key={p.pageId} className={cn("flex flex-col gap-2 border p-3", p.status === "needs_attention" ? "border-warning/60" : "border-border")}>
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={c.leads} disabled={!p.canLeads || busy} onChange={(e) => set(p, { leads: e.target.checked })} />
                <span className="min-w-0">
                  <span className="font-medium">{p.name}</span>
                  {p.instagram && <span className="text-xs text-muted-foreground"> · Instagram {p.instagram}</span>}
                  <span className="block text-xs text-muted-foreground">
                    {!p.canLeads
                      ? "You need the Advertise task on this Page to bring in its leads (Meta Business Suite → Settings → Page access)."
                      : p.leads
                        ? `Sending leads · ${p.backfilled} brought in from the last 90 days${p.backfillDone ? "" : " so far"}`
                        : "Not sending leads"}
                  </span>
                </span>
              </label>
              {p.lastError && <p className="text-xs text-warning">{p.lastError}</p>}
              {c.leads && p.forms.length > 0 && (
                <fieldset className="flex flex-col gap-1 pl-6">
                  <legend className="text-[11px] text-muted-foreground">Forms (none ticked: every form, including new ones)</legend>
                  {p.forms.map((f) => (
                    <label key={f.id} className="flex items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={c.formIds.includes(f.id)}
                        disabled={busy}
                        onChange={(e) => set(p, { formIds: e.target.checked ? [...c.formIds, f.id] : c.formIds.filter((x) => x !== f.id) })}
                      />
                      <span>{f.name || f.id}</span>
                      {f.status && f.status !== "ACTIVE" && <span className="text-muted-foreground">({f.status.toLowerCase()})</span>}
                    </label>
                  ))}
                </fieldset>
              )}
            </li>
          );
        })}
      </ul>
      {active.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={busy} onClick={() => void save()}>{busy ? "Working…" : "Save and bring in leads"}</Button>
          {backfillOpen && <Button size="sm" variant="secondary" disabled={busy} onClick={() => void more()}>Bring in older leads</Button>}
        </div>
      )}
      {result && <p role="status" className="text-xs text-muted-foreground">{result.detail}</p>}
      <p className="text-[11px] leading-relaxed text-muted-foreground">
        Meta keeps leads for 90 days, so older ones cannot be brought in. If a Page uses Leads Access in Meta Business Suite
        (Settings → Leads access), give Janus access there or its leads stay with Meta.
      </p>
    </div>
  );
}
