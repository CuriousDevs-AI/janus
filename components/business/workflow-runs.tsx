"use client";

import * as React from "react";
import Link from "next/link";
import { ChevronDown, Download, Loader2, Network, RotateCcw, Square, ThumbsDown, ThumbsUp } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { when, type WorkflowRun } from "@/lib/api/automations-types";
import { AiLog } from "@/components/business/workflow-ai-forms";

const STATUS: Record<string, { label: string; tone: "success" | "danger" | "warning" | "neutral" | "info" }> = {
  completed: { label: "Done", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  refused: { label: "Refused", tone: "danger" },
  queued: { label: "Starting", tone: "info" },
  approved: { label: "Approved, starting", tone: "info" },
  waiting: { label: "Waiting", tone: "warning" },
  pending_approval: { label: "Needs approval", tone: "warning" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  rejected: { label: "Turned down", tone: "neutral" },
  // The record belonged to another team than the person the workflow runs as.
  skipped: { label: "Skipped", tone: "neutral" },
};
const STEP_TONE: Record<string, string> = { done: "text-success", approved: "text-success", failed: "text-danger", refused: "text-danger", waiting: "text-warning", retried: "text-muted-foreground line-through", cancelled: "text-muted-foreground", rejected: "text-muted-foreground", skipped: "text-muted-foreground" };
const FILTERS: [string, string][] = [["", "All runs"], ["failed", "Failed"], ["waiting", "Not finished"], ["pending_approval", "Needs approval"], ["completed", "Done"], ["cancelled", "Cancelled"], ["rejected", "Turned down"]];

export function runStatus(status: string) { return STATUS[status] ?? { label: status.replaceAll("_", " "), tone: "neutral" as const }; }

function duration(run: WorkflowRun) {
  if (!run.completedAt) return null;
  const ms = Date.parse(run.completedAt) - Date.parse(run.createdAt);
  if (!Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1000) return "under a second";
  const minutes = Math.round(ms / 60000);
  return ms < 60000 ? `${Math.round(ms / 1000)} s` : minutes < 120 ? `${minutes} min` : `${Math.round(minutes / 60)} h`;
}

function csv(runs: WorkflowRun[]) {
  const cell = (value: unknown) => `"${String(value ?? "").replaceAll('"', '""')}"`;
  const rows = [["Run", "Started", "Finished", "Status", "Version", "Record", "Acted as", "Error"], ...runs.map((run) => [run.id, run.createdAt, run.completedAt ?? "", runStatus(run.status).label, run.version ?? "", run.subject ?? "", run.actedAs ?? "", run.error ?? ""])];
  return rows.map((row) => row.map(cell).join(",")).join("\n");
}

/**
 * A workflow's runs, newest first: what each was about, the version it ran, who it acted as and
 * what each step did. Failed runs can be retried from the failed step; runs that have not finished
 * can be cancelled; runs waiting for approval can be approved or turned down.
 */
export function WorkflowRuns({ workflowId, onChanged, onShowOnCanvas }: { workflowId: string; onChanged?: () => void; onShowOnCanvas?: (run: WorkflowRun) => void }) {
  const session = useSession();
  const canApprove = session.permissions.includes("*") || session.permissions.includes("approvals:manage");
  const [status, setStatus] = React.useState("");
  const [from, setFrom] = React.useState("");
  const [to, setTo] = React.useState("");
  const [runs, setRuns] = React.useState<WorkflowRun[]>([]);
  const [more, setMore] = React.useState(false);
  const [loadedFor, setLoadedFor] = React.useState<string | null>(null);
  const [paging, setPaging] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [rejecting, setRejecting] = React.useState<WorkflowRun | null>(null);
  const PAGE = 50;

  const filters = React.useMemo(() => {
    const query = new URLSearchParams({ limit: String(PAGE) });
    if (status) query.set("status", status);
    if (from) query.set("from", from);
    if (to) query.set("to", to);
    return query.toString();
  }, [status, from, to]);
  const loading = loadedFor !== filters;
  const fetchPage = React.useCallback((before?: string) => api<WorkflowRun[]>(`/business/automations/${workflowId}/runs?${filters}${before ? `&before=${before}` : ""}`), [workflowId, filters]);
  // While a run has not finished, look again every few seconds so it moves on by itself.
  const [tick, setTick] = React.useState(0);
  const unfinished = runs.some((run) => ["queued", "approved", "waiting"].includes(run.status));
  React.useEffect(() => {
    if (!unfinished) return;
    const timer = window.setInterval(() => setTick((value) => value + 1), 5000);
    return () => window.clearInterval(timer);
  }, [unfinished]);
  // The first page, again whenever the filters change.
  React.useEffect(() => {
    let live = true;
    fetchPage().then((page) => { if (!live) return; setRuns(page); setMore(page.length === PAGE); setError(null); setLoadedFor(filters); })
      .catch((problem) => { if (live) { setError(message(problem)); setLoadedFor(filters); } });
    return () => { live = false; };
  }, [fetchPage, filters, tick]);
  const older = async () => {
    setPaging(true);
    try { const page = await fetchPage(runs[runs.length - 1]?.id); setRuns((current) => [...current, ...page]); setMore(page.length === PAGE); }
    catch (problem) { toast.error(message(problem)); } finally { setPaging(false); }
  };

  const act = async (run: WorkflowRun, verb: "retry" | "cancel" | "approve" | "reject", body?: unknown) => {
    setBusy(run.id + verb);
    try {
      const updated = await api<WorkflowRun>(`/business/automations/executions/${run.id}/${verb}`, { method: "POST", body: body ? JSON.stringify(body) : undefined });
      setRuns((current) => current.map((item) => (item.id === run.id ? updated : item)));
      toast.success({ retry: "Retrying from the failed step. Janus carries it on now.", cancel: "Run cancelled. Steps already done stay done.", approve: "Approved. Janus carries it on now.", reject: "Turned down. Nothing after the approval happens." }[verb]);
      onChanged?.();
    } catch (problem) { toast.error(message(problem)); } finally { setBusy(null); }
  };

  const download = () => {
    const url = URL.createObjectURL(new Blob([csv(runs)], { type: "text/csv" }));
    const link = document.createElement("a");
    link.href = url; link.download = `workflow-${workflowId}-runs.csv`; link.click();
    URL.revokeObjectURL(url);
  };

  return <section aria-label="Runs" className="grid gap-4">
    <div className="flex flex-wrap items-end gap-2">
      <div className="grid gap-1"><Label htmlFor="runs-status" className="text-[11px]">Show</Label><select id="runs-status" value={status} onChange={(event) => setStatus(event.target.value)} className="h-9 border border-input bg-surface px-3 text-sm">{FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
      <div className="grid gap-1"><Label htmlFor="runs-from" className="text-[11px]">From</Label><Input id="runs-from" type="date" value={from} onChange={(event) => setFrom(event.target.value)} className="h-9 w-[150px]" /></div>
      <div className="grid gap-1"><Label htmlFor="runs-to" className="text-[11px]">To</Label><Input id="runs-to" type="date" value={to} onChange={(event) => setTo(event.target.value)} className="h-9 w-[150px]" /></div>
      <Button size="sm" variant="secondary" className="ml-auto" disabled={!runs.length} onClick={download}><Download className="size-3.5" />Download CSV</Button>
    </div>
    {error ? <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">Runs could not be loaded: {error}</p>
      : loading && !runs.length ? <p className="py-8 text-sm text-muted-foreground"><Loader2 className="mr-2 inline size-4 animate-spin" />Loading runs…</p>
      : !runs.length ? <div className="border border-dashed border-border px-4 py-10 text-center text-sm text-muted-foreground">{status || from || to ? "No runs match these filters." : "No runs yet. Once it is published and switched on, each run shows here with what every step did. Tests are not runs, so they are not listed."}</div>
      : <ul className="divide-y divide-border border border-border bg-surface">{runs.map((run) => {
        const s = runStatus(run.status);
        const expanded = open === run.id;
        const length = duration(run);
        return <li key={run.id}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2.5 text-sm">
            <button type="button" onClick={() => setOpen(expanded ? null : run.id)} aria-expanded={expanded} className="flex min-w-0 flex-1 items-center gap-2 text-left">
              <ChevronDown className={`size-4 shrink-0 text-muted-foreground transition-transform ${expanded ? "" : "-rotate-90"}`} aria-hidden />
              <Badge variant={s.tone}>{s.label}</Badge>
              <span className="min-w-0 truncate font-medium">{run.subject ?? "Run"}</span>
            </button>
            <span className="text-xs text-muted-foreground">{when(run.createdAt)}{run.version ? ` · v${run.version}` : ""}{run.actedAs ? ` · as ${run.actedAs}` : ""}{length ? ` · ${length}` : ""}</span>
            <span className="flex gap-1.5">
              {run.status === "failed" && <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void act(run, "retry")}>{busy === run.id + "retry" ? <Loader2 className="size-3.5 animate-spin" /> : <RotateCcw className="size-3.5" />}Retry</Button>}
              {run.status === "pending_approval" && canApprove && <>
                <Button size="sm" disabled={busy !== null} onClick={() => void act(run, "approve")}><ThumbsUp className="size-3.5" />Approve</Button>
                <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => setRejecting(run)}><ThumbsDown className="size-3.5" />Turn down</Button>
              </>}
              {["queued", "approved", "waiting", "pending_approval"].includes(run.status) && <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void act(run, "cancel")}><Square className="size-3.5" />Cancel</Button>}
            </span>
          </div>
          {(run.error || run.status === "waiting") && !expanded && <p className={`px-3 pb-2.5 pl-9 text-xs ${run.error ? "text-danger" : "text-muted-foreground"}`}>{run.error ?? `Carries on ${when(run.wakeAt)}`}</p>}
          {expanded && <div className="border-t border-border bg-surface-2 px-3 py-3 pl-9">
            {(run.link || (onShowOnCanvas && run.steps.length > 0)) && <p className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
              {run.link && <Link className="text-accent hover:underline" href={run.link}>Open {run.subject?.split(":")[0]?.toLowerCase() ?? "the record"}</Link>}
              {onShowOnCanvas && run.steps.length > 0 && <button type="button" className="inline-flex items-center gap-1 text-accent hover:underline" onClick={() => onShowOnCanvas(run)}><Network className="size-3.5" aria-hidden />Show on the canvas</button>}
            </p>}
            {!run.steps.length ? <p className="text-xs text-muted-foreground">{run.error ?? "No step has run yet."}</p> : <ol className="grid gap-1.5">{run.steps.map((step, index) => <li key={`${step.path}-${index}`} className="text-xs">
              <span className="font-medium">{step.label ?? `Step ${step.index + 1}`}</span> <span className="text-muted-foreground">· {step.title ?? step.action.replaceAll("_", " ")}</span>
              <span className={`ml-1.5 ${STEP_TONE[step.status] ?? ""}`}>{step.status === "retried" ? "failed, then retried" : step.status}</span>
              {(step.detail || step.error) && <p className={`mt-0.5 ${step.error && step.status !== "retried" ? "text-danger" : "text-muted-foreground"}`}>{step.error?.message ?? step.detail}{step.until ? ` (until ${when(step.until)})` : ""}</p>}
              <AiLog step={step} />
            </li>)}</ol>}
            {run.error && <p className="mt-2 text-xs text-danger">{run.error}</p>}
            <p className="mt-2 text-[11px] text-muted-foreground">Steps that finished before a failure stay done; Retry carries on from the failed step without repeating them.</p>
          </div>}
        </li>;
      })}</ul>}
    {more && <Button variant="secondary" size="sm" className="justify-self-center" disabled={paging} onClick={() => void older()}>{paging && <Loader2 className="size-3.5 animate-spin" />}Show older runs</Button>}
    {rejecting && <TurnDownDialog onClose={() => setRejecting(null)} onTurnDown={(reason) => { const run = rejecting; setRejecting(null); void act(run, "reject", { reason }); }} />}
  </section>;
}

/** Turning down a run waiting for approval: one dialog wherever it is decided, with the reason
 * kept on the run. */
export function TurnDownDialog({ onClose, onTurnDown }: { onClose: () => void; onTurnDown: (reason: string) => void }) {
  const [reason, setReason] = React.useState("");
  return <Dialog open onOpenChange={(value) => { if (!value) onClose(); }}>
    <DialogContent>
      <DialogHeader><DialogTitle>Turn down this run?</DialogTitle><DialogDescription>Nothing after the approval step happens. Steps already done stay done.</DialogDescription></DialogHeader>
      <div className="grid gap-1.5"><Label htmlFor="reject-reason">Why (optional, kept on the run)</Label><Textarea id="reject-reason" value={reason} maxLength={500} onChange={(event) => setReason(event.target.value)} /></div>
      <DialogFooter><Button variant="secondary" onClick={onClose}>Keep waiting</Button><Button onClick={() => onTurnDown(reason.trim())}>Turn down</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
