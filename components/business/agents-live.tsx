"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { ArrowRight, Bot, CalendarRange, HeartPulse, History, Loader2, PhoneCall, Plus, Sparkles, Workflow } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { TurnDownDialog } from "@/components/business/workflow-runs";
import { SectionCard } from "@/components/settings/section-ui";
import { AiPageShell } from "@/components/ai/ai-shell";
import { useWorkspace } from "@/components/layout/workspace-context";
import { SchedulesPanel, type ReportSchedule } from "@/components/business/report-keeping";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { useSession } from "@/components/auth/session-provider";
import { CompanyKeyButton } from "@/components/ai/company-key-button";
import { TriggerForm, triggerWords } from "@/components/business/workflow-trigger-form";
import { givenRecords } from "@/components/business/step-config-form";
import { AiLog, ToolModes } from "@/components/business/workflow-ai-forms";
import { when, type AiMode, type AutomationCatalog, type WorkflowRun } from "@/lib/api/automations-types";

/** A person from the members directory (active people only), for choosing who gets an agent's email. */
type Member = { user_id: string; name: string; status?: string };
type Frequency = ReportSchedule["frequency"];

/** The agents Janus runs: each reads the business on a schedule and emails what it finds. `ai` says
 * plainly whether a model writes any of it. */
const agents: { report: string; name: string; text: string; reads: string; ai: boolean; icon: React.ComponentType<{ className?: string }>; frequencies: [Frequency, string][] }[] = [
  {
    report: "sales-agent", name: "Sales Morning Agent", icon: PhoneCall, ai: true,
    text: "Every morning, emails each salesperson their own list: follow-ups due and overdue, deals going quiet, new leads nobody has called and the best leads to call, each with its customer. With the company's AI key it also writes a three-line brief on what to do first.",
    reads: "Reads each person's own leads, deals and follow-ups (a manager's team, an owner's everyone).",
    frequencies: [["daily", "Every morning at 9"], ["weekly", "Every Monday at 9"]],
  },
  {
    report: "health-brief", name: "Business Health Monitor", icon: HeartPulse, ai: false,
    text: "Every morning or every Monday, emails what needs the owner most urgently, then sales, money owed, cash in the bank, filings due and decisions waiting.",
    reads: "Reads CRM, Finance, HR and filings.",
    frequencies: [["daily", "Every morning at 9"], ["weekly", "Every Monday at 9"]],
  },
  {
    report: "monthly-review", name: "Monthly Business Review", icon: CalendarRange, ai: false,
    text: "On the 1st, emails the month just ended against the one before: leads, deals won, sales, collections, supplier bills, profit, the biggest customer and headcount.",
    reads: "Reads CRM, Finance and HR.",
    frequencies: [["monthly", "On the 1st at 9"]],
  },
];
const agentReports = new Set(agents.map((item) => item.report));

/**
 * AI Agents. Agents you set up act when something happens (a lead comes in, a deal goes quiet, a
 * schedule): each has a goal, the tools it may use and whether each runs on its own or needs
 * approval, and a daily budget. Underneath, each is a workflow whose single step is "AI decides
 * the next step", so it runs, waits for approval and logs like any workflow. The built-in agents
 * below read the business on a schedule and email what they find.
 */
export function LiveAgents() {
  // The server's agent routes need agents:manage, as the menu item does; opened by address, the page says so.
  if (!can(useSession(), "agents:manage")) {
    return <AiPageShell page="agents" title="AI Agents"><p className="text-sm text-danger">You do not have permission for this action.</p></AiPageShell>;
  }
  return <ManageAgents />;
}

function ManageAgents() {
  const schedules = useApi<ReportSchedule[]>("/business/reports/schedules");
  const mine = (schedules.data ?? []).filter((item) => agentReports.has(item.report));
  const [setting, setSetting] = React.useState<(typeof agents)[number] | null>(null);
  const [previewing, setPreviewing] = React.useState<(typeof agents)[number] | null>(null);
  const { workspaceId } = useWorkspace();

  return <AiPageShell page="agents" title="AI Agents" description="Agents act on their own when something happens, with only the actions you allow, as the person who switches them on. Actions you mark “needs approval” wait for your approvers. The built-in agents email what they find on a schedule.">

    <YourAgents />

    <section aria-labelledby="built-in-agents" className="grid gap-3">
      <div><h2 id="built-in-agents" className="text-sm font-semibold">Built-in agents</h2><p className="text-xs text-muted-foreground">Each reads your records on a schedule and emails what it finds. Every person gets only what their own role can see.</p></div>
      <div className="grid gap-3 md:grid-cols-2">{agents.map((agent) => {
        const running = mine.filter((item) => item.report === agent.report);
        return <article key={agent.report} className="flex flex-col rounded-lg border border-border bg-surface p-4">
          <div className="flex items-start gap-3">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-accent-muted text-accent"><agent.icon className="size-4" /></span>
            <div className="min-w-0"><h3 className="flex flex-wrap items-center gap-2 text-sm font-semibold">{agent.name}{agent.ai ? <span className="inline-flex items-center gap-1 border border-accent/30 bg-accent-muted px-1.5 py-0.5 text-[10px] font-medium text-accent"><Sparkles className="size-3" aria-hidden />Writes with your AI key</span> : <span className="border border-border px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">Figures only, no AI</span>}</h3><p className="mt-1 text-xs leading-5 text-muted-foreground">{agent.text}</p><p className="mt-1 text-[11px] text-muted-foreground">{agent.reads}</p></div>
          </div>
          <div className="mt-3 flex items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">{running.length ? `${running.filter((item) => !item.paused).length} running` : "Not set up"}</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" onClick={() => setPreviewing(agent)}>Preview</Button>
              <Button size="sm" onClick={() => setSetting(agent)}>{running.length ? "Add another" : "Set up"}</Button>
            </div>
          </div>
        </article>;
      })}</div>
    </section>

    <SchedulesPanel schedules={mine} loading={schedules.loading} error={schedules.error} demo={false} onNew={() => setSetting(agents[0])} onChanged={() => schedules.reload()} words={{ title: "Built-in agents running", description: "Each runs at 9 in the morning, India time. Send one now to see exactly what it emails.", emptyTitle: "No built-in agent is running yet", emptyText: "Set up the Sales Morning Agent for your salespeople, or the Business Health Monitor for yourself.", action: "Set up an agent", hidePeriod: true }} />

    <SectionCard title="Workflows" description="Every agent is a workflow underneath. For fixed steps with no AI choice (tell approvers about a spend request, alert the team to a new ticket), build a workflow.">
      <Button size="sm" variant="outline" asChild><Link href={`/automations?workspace=${workspaceId}`}><Workflow className="size-3.5" />Open Workflows<ArrowRight className="size-3.5" /></Link></Button>
    </SectionCard>

    {previewing && <PreviewDialog agent={previewing} onClose={() => setPreviewing(null)} onSetUp={() => { setSetting(previewing); setPreviewing(null); }} />}
    {setting && <SetupDialog agent={setting} onClose={() => setSetting(null)} onDone={() => { setSetting(null); schedules.reload(); }} />}
  </AiPageShell>;
}

type Agent = {
  id: string; name: string; goal: string; trigger: Record<string, unknown>; tools: Record<string, AiMode>;
  budgetCalls: number; budgetTokens: number; maxActions: number; status: string; liveVersion: number | null;
  draftChanged: boolean; problems: string[]; warnings: string[]; runAs: { id: string; name: string } | null;
  pausedReason: string | null; lastRunAt: string | null; lastStatus: string | null; runsToday: number;
  approvalsWaiting: number; callsToday: number; tokensToday: number; costMonthUsd: string;
};
type AgentDraft = { name: string; goal: string; trigger: Record<string, unknown>; tools: Record<string, AiMode>; budgetCalls: number; budgetTokens: number; maxActions: number; on: boolean };

/** Ready-made agents to start from; everything can be changed before switching on. */
const STARTERS: { label: string; text: string; draft: Omit<AgentDraft, "on"> }[] = [
  {
    label: "Speed-to-lead agent",
    text: "Qualifies each new lead in minutes: a call for its owner, a WhatsApp draft, and moves it on.",
    draft: {
      name: "Speed-to-lead agent",
      goal: "A new lead just came in. Read what they want. If they name a product and a quantity, add a call for its owner due today and draft a short WhatsApp thanking them and asking when they need it. If it looks like spam or a job seeker, move it to Lost. Otherwise add a call for tomorrow.",
      trigger: { type: "lead_created" },
      tools: { read_crm: "allow", create_task: "allow", draft_message: "allow", log_activity: "allow", move_stage: "approval", update_lead: "allow", assign: "off", notify_person: "off" },
      budgetCalls: 100, budgetTokens: 300000, maxActions: 3,
    },
  },
  {
    label: "Stuck-deal agent",
    text: "When a deal has had no activity for a week, proposes the next step and tells its owner.",
    draft: {
      name: "Stuck-deal agent",
      goal: "This deal has gone quiet. Suggest one concrete next step for its owner as a task due today, and tell the owner why in one line. Only move the stage if the record clearly says the customer went elsewhere.",
      trigger: { type: "deal_quiet", days: 7 },
      tools: { read_crm: "allow", create_task: "allow", notify_person: "allow", draft_message: "allow", move_stage: "approval", log_activity: "off", update_lead: "off", assign: "off" },
      budgetCalls: 50, budgetTokens: 200000, maxActions: 2,
    },
  },
];

function YourAgents() {
  const session = useSession();
  const list = useApi<Agent[]>("/business/agents");
  const catalog = useApi<AutomationCatalog>("/business/automation-catalog");
  const [editing, setEditing] = React.useState<{ id?: string; draft: AgentDraft } | null>(null);
  const [logOf, setLogOf] = React.useState<Agent | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const agentsList = list.data ?? [];

  async function toggle(agent: Agent) {
    setBusy(agent.id);
    try {
      await api(`/business/agents/${agent.id}/${agent.status === "active" ? "off" : "on"}`, { method: "POST" });
      toast.success(agent.status === "active" ? `${agent.name} is off. A run already going finishes.` : `${agent.name} is on. Its runs act as you.`);
      list.reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }
  const startFrom = (draft: Omit<AgentDraft, "on">) => setEditing({ draft: { ...draft, on: true } });

  return <section aria-labelledby="your-agents" className="grid gap-3">
    <div className="flex flex-wrap items-end justify-between gap-2">
      <div><h2 id="your-agents" className="text-sm font-semibold">Agents that act</h2><p className="text-xs text-muted-foreground">Each one starts when something happens, reads the record and decides what to do with the actions you allow.</p></div>
      <Button size="sm" onClick={() => startFrom({ ...STARTERS[0].draft, name: "", goal: "" })}><Plus className="size-3.5" />New agent</Button>
    </div>
    {catalog.data?.aiKey === false && <p className="border border-warning/40 bg-warning-muted px-3 py-2 text-xs">Agents need your company&apos;s AI key. Until one is added, each run is skipped and says so. <CompanyKeyButton onSaved={() => catalog.reload()}>Add the AI key</CompanyKeyButton>.</p>}
    {list.loading && !list.data ? <p className="text-sm text-muted-foreground">Loading agents…</p>
      : list.error ? <p className="text-sm text-danger">{list.error}</p>
      : !agentsList.length ? <div className="grid gap-2 border border-dashed border-border-strong p-4">
        <p className="text-sm">No agent yet. Start from one of these, or make your own.</p>
        <div className="grid gap-2 sm:grid-cols-2">{STARTERS.map((item) => <button key={item.label} type="button" onClick={() => startFrom(item.draft)} className="flex items-start gap-2.5 border border-border bg-surface p-3 text-left hover:border-accent-border"><Bot className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden /><span><span className="block text-sm font-medium">{item.label}</span><span className="block text-xs text-muted-foreground">{item.text}</span></span></button>)}</div>
      </div>
      : <div className="overflow-x-auto border border-border"><table className="w-full min-w-[720px] text-sm">
        <thead className="bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><tr><th className="px-3 py-2 font-semibold">Agent</th><th className="px-3 py-2 font-semibold">Status</th><th className="px-3 py-2 font-semibold">Last run</th><th className="px-3 py-2 text-right font-semibold">Runs today</th><th className="px-3 py-2 text-right font-semibold">Waiting approval</th><th className="px-3 py-2 text-right font-semibold">AI today</th><th className="px-3 py-2 text-right font-semibold">Cost this month</th><th className="px-3 py-2" /></tr></thead>
        <tbody className="divide-y divide-border">{agentsList.map((agent) => <tr key={agent.id} className="align-top">
          <td className="px-3 py-2"><span className="block font-medium">{agent.name}</span><span className="block text-xs text-muted-foreground">{triggerWords(agent.trigger, catalog.data)}</span>{agent.runAs && <span className="block text-[11px] text-muted-foreground">Acts as {agent.runAs.name}</span>}{agent.problems.length > 0 && <span className="block text-[11px] text-warning">{agent.problems[0]}</span>}</td>
          <td className="px-3 py-2"><StatusBadge agent={agent} /></td>
          <td className="px-3 py-2 text-xs">{agent.lastRunAt ? <>{when(agent.lastRunAt)}<span className="block text-muted-foreground">{RUN_WORDS[agent.lastStatus ?? ""] ?? agent.lastStatus}</span></> : <span className="text-muted-foreground">Not yet</span>}</td>
          <td className="px-3 py-2 text-right tabular-nums">{agent.runsToday}</td>
          <td className="px-3 py-2 text-right tabular-nums">{agent.approvalsWaiting ? <button type="button" className="font-medium text-warning hover:underline" onClick={() => setLogOf(agent)}>{agent.approvalsWaiting}</button> : 0}</td>
          <td className="px-3 py-2 text-right text-xs tabular-nums">{agent.callsToday} of {agent.budgetCalls} calls<span className="block text-muted-foreground">{agent.tokensToday.toLocaleString("en-IN")} tokens</span></td>
          <td className="px-3 py-2 text-right tabular-nums">${Number(agent.costMonthUsd).toFixed(2)}</td>
          <td className="px-3 py-2"><div className="flex justify-end gap-1.5">
            <Button size="sm" variant="secondary" onClick={() => setLogOf(agent)}><History className="size-3.5" />Run log</Button>
            <Button size="sm" variant="secondary" onClick={() => setEditing({ id: agent.id, draft: { name: agent.name, goal: agent.goal, trigger: agent.trigger, tools: agent.tools, budgetCalls: agent.budgetCalls, budgetTokens: agent.budgetTokens, maxActions: agent.maxActions, on: agent.status === "active" } })}>Edit</Button>
            <Button size="sm" variant="outline" disabled={busy === agent.id} onClick={() => void toggle(agent)}>{busy === agent.id && <Loader2 className="size-3.5 animate-spin" />}{agent.status === "active" ? "Switch off" : "Switch on"}</Button>
          </div></td>
        </tr>)}</tbody>
      </table></div>}
    {editing && <AgentDialog id={editing.id} initial={editing.draft} catalog={catalog.data} canApprove={can(session, "approvals:manage")} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); list.reload(); }} />}
    {logOf && <RunLogDialog agent={logOf} canApprove={can(session, "approvals:manage")} onClose={() => { setLogOf(null); list.reload(); }} />}
  </section>;
}

const RUN_WORDS: Record<string, string> = { completed: "Done", failed: "Failed", skipped: "Skipped", pending_approval: "Waiting for approval", waiting: "Waiting", queued: "Queued", approved: "Approved, running", rejected: "Turned down", cancelled: "Cancelled", refused: "Refused" };

function StatusBadge({ agent }: { agent: Agent }) {
  if (agent.status === "active") return <Badge variant="success">On</Badge>;
  if (agent.status === "paused" && agent.pausedReason) return <span><Badge variant="danger">Switched off</Badge><span className="mt-1 block max-w-[200px] text-[11px] text-danger">{agent.pausedReason}</span></span>;
  if (agent.liveVersion === null) return <Badge>Not on yet</Badge>;
  return <Badge>Off</Badge>;
}

function AgentDialog({ id, initial, catalog, canApprove, onClose, onSaved }: { id?: string; initial: AgentDraft; catalog?: AutomationCatalog | null; canApprove: boolean; onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = React.useState<AgentDraft>(initial);
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const set = <K extends keyof AgentDraft>(key: K, value: AgentDraft[K]) => setDraft((current) => ({ ...current, [key]: value }));
  const given = givenRecords(String(draft.trigger.type ?? ""), catalog);
  const writes = (catalog?.aiTools ?? []).filter((tool) => tool.write && (!tool.needs || given.includes(tool.needs)));
  const anyAction = writes.some((tool) => (draft.tools[tool.key] ?? "off") !== "off");
  const asksApproval = writes.some((tool) => draft.tools[tool.key] === "approval");
  const ready = draft.name.trim() && draft.goal.trim() && anyAction;
  async function save() {
    setSaving(true); setError(null);
    // A tool the trigger cannot give a record to is saved as off.
    const tools = Object.fromEntries((catalog?.aiTools ?? []).map((tool) => [tool.key, tool.needs && !given.includes(tool.needs) ? "off" : draft.tools[tool.key] ?? "off"]));
    try {
      await api(id ? `/business/agents/${id}` : "/business/agents", { method: id ? "PUT" : "POST", body: JSON.stringify({ ...draft, name: draft.name.trim(), goal: draft.goal.trim(), tools }) });
      toast.success(draft.on ? `${draft.name.trim()} is on. Its runs act as you.` : `${draft.name.trim()} is saved and off.`);
      onSaved();
    } catch (problem) { setError(message(problem)); setSaving(false); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}><DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
    <DialogHeader><DialogTitle>{id ? "Edit agent" : "New agent"}</DialogTitle><DialogDescription>It starts when something happens, reads that record and chooses what to do among the actions you allow. It never messages a customer.</DialogDescription></DialogHeader>
    <div className="grid gap-4">
      <div><Label htmlFor="agent-name">Name</Label><Input id="agent-name" className="mt-1" maxLength={160} value={draft.name} placeholder="Speed-to-lead agent" onChange={(event) => set("name", event.target.value)} /></div>
      <div><Label htmlFor="agent-goal">Goal and instructions</Label><Textarea id="agent-goal" className="mt-1 min-h-28 text-sm" maxLength={2000} value={draft.goal} placeholder="What it should aim for, and how to decide. Write it as you would brief a new salesperson." onChange={(event) => set("goal", event.target.value)} /></div>
      <fieldset className="grid gap-2 border border-border p-3"><legend className="px-1 text-sm font-medium">When it runs</legend>
        {catalog ? <TriggerForm trigger={draft.trigger} catalog={catalog} onChange={(trigger) => set("trigger", trigger)} /> : <p className="text-xs text-muted-foreground">Loading…</p>}
      </fieldset>
      <ToolModes tools={catalog?.aiTools ?? []} modes={draft.tools} given={given} onChange={(tools) => set("tools", tools)} />
      {asksApproval && !canApprove && <p className="text-[11px] text-muted-foreground">Actions that need approval wait for {catalog?.approvers?.length ? catalog.approvers.join(", ") : "people who approve workflow runs"}.</p>}
      <fieldset className="grid gap-3 sm:grid-cols-3"><legend className="mb-1 text-sm font-medium">Daily budget</legend>
        <div><Label htmlFor="agent-calls">AI calls a day</Label><Input id="agent-calls" type="number" min={1} max={1000} className="mt-1" value={draft.budgetCalls} onChange={(event) => set("budgetCalls", Math.max(1, Math.min(1000, Number(event.target.value) || 1)))} /></div>
        <div><Label htmlFor="agent-tokens">Tokens a day</Label><Input id="agent-tokens" type="number" min={1000} max={5000000} step={1000} className="mt-1" value={draft.budgetTokens} onChange={(event) => set("budgetTokens", Math.max(1000, Math.min(5000000, Number(event.target.value) || 1000)))} /></div>
        <div><Label htmlFor="agent-actions">Actions per run</Label><Input id="agent-actions" type="number" min={1} max={5} className="mt-1" value={draft.maxActions} onChange={(event) => set("maxActions", Math.max(1, Math.min(5, Number(event.target.value) || 1)))} /></div>
        <p className="text-[11px] text-muted-foreground sm:col-span-3">When a day&apos;s budget is used up, runs are skipped until tomorrow and the log says so.</p>
      </fieldset>
      <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={draft.on} onChange={(event) => set("on", event.target.checked)} /><span>Switch it on now<span className="block text-xs text-muted-foreground">Its runs act as you, with your access: only records you could open, and only actions your role allows.</span></span></label>
      {error && <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-danger">{error}</p>}
    </div>
    <DialogFooter><Button variant="secondary" disabled={saving} onClick={onClose}>Cancel</Button><Button disabled={!ready || saving} onClick={() => void save()}>{saving && <Loader2 className="size-3.5 animate-spin" />}{draft.on ? "Save and switch on" : "Save"}</Button></DialogFooter>
  </DialogContent></Dialog>;
}

/** The agent's latest runs: what it read, each action it took or asked for, and approvals. */
function RunLogDialog({ agent, canApprove, onClose }: { agent: Agent; canApprove: boolean; onClose: () => void }) {
  const runs = useApi<WorkflowRun[]>(`/business/agents/${agent.id}/runs`);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [rejecting, setRejecting] = React.useState<WorkflowRun | null>(null);
  async function decide(run: WorkflowRun, yes: boolean, reason = "") {
    setBusy(run.id);
    try {
      await api(`/business/automations/executions/${run.id}/${yes ? "approve" : "reject"}`, { method: "POST", body: yes ? undefined : JSON.stringify({ reason }) });
      toast.success(yes ? "Approved. It carries on in a moment." : "Turned down. Nothing more happens on this run.");
      runs.reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}><DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
    <DialogHeader><DialogTitle>{agent.name}: run log</DialogTitle><DialogDescription>The latest 50 runs. Each shows what the agent was given, every action it took or asked for, and what came of it.</DialogDescription></DialogHeader>
    {runs.loading && !runs.data ? <p className="text-sm text-muted-foreground">Loading runs…</p>
      : runs.error ? <p className="text-sm text-danger">{runs.error}</p>
      : !(runs.data ?? []).length ? <p className="text-sm text-muted-foreground">No run yet. It runs the next time its trigger happens.</p>
      : <ol className="grid gap-2">{(runs.data ?? []).map((run) => <li key={run.id} className="border border-border p-3 text-sm">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <span className="font-medium">{run.link ? <Link href={run.link} className="hover:underline">{run.subject ?? "Run"}</Link> : run.subject ?? "Run"}</span>
          <span className="text-xs text-muted-foreground">{when(run.createdAt)} · {RUN_WORDS[run.status] ?? run.status}</span>
        </div>
        {run.steps.filter((step) => step.action === "ai_decide").map((step, index) => <div key={index} className="mt-1 text-xs"><p className={step.status === "failed" ? "text-danger" : "text-muted-foreground"}>{step.error?.message ?? step.detail}</p><AiLog step={step} /></div>)}
        {!run.steps.some((step) => step.action === "ai_decide") && run.error && <p className="mt-1 text-xs text-muted-foreground">{run.error}</p>}
        {run.status === "pending_approval" && (canApprove ? <div className="mt-2 flex gap-2"><Button size="sm" disabled={busy === run.id} onClick={() => void decide(run, true)}>Approve</Button><Button size="sm" variant="secondary" disabled={busy === run.id} onClick={() => setRejecting(run)}>Turn down</Button></div> : <p className="mt-2 text-xs text-warning">Waiting for someone who approves workflow runs.</p>)}
      </li>)}</ol>}
    {rejecting && <TurnDownDialog onClose={() => setRejecting(null)} onTurnDown={(reason) => { const run = rejecting; setRejecting(null); void decide(run, false, reason); }} />}
    <DialogFooter><Button variant="secondary" onClick={onClose}>Close</Button></DialogFooter>
  </DialogContent></Dialog>;
}

function SetupDialog({ agent, onClose, onDone }: { agent: (typeof agents)[number]; onClose: () => void; onDone: () => void }) {
  // The directory lists every active person at once (no paging), and needs no admin rights.
  const members = useApi<Member[]>("/members/directory");
  const active = (members.data ?? []).filter((item) => (item.status ?? "active") === "active");
  const [frequency, setFrequency] = React.useState<Frequency>(agent.frequencies[0][0]);
  const [chosen, setChosen] = React.useState<string[]>([]);
  const [saving, setSaving] = React.useState(false);
  async function save() {
    setSaving(true);
    try {
      await api("/business/reports/schedules", { method: "POST", body: JSON.stringify({ report: agent.report, period: "month", frequency, recipients: chosen.map(Number) }) });
      toast.success(`${agent.name} is on. ${agent.frequencies.find(([value]) => value === frequency)?.[1]}, it emails ${chosen.length} ${chosen.length === 1 ? "person" : "people"}.`);
      onDone();
    } catch (error) { toast.error(message(error)); setSaving(false); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}><DialogContent className="max-w-md">
    <DialogHeader><DialogTitle>{agent.name}</DialogTitle><DialogDescription>{agent.text}</DialogDescription></DialogHeader>
    <div className="grid gap-3">
      {agent.frequencies.length > 1 && <div><Label htmlFor="agent-frequency">When</Label><select id="agent-frequency" value={frequency} onChange={(event) => setFrequency(event.target.value as Frequency)} className="mt-1 h-9 w-full rounded-md border border-input bg-surface-2 px-2 text-sm">{agent.frequencies.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>}
      <fieldset><legend className="text-sm font-medium">Email it to</legend>
        {members.loading ? <p className="mt-1 text-xs text-muted-foreground">Loading your team…</p> : members.error ? <p className="mt-1 text-xs text-danger">{members.error}</p>
          : <div className="mt-1 grid max-h-48 gap-1 overflow-y-auto rounded-md border border-border p-2">{active.map((item) => <label key={item.user_id} className="flex items-center gap-2 rounded px-1 py-1 text-sm hover:bg-surface-2"><input type="checkbox" checked={chosen.includes(item.user_id)} onChange={() => setChosen((current) => current.includes(item.user_id) ? current.filter((id) => id !== item.user_id) : [...current, item.user_id])} /><span className="min-w-0 truncate">{item.name}</span></label>)}</div>}
        <p className="mt-1 text-[11px] text-muted-foreground">Someone whose role cannot see the figures is skipped, and the agent says so.</p>
      </fieldset>
    </div>
    <DialogFooter><Button variant="secondary" disabled={saving} onClick={onClose}>Cancel</Button><Button disabled={chosen.length === 0 || saving} onClick={() => void save()}>{saving && <Loader2 className="size-3.5 animate-spin" />}Switch it on</Button></DialogFooter>
  </DialogContent></Dialog>;
}

type Row = { label: string; value: string; before?: string | null; change?: string | null; href?: string | null; warn?: boolean };
type Preview = { name: string; figures: { rows: Row[]; note?: string | null } | null };

/** The agent's next email as it would read today, built from the live figures; nothing is sent. */
function PreviewDialog({ agent, onClose, onSetUp }: { agent: (typeof agents)[number]; onClose: () => void; onSetUp: () => void }) {
  const preview = useApi<Preview>(`/business/agents/${agent.report}/preview`);
  const rows = preview.data?.figures?.rows ?? [];
  return <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}><DialogContent className="max-w-lg">
    <DialogHeader><DialogTitle>{agent.name}: preview</DialogTitle><DialogDescription>What it would email if it went out now, from today&apos;s figures. Nothing is sent, and each person gets only what their role can see.</DialogDescription></DialogHeader>
    {agent.ai && preview.data?.figures?.note && <p className="flex items-start gap-2 border border-accent/30 bg-accent-muted px-3 py-2 text-sm"><Sparkles className="mt-0.5 size-3.5 shrink-0 text-accent" aria-hidden />{preview.data.figures.note}</p>}
    {preview.loading ? <p className="text-sm text-muted-foreground">Reading your records…</p>
      : preview.error ? <p className="text-sm text-danger">{preview.error}</p>
      : !rows.length ? <p className="text-sm text-muted-foreground">There is nothing in your records for this yet.</p>
      : <ul className="max-h-[55vh] divide-y divide-border overflow-y-auto rounded-md border border-border">{rows.map((row, index) => row.label.startsWith("  ") ? <li key={`${row.label}-${index}`} className="flex items-baseline justify-between gap-3 bg-surface-2/50 py-2 pl-6 pr-3 text-sm">
        <span className="min-w-0 truncate font-medium">{row.label.trim()}</span><span className="min-w-0 truncate text-xs text-muted-foreground">{row.value}</span>
      </li> : <li key={`${row.label}-${index}`} className="px-3 py-2.5 text-sm">
        <p className={`text-[11px] font-semibold uppercase tracking-wide ${row.warn ? "text-warning" : "text-muted-foreground"}`}>{row.label}</p>
        <p className="mt-0.5">{row.value}</p>
        {row.change && <p className="mt-0.5 text-xs text-muted-foreground">{row.change}</p>}
      </li>)}</ul>}
    {!agent.ai && preview.data?.figures?.note && <p className="text-xs text-muted-foreground">{preview.data.figures.note}</p>}
    <DialogFooter><Button variant="secondary" onClick={onClose}>Close</Button><Button onClick={onSetUp}>Set it up</Button></DialogFooter>
  </DialogContent></Dialog>;
}
