"use client";

import * as React from "react";
import { Check, Clock, GitBranch, Loader2, MessageSquare, SquareCheckBig, ThumbsDown, ThumbsUp, UserCheck, Zap } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { TurnDownDialog } from "@/components/business/workflow-runs";
import { triggerWords } from "@/components/business/workflow-trigger-form";
import { readable } from "@/components/business/step-config-form";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { walkSteps, normalizeSteps, when, type AutomationCatalog, type WorkflowRun, type WorkflowStep } from "@/lib/api/automations-types";

/** A ready-made workflow from GET /business/automation-templates: it runs as it is once the person
 * picks what it `needs`: the Team Chat channel it posts in, the project it adds tasks to, or the
 * person it gives leads to. */
export type WorkflowStarter = { id: string; name: string; description: string; trigger?: Record<string, unknown>; steps?: unknown[]; modules?: string[]; needs?: string[] };

/** What a workflow's trigger is, in words. */
export const whenItStarts = (trigger?: Record<string, unknown>, catalog?: AutomationCatalog | null) => triggerWords(trigger ?? {}, catalog);

function starterIcon(item: WorkflowStarter) {
  const steps = normalizeSteps(item.steps);
  if (steps.some((step) => step.action === "condition")) return GitBranch;
  if (steps.some((step) => step.action === "wait")) return Clock;
  if (item.needs?.includes("owner")) return UserCheck;
  if (item.needs?.includes("project")) return SquareCheckBig;
  return MessageSquare;
}

/** The ready-made workflows as cards, each opening its short set-up. */
export function StarterCards({ starters, catalog, onPick }: { starters: WorkflowStarter[]; catalog?: AutomationCatalog | null; onPick: (starter: WorkflowStarter) => void }) {
  return <div className="grid gap-3 sm:grid-cols-2">{starters.map((item) => {
    const Icon = starterIcon(item);
    return <article key={item.id} className="flex flex-col border border-border bg-surface p-4">
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center bg-accent-muted text-accent"><Icon className="size-3.5" aria-hidden /></span>
        <div className="min-w-0"><h3 className="text-sm font-semibold">{item.name}</h3><p className="mt-1 text-xs leading-5 text-muted-foreground">{item.description}</p></div>
      </div>
      <p className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-foreground"><Zap className="size-3" aria-hidden />{whenItStarts(item.trigger, catalog)}</p>
      <Button size="sm" className="mt-3 self-start" onClick={() => onPick(item)}>Set up</Button>
    </article>;
  })}</div>;
}

type Channel = { id: string; kind: string; name: string | null; joined: boolean };
type Project = { external_key: string; name: string; status: string };
type Member = { user_id: string; name: string };

function fill(steps: WorkflowStep[], patch: (step: WorkflowStep) => WorkflowStep): WorkflowStep[] {
  return steps.map((step) => {
    const next = patch(step);
    return next.action === "condition" ? { ...next, yes: fill(next.yes ?? [], patch), no: fill(next.no ?? [], patch) } : next;
  });
}

/**
 * One or two questions, then the workflow is made and, if the person wants, published and switched
 * on. A post goes out as the person, so only channels they have joined are offered; a task needs a
 * project; a lead needs someone to go to.
 */
export function StarterSetup({ starter, catalog, onClose, onDone }: { starter: WorkflowStarter; catalog?: AutomationCatalog | null; onClose: () => void; onDone: (id: string) => void }) {
  const wantsChannel = starter.needs?.includes("channel") ?? false;
  const wantsProject = starter.needs?.includes("project") ?? false;
  const wantsOwner = starter.needs?.includes("owner") ?? false;
  const channels = useApi<Channel[]>(wantsChannel ? "/team/channels" : null);
  const projects = useApi<Project[]>(wantsProject ? "/project-records" : null);
  const members = useApi<Member[]>(wantsOwner ? "/members/directory" : null);
  const joined = (channels.data ?? []).filter((item) => item.kind === "channel" && item.joined && item.name);
  const open = (projects.data ?? []).filter((item) => !["completed", "cancelled", "closed", "archived"].includes(item.status));
  const [channel, setChannel] = React.useState("");
  const [project, setProject] = React.useState("");
  const [owner, setOwner] = React.useState("");
  const [saving, setSaving] = React.useState<"on" | "draft" | null>(null);
  const chosenChannel = channel || joined[0]?.name || "";
  const chosenProject = project || open[0]?.external_key || "";
  const ready = (!wantsChannel || Boolean(chosenChannel)) && (!wantsProject || Boolean(chosenProject)) && (!wantsOwner || Boolean(owner));
  const loading = channels.loading || projects.loading || members.loading;
  const steps = normalizeSteps(starter.steps);

  const create = async (switchOn: boolean) => {
    setSaving(switchOn ? "on" : "draft");
    try {
      const actions = fill(steps, (step) => ({
        ...step,
        config: {
          ...step.config,
          ...(wantsChannel && step.action === "send_notification" ? { channel: chosenChannel } : {}),
          ...(wantsProject && step.action === "create_task" ? { project: chosenProject } : {}),
          ...(wantsOwner && step.action === "assign_owner" ? { ownerId: owner } : {}),
        },
      }));
      // An alert or a task for each lead is no use if each one first waits for an approval.
      const created = await api<{ id: string }>("/business/automations", { method: "POST", body: JSON.stringify({ name: starter.name, description: starter.description, trigger: starter.trigger ?? { type: "manual" }, actions, requiresApproval: false }) });
      if (switchOn) await api(`/business/automations/${created.id}/on`, { method: "POST" });
      toast.success(switchOn ? `"${starter.name}" is on (v1). It runs as you.` : `"${starter.name}" saved as a draft, switched off.`);
      onDone(created.id);
    } catch (error) { toast.error(message(error)); setSaving(null); }
  };

  const select = "h-9 border border-input bg-surface-2 px-2 text-sm";
  return <Dialog open onOpenChange={(value) => { if (!value) onClose(); }}>
    <DialogContent className="max-w-md">
      <DialogHeader><DialogTitle>{starter.name}</DialogTitle><DialogDescription>{starter.description}</DialogDescription></DialogHeader>
      <div className="grid gap-4">
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground"><Zap className="size-3.5" aria-hidden />{whenItStarts(starter.trigger, catalog)}</p>
        {wantsChannel && <div className="grid gap-1.5"><Label htmlFor="starter-channel">Post in</Label>
          {loading ? <p className="text-xs text-muted-foreground">Loading your channels…</p>
            : channels.error ? <p className="text-xs text-danger">{channels.error}</p>
            : joined.length ? <select id="starter-channel" value={chosenChannel} onChange={(event) => setChannel(event.target.value)} className={select}>{joined.map((item) => <option key={item.id} value={item.name!}>#{item.name}</option>)}</select>
            : <p className="text-xs text-muted-foreground">You have not joined a Team Chat channel. Create or join one in Team Chat first; posts go out as you.</p>}
        </div>}
        {wantsProject && <div className="grid gap-1.5"><Label htmlFor="starter-project">Add tasks to</Label>
          {loading ? <p className="text-xs text-muted-foreground">Loading your projects…</p>
            : projects.error ? <p className="text-xs text-danger">{projects.error}</p>
            : open.length ? <select id="starter-project" value={chosenProject} onChange={(event) => setProject(event.target.value)} className={select}>{open.map((item) => <option key={item.external_key} value={item.external_key}>{item.name}</option>)}</select>
            : <p className="text-xs text-muted-foreground">There is no open project to add tasks to. Create one in Projects &amp; Delivery first, for example &quot;Sales follow-ups&quot;.</p>}
        </div>}
        {wantsOwner && <div className="grid gap-1.5"><Label htmlFor="starter-owner">Give leads to</Label>
          {loading ? <p className="text-xs text-muted-foreground">Loading your team…</p>
            : <select id="starter-owner" value={owner} onChange={(event) => setOwner(event.target.value)} className={select}><option value="">Choose a team member</option>{(members.data ?? []).map((item) => <option key={item.user_id} value={item.user_id}>{item.name}</option>)}</select>}
        </div>}
        <ol className="grid gap-1 bg-surface-2 p-3 text-xs">{walkSteps(steps).map(([path, step]) => {
          const text = String(step.config.message ?? step.config.subject ?? step.config.title ?? "");
          const depth = path.filter((part) => typeof part === "string").length;
          return <li key={path.join(".")} style={{ paddingLeft: depth * 14 }}>{path.length > 1 ? `${path[path.length - 2] === "yes" ? "If yes" : "If no"}: ` : ""}<span className="font-medium">{step.title}</span>{text ? <span className="text-muted-foreground">: {readable(text)}</span> : null}</li>;
        })}</ol>
      </div>
      <DialogFooter>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="secondary" disabled={!ready || saving !== null} onClick={() => void create(false)}>{saving === "draft" && <Loader2 className="size-3.5 animate-spin" />}Save as a draft</Button>
        <Button disabled={!ready || saving !== null} onClick={() => void create(true)}>{saving === "on" ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}Switch it on</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** Runs that wait for someone to approve them before carrying on. */
export function RunsWaiting({ runs, names, canApprove, onChanged, focus, max = 5 }: { runs: WorkflowRun[]; names: Map<string, string>; canApprove: boolean; onChanged: () => void; focus?: string | null; max?: number }) {
  // The run a bell notification opened comes first, marked.
  const waiting = runs.filter((run) => run.status === "pending_approval").sort((a, b) => Number(b.id === focus) - Number(a.id === focus));
  const [busy, setBusy] = React.useState<string | null>(null);
  const [rejecting, setRejecting] = React.useState<WorkflowRun | null>(null);
  if (!waiting.length) return null;
  const act = async (run: WorkflowRun, verb: "approve" | "reject", reason = "") => {
    setBusy(run.id);
    try {
      await api(`/business/automations/executions/${run.id}/${verb}`, { method: "POST", body: verb === "reject" ? JSON.stringify({ reason }) : undefined });
      toast.success(verb === "approve" ? "Approved. Janus carries it on now." : "Turned down. Nothing after the approval happens.");
      onChanged();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };
  return <section id="approvals" aria-label="Runs waiting for approval" className="mb-4 scroll-mt-20 border border-warning/40 bg-warning/5 p-3">
    <p className="text-sm font-medium">{waiting.length} {waiting.length === 1 ? "run is" : "runs are"} waiting for approval</p>
    <p className="mt-0.5 text-xs text-muted-foreground">{canApprove ? "Nothing after the approval happens until you decide." : "Someone who approves workflows needs to decide."}</p>
    <ul className="mt-2 divide-y divide-border">{waiting.slice(0, max).map((run) => <li key={run.id} aria-current={run.id === focus ? "true" : undefined} className={`flex flex-wrap items-center gap-2 py-2 text-sm ${run.id === focus ? "-mx-2 border-l-2 border-warning bg-warning/10 px-2" : ""}`}>
      <span className="min-w-0 flex-1"><span className="font-medium">{names.get(run.workflowId) ?? run.workflowName ?? "Workflow"}</span> <span className="text-muted-foreground">· {run.subject ?? "Run"} · {when(run.createdAt)}</span></span>
      <Badge variant="warning">Waiting</Badge>
      {canApprove && <>
        <Button size="sm" disabled={busy !== null} onClick={() => void act(run, "approve")}>{busy === run.id ? <Loader2 className="size-3.5 animate-spin" /> : <ThumbsUp className="size-3.5" />}Approve</Button>
        <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => setRejecting(run)}><ThumbsDown className="size-3.5" />Turn down</Button>
      </>}
    </li>)}</ul>
    {waiting.length > max && <p className="text-xs text-muted-foreground">And {waiting.length - max} more: open each workflow&apos;s Runs.</p>}
    {rejecting && <TurnDownDialog onClose={() => setRejecting(null)} onTurnDown={(reason) => { const run = rejecting; setRejecting(null); void act(run, "reject", reason); }} />}
  </section>;
}
