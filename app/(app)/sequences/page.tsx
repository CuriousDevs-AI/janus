"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ListChecks, Lock, Plus, RefreshCw, Workflow } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { SequenceDetail, SequenceListItem, SequenceStatus } from "@/lib/api/sequences-types";
import { PageHeader } from "@/components/shared/page-header";
import { SearchInput } from "@/components/shared/search-input";
import { EmptyState } from "@/components/shared/empty-state";
import { FilterChips } from "@/components/shared/stat-tile";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { SEQUENCE_STATUS, percent } from "@/components/crm/sequences/format";
import { StepIcons } from "@/components/crm/sequences/step-icons";
import { formatRelativeTime } from "@/lib/utils";

type Filter = "all" | SequenceStatus;

export default function SequencesPage() {
  const session = useSession();
  const router = useRouter();
  const manages = can(session, "sequences:manage");
  const writes = can(session, "leads:write");
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const current = useApi<SequenceListItem[]>("/sequences");
  const archived = useApi<SequenceListItem[]>(filter === "archived" ? "/sequences?status=archived" : null);
  const queue = useApi<unknown[]>("/sequences/queue");
  const [creating, setCreating] = useState(false);

  const rows = useMemo(() => {
    const source = filter === "archived" ? archived.data ?? [] : (current.data ?? []).filter((s) => filter === "all" || s.status === filter);
    const q = query.trim().toLowerCase();
    return q ? source.filter((s) => `${s.name} ${s.description}`.toLowerCase().includes(q)) : source;
  }, [filter, archived.data, current.data, query]);

  const counts = useMemo(() => {
    const all = current.data ?? [];
    return { all: all.length, active: all.filter((s) => s.status === "active").length, draft: all.filter((s) => s.status === "draft").length, paused: all.filter((s) => s.status === "paused").length };
  }, [current.data]);

  const loading = filter === "archived" ? archived.loading : current.loading;
  const error = filter === "archived" ? archived.error : current.error;
  const waiting = queue.data?.length ?? 0;

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        title="Sequences"
        description="A series of WhatsApp messages, emails and calls a lead goes through, sent in your working hours (India time) and stopped as soon as they reply."
        actions={
          <>
            <Button asChild variant="secondary">
              <Link href="/sequences/queue">
                <ListChecks />
                My calls & tasks{waiting ? ` · ${waiting}` : ""}
              </Link>
            </Button>
            {writes && (
              <Button onClick={() => setCreating(true)}>
                <Plus />
                New sequence
              </Button>
            )}
          </>
        }
      />
      <div className="flex flex-col gap-4 px-4 pb-8 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <FilterChips<Filter>
            label="Show"
            value={filter}
            onChange={setFilter}
            options={[
              { value: "all", label: "All", count: counts.all },
              { value: "active", label: "Active", count: counts.active },
              { value: "draft", label: "Drafts", count: counts.draft },
              { value: "paused", label: "Paused", count: counts.paused },
              { value: "archived", label: "Archived" },
            ]}
          />
          <div className="w-full sm:w-64">
            <SearchInput value={query} onChange={setQuery} placeholder="Search sequences" />
          </div>
        </div>

        {error ? (
          <div className="flex items-center justify-between gap-3 border border-danger/30 bg-danger-muted p-3 text-[13px] text-danger">
            <span>Sequences could not be loaded: {error}</span>
            <Button size="sm" variant="secondary" onClick={() => (filter === "archived" ? archived.reload() : current.reload())}>
              <RefreshCw />
              Try again
            </Button>
          </div>
        ) : loading && !rows.length ? (
          <div className="flex flex-col gap-2" aria-busy>
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-16 animate-pulse border border-border bg-surface-2" />
            ))}
          </div>
        ) : rows.length === 0 ? (
          <EmptyState
            icon={Workflow}
            title={query ? "No sequence matches that search" : filter === "archived" ? "Nothing archived" : filter === "all" ? "No sequences yet" : `No ${SEQUENCE_STATUS[filter as SequenceStatus].label.toLowerCase()} sequences`}
            description={filter === "all" && !query ? "Start with a WhatsApp welcome, a call the next day and an email after three days. You choose the steps; Janus sends them on time." : undefined}
            action={filter === "all" && !query && writes ? <Button onClick={() => setCreating(true)}><Plus />New sequence</Button> : undefined}
          />
        ) : (
          <>
            <div className="hidden overflow-x-auto border border-border md:block">
              <table className="w-full text-[13px]">
                <thead className="bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 font-medium">Sequence</th>
                    <th className="px-3 py-2 font-medium">Steps</th>
                    <th className="px-3 py-2 font-medium">Status</th>
                    <th className="px-3 py-2 text-right font-medium">Running</th>
                    <th className="px-3 py-2 text-right font-medium">WhatsApp sent</th>
                    <th className="px-3 py-2 text-right font-medium">Emails sent</th>
                    <th className="px-3 py-2 text-right font-medium">Calls & tasks</th>
                    <th className="px-3 py-2 text-right font-medium">Replied</th>
                    <th className="px-3 py-2 text-right font-medium">Stopped</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((s) => (
                    <tr key={s.id} className="cursor-pointer border-t border-border hover:bg-surface-2" onClick={() => router.push(`/sequences/${s.id}`)}>
                      <td className="max-w-80 px-3 py-2.5">
                        <Link href={`/sequences/${s.id}`} className="flex items-center gap-1.5 font-medium hover:underline" onClick={(e) => e.stopPropagation()}>
                          <span className="truncate">{s.name}</span>
                          {s.visibility === "private" && <Lock className="size-3 shrink-0 text-muted-foreground" aria-label="Private" />}
                        </Link>
                        <p className="truncate text-xs text-muted-foreground">
                          {s.ownerName ? `${s.ownerName} · ` : ""}updated {formatRelativeTime(s.updatedAt)}
                        </p>
                      </td>
                      <td className="px-3 py-2.5"><StepIcons kinds={s.stepKinds} /></td>
                      <td className="px-3 py-2.5"><Badge variant={SEQUENCE_STATUS[s.status].tone}>{SEQUENCE_STATUS[s.status].label}</Badge></td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.active}</td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.whatsappSent}</td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.emailSent}</td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.tasksCreated}</td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.replied} <span className="text-muted-foreground">({percent(s.counts.replied, s.counts.enrolled)})</span></td>
                      <td className="px-3 py-2.5 text-right tabular-nums">{s.counts.stopped}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <ul className="flex flex-col gap-2 md:hidden">
              {rows.map((s) => (
                <li key={s.id}>
                  <Link href={`/sequences/${s.id}`} className="flex flex-col gap-2 border border-border bg-surface p-3 active:bg-surface-2">
                    <span className="flex items-start justify-between gap-2">
                      <span className="flex min-w-0 items-center gap-1.5 text-[14px] font-medium">
                        <span className="truncate">{s.name}</span>
                        {s.visibility === "private" && <Lock className="size-3 shrink-0 text-muted-foreground" aria-label="Private" />}
                      </span>
                      <Badge variant={SEQUENCE_STATUS[s.status].tone}>{SEQUENCE_STATUS[s.status].label}</Badge>
                    </span>
                    <StepIcons kinds={s.stepKinds} />
                    <span className="grid grid-cols-4 gap-2 text-xs">
                      <Figure label="Running" value={s.counts.active} />
                      <Figure label="Sent" value={s.counts.whatsappSent + s.counts.emailSent} />
                      <Figure label="Replied" value={s.counts.replied} />
                      <Figure label="Stopped" value={s.counts.stopped} />
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      <NewSequenceDialog open={creating} onOpenChange={setCreating} manages={manages} onCreated={(seq) => router.push(`/sequences/${seq.id}`)} />
    </div>
  );
}

function Figure({ label, value }: { label: string; value: number }) {
  return (
    <span className="flex flex-col">
      <span className="text-[10px] uppercase tracking-wide text-muted-foreground">{label}</span>
      <span className="font-medium tabular-nums">{value}</span>
    </span>
  );
}

function NewSequenceDialog({ open, onOpenChange, manages, onCreated }: { open: boolean; onOpenChange: (open: boolean) => void; manages: boolean; onCreated: (seq: SequenceDetail) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [visibility, setVisibility] = useState<"company" | "private">(manages ? "company" : "private");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function create() {
    if (!name.trim()) {
      setError("Give the sequence a name.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const made = await api<SequenceDetail>("/sequences", { method: "POST", body: JSON.stringify({ name: name.trim(), description: description.trim(), visibility }) });
      setName("");
      setDescription("");
      onOpenChange(false);
      onCreated(made);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>New sequence</DialogTitle>
          <DialogDescription>It starts as a draft. Add the steps next, then turn it on.</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void create();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="seq-name">Name</Label>
            <Input id="seq-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. IndiaMART enquiry follow-up" maxLength={200} autoFocus />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="seq-desc">What it is for (optional)</Label>
            <Textarea id="seq-desc" value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={2000} />
          </div>
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1 text-[13px] font-medium">Who can use it</legend>
            <label className={`flex items-start gap-2 text-[13px] ${manages ? "" : "opacity-50"}`}>
              <input type="radio" name="visibility" className="mt-1" disabled={!manages} checked={visibility === "company"} onChange={() => setVisibility("company")} />
              <span>The whole team<span className="block text-xs text-muted-foreground">{manages ? "Everyone in sales can add their leads to it." : "Only people who manage sequences can share one with the team."}</span></span>
            </label>
            <label className="flex items-start gap-2 text-[13px]">
              <input type="radio" name="visibility" className="mt-1" checked={visibility === "private"} onChange={() => setVisibility("private")} />
              <span>Only me<span className="block text-xs text-muted-foreground">A private sequence for your own leads.</span></span>
            </label>
          </fieldset>
          {error && <p role="alert" className="text-xs text-danger">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy}>{busy ? "Creating…" : "Create and add steps"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
