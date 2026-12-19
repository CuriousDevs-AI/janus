"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Loader2, Pause, Play, Square, UserPlus, Users } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Enrollment, EnrollmentPage, EnrollmentStatus, SequenceDetail } from "@/lib/api/sequences-types";
import { EmptyState } from "@/components/shared/empty-state";
import { FilterChips } from "@/components/shared/stat-tile";
import { SearchInput } from "@/components/shared/search-input";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { AddToSequenceDialog } from "./add-to-sequence-dialog";
import { ENROLLMENT_STATUS, KIND, PAUSE_WORDS, formatWhen } from "./format";

type Filter = "all" | EnrollmentStatus;

function stepText(e: Enrollment): string {
  if (e.status === "completed") return "All steps done";
  if (e.status === "stopped" || e.status === "failed") return e.currentStep ? `Stopped after step ${e.currentStep} of ${e.stepsTotal}` : "Stopped before the first step";
  if (e.waitingOnTask) return `Waiting for the call or task in step ${e.currentStep} to be logged`;
  const kind = e.currentKind ? KIND[e.currentKind].label : "Step";
  return `Next: step ${e.currentStep + 1} of ${e.stepsTotal} · ${kind}`;
}

function why(e: Enrollment): string | null {
  if (e.status === "stopped" || e.status === "failed") return e.stopLabel ?? e.stopReason;
  if (e.status === "paused") return PAUSE_WORDS[e.pauseReason ?? ""] ?? e.pauseReason;
  return null;
}

export function PeopleTab({ seq, onChanged }: { seq: SequenceDetail; onChanged: () => void }) {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [extra, setExtra] = useState<{ path: string; items: Enrollment[]; after: string | null }>({ path: "", items: [], after: null });
  const [more, setMore] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query.trim()), 250);
    return () => clearTimeout(t);
  }, [query]);

  const params = new URLSearchParams({ limit: "50" });
  if (filter !== "all") params.set("status", filter);
  if (debounced) params.set("q", debounced);
  const path = `/sequences/${seq.id}/enrollments?${params}`;
  const page = useApi<EnrollmentPage>(path);
  // Later pages belong to the list they were loaded for; a new filter or search starts again.
  const laterPages = extra.path === path ? extra.items : [];
  const rows = [...(page.data?.items ?? []), ...laterPages];
  const next = laterPages.length ? extra.after : page.data?.nextAfterId ?? null;

  async function loadMore() {
    if (!next) return;
    setMore(true);
    try {
      const got = await api<EnrollmentPage>(`${path}&after_id=${next}`);
      setExtra({ path, items: [...laterPages, ...got.items], after: got.nextAfterId });
    } catch (e) {
      setError(message(e));
    } finally {
      setMore(false);
    }
  }

  async function act(action: "pause" | "resume" | "stop") {
    setBusy(true);
    setError(null);
    try {
      await api(`/sequence-enrollments/bulk`, { method: "POST", body: JSON.stringify({ ids: [...picked], action }) });
      setConfirmStop(false);
      setPicked(new Set());
      setExtra({ path: "", items: [], after: null });
      page.reload();
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const live = rows.filter((r) => picked.has(r.id));
  const allPicked = rows.length > 0 && rows.filter((r) => r.canChange).every((r) => picked.has(r.id));

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <FilterChips<Filter>
          label="Show"
          value={filter}
          onChange={(value) => {
            setFilter(value);
            setPicked(new Set());
          }}
          options={[
            { value: "all", label: "Everyone", count: seq.counts.enrolled },
            { value: "active", label: "Running", count: seq.counts.active },
            { value: "paused", label: "Paused", count: seq.counts.paused, tone: "warning" },
            { value: "completed", label: "Finished", count: seq.counts.completed },
            { value: "stopped", label: "Stopped", count: seq.counts.stopped },
          ]}
        />
        <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
          <SearchInput value={query} onChange={(value) => { setQuery(value); setPicked(new Set()); }} placeholder="Search people" className="flex-1 sm:w-56" />
          {seq.canEnroll && (
            <Button onClick={() => setAdding(true)}>
              <UserPlus />
              Add people
            </Button>
          )}
        </div>
      </div>
      {!seq.canEnroll && seq.status === "draft" && <p className="text-xs text-muted-foreground">Turn the sequence on to add people.</p>}

      {picked.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 border border-border bg-surface-2 px-3 py-2 text-xs">
          <span className="font-medium">{picked.size} chosen</span>
          <Button size="sm" variant="secondary" disabled={busy || !live.some((r) => r.status === "active")} onClick={() => void act("pause")}><Pause />Pause</Button>
          <Button size="sm" variant="secondary" disabled={busy || !live.some((r) => r.status === "paused")} onClick={() => void act("resume")}><Play />Resume</Button>
          <Button size="sm" variant="destructive" disabled={busy} onClick={() => setConfirmStop(true)}><Square />Stop</Button>
          <button type="button" className="ml-auto text-muted-foreground hover:text-foreground" onClick={() => setPicked(new Set())}>Clear</button>
        </div>
      )}
      {error && <p role="alert" className="text-xs text-danger">{error}</p>}

      {page.error ? (
        <p className="border border-danger/30 bg-danger-muted p-3 text-[13px] text-danger">People could not be loaded: {page.error}</p>
      ) : page.loading && !rows.length ? (
        <div className="flex flex-col gap-2" aria-busy>{[0, 1, 2].map((i) => <div key={i} className="h-12 animate-pulse border border-border bg-surface-2" />)}</div>
      ) : rows.length === 0 ? (
        <EmptyState
          icon={Users}
          title={debounced || filter !== "all" ? "Nobody here" : "No one is in this sequence yet"}
          description={debounced || filter !== "all" ? undefined : "Add people here, or choose leads in the Leads list and use “Add to sequence”."}
        />
      ) : (
        <>
          <div className="hidden overflow-x-auto border border-border md:block">
            <table className="w-full text-[13px]">
              <thead className="bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="w-8 px-3 py-2">
                    <Checkbox aria-label="Choose everyone shown" checked={allPicked} onCheckedChange={(v) => setPicked(v ? new Set(rows.filter((r) => r.canChange).map((r) => r.id)) : new Set())} />
                  </th>
                  <th className="px-3 py-2 font-medium">Person</th>
                  <th className="px-3 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium">Where they are</th>
                  <th className="px-3 py-2 font-medium">Next</th>
                  <th className="px-3 py-2 font-medium">Owner</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={e.id} className="border-t border-border align-top">
                    <td className="px-3 py-2.5">
                      <Checkbox aria-label={`Choose ${e.leadName}`} disabled={!e.canChange} checked={picked.has(e.id)} onCheckedChange={(v) => setPicked((c) => { const n = new Set(c); if (v) n.add(e.id); else n.delete(e.id); return n; })} />
                    </td>
                    <td className="px-3 py-2.5">
                      <Link href={`/leads/${e.leadId}`} className="font-medium hover:underline">{e.leadName}</Link>
                      {e.company && <p className="text-xs text-muted-foreground">{e.company}</p>}
                    </td>
                    <td className="px-3 py-2.5">
                      <Badge variant={ENROLLMENT_STATUS[e.status].tone}>{ENROLLMENT_STATUS[e.status].label}</Badge>
                      {why(e) && <p className="mt-1 text-xs text-muted-foreground">{why(e)}</p>}
                    </td>
                    <td className="px-3 py-2.5 text-xs">
                      {stepText(e)}
                      {e.version !== seq.version && <p className="text-muted-foreground">Version {e.version}</p>}
                    </td>
                    <td className="px-3 py-2.5 text-xs tabular-nums">{e.status === "active" && !e.waitingOnTask ? formatWhen(e.nextStepAt) : "—"}</td>
                    <td className="px-3 py-2.5 text-xs">{e.ownerName ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul className="flex flex-col gap-2 md:hidden">
            {rows.map((e) => (
              <li key={e.id} className="flex items-start gap-3 border border-border bg-surface p-3">
                <Checkbox className="mt-0.5" aria-label={`Choose ${e.leadName}`} disabled={!e.canChange} checked={picked.has(e.id)} onCheckedChange={(v) => setPicked((c) => { const n = new Set(c); if (v) n.add(e.id); else n.delete(e.id); return n; })} />
                <div className="min-w-0 flex-1 text-[13px]">
                  <div className="flex items-start justify-between gap-2">
                    <Link href={`/leads/${e.leadId}`} className="truncate font-medium">{e.leadName}</Link>
                    <Badge variant={ENROLLMENT_STATUS[e.status].tone}>{ENROLLMENT_STATUS[e.status].label}</Badge>
                  </div>
                  <p className="text-xs text-muted-foreground">{stepText(e)}</p>
                  {why(e) && <p className="text-xs text-muted-foreground">{why(e)}</p>}
                  {e.status === "active" && !e.waitingOnTask && <p className="text-xs">Next: {formatWhen(e.nextStepAt)}</p>}
                </div>
              </li>
            ))}
          </ul>
          {next && (
            <Button variant="secondary" className="self-center" onClick={() => void loadMore()} disabled={more}>
              {more && <Loader2 className="animate-spin" />}Show more
            </Button>
          )}
          <p className="text-xs text-muted-foreground">Showing {rows.length} of {page.data?.total ?? rows.length}. Times are India time.</p>
        </>
      )}

      <AddToSequenceDialog
        open={adding}
        onOpenChange={setAdding}
        sequence={{ id: seq.id, name: seq.name }}
        onDone={() => {
          page.reload();
          onChanged();
        }}
      />
      <Dialog open={confirmStop} onOpenChange={setConfirmStop}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Stop the sequence for {picked.size} {picked.size === 1 ? "person" : "people"}?</DialogTitle>
            <DialogDescription>No more messages, calls or tasks from this sequence go to them. Calls and tasks already given out stay in Activities.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setConfirmStop(false)}>Cancel</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void act("stop")}>{busy ? "Stopping…" : "Stop"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
