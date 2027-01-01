"use client";

import { syncBudgetLines } from "@/lib/finance/finance-records";
import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { api } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { PlaceOfSupplyField, useSupply } from "@/components/finance/place-of-supply-field";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { PageHeader } from "@/components/shared/page-header";
import { FilterChips, StatTile as Kpi, workspaceHref } from "@/components/shared/stat-tile";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useSession } from "@/components/auth/session-provider";
import { TrailPanel } from "@/components/shared/audit-trail-panel";
import { useFinanceStore, dueAmount } from "@/lib/stores/finance-store";
import { DEFAULT_HOURLY_COST, PROJECT_TYPES, TODAY, addDays, projectHealth, projectProfitability, useProjectsStore, type Milestone, type Project } from "@/lib/stores/projects-store";
import { useCrmLinkOptions } from "@/lib/crm/record-links";
import { TimelineView } from "@/components/projects/project-timeline";
import { archiveProjectTimeline, describeUnmatched, syncProjectTimeline } from "@/lib/projects/timeline-sync";
import { projectPersonRefs } from "@/lib/projects/timeline-team";
import { repairMissingProjects } from "@/lib/projects/project-records";
import { mirrorMilestone, mirrorMilestoneStatus, mirrorNewProject, mirrorTask, mirrorTaskStatus, refreshMilestones, refreshProjectChanges, refreshProjectRecords, refreshTasks } from "@/lib/projects/project-records";
import { message } from "@/lib/api/client";
import { formatMoney } from "@/lib/format";
import { ownValue } from "@/lib/utils";

const money = (value: number) => formatMoney(value);
const selectClass = "h-9 w-full rounded-md border border-input bg-surface px-3 text-sm";

/** Load the company's team members from the directory API (real mode only). */
function useDirectory() {
  const [people, setPeople] = React.useState<{ user_id: string; name: string }[]>([]);
  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await api<{ user_id: string; name: string }[]>("/project-timelines/directory");
        if (!cancelled) setPeople(list);
      } catch {
        /* without the directory the dropdowns stay empty */
      }
    })();
    return () => { cancelled = true; };
  }, []);
  return people;
}

const comingSoon: Record<string, string> = {
};

export function ProjectsWorkspace() {
  const searchParams = useSearchParams();
  const view = searchParams.get("view") ?? "overview";
  const session = useSession();
  const me = session.user.name ?? session.user.email ?? "You";
  // Before any view asks the server for a project's milestones or timeline, every project is on the server.
  const [checked, setChecked] = React.useState(false);
  React.useEffect(() => {
    repairMissingProjects()
      .then((copied) => { if (copied) toast.success(`${copied} ${copied === 1 ? "project was" : "projects were"} saved to the server.`); })
      .catch((error: unknown) => toast.warning(`Some projects are not on the server yet: ${message(error)}`))
      .finally(() => setChecked(true));
  }, []);
  const titles: Record<string, string> = { overview: "Delivery overview", timesheets: "Timesheets", resources: "Resource allocation", reports: "Project profitability", calendar: "Project calendar", projects: "Projects", milestones: "Milestones & billing", tasks: "Tasks", changes: "Change requests", "client-delivery": "Client delivery", timeline: "Project Timeline" };

  const soon = ownValue(comingSoon, view);
  if (soon) {
    return (
      <div className="mx-auto flex max-w-[1200px] flex-col">
        <PageHeader title="Coming soon" description="Projects & Delivery" />
        <div className="px-6 pb-10"><Card><CardContent className="p-6 text-sm text-muted-foreground">{soon}</CardContent></Card></div>
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-[1200px] flex-col">
      <PageHeader title={ownValue(titles, view) ?? "Delivery overview"} description="Projects draw their budget from a fund allocation. Milestones bill on acceptance. Delivery health is computed from dates and open work." />
      <div className="flex flex-col gap-4 px-6 pb-10">
        {!checked ? <p className="py-8 text-center text-sm text-muted-foreground" role="status">Loading projects…</p> : null}
        {checked ? (
          <>
            {view === "projects" && <ProjectsView me={me} />}
            {view === "milestones" && <MilestonesView me={me} />}
            {view === "tasks" && <TasksView />}
            {view === "changes" && <ChangesView me={me} />}
            {view === "timesheets" && <TimesheetsView me={me} />}
            {view === "resources" && <ResourcesView />}
            {view === "reports" && <ProfitabilityView />}
            {view === "calendar" && <CalendarView />}
            {view === "client-delivery" && <ClientView />}
            {view === "timeline" && <TimelineView />}
            {!["projects", "milestones", "tasks", "changes", "client-delivery", "timesheets", "resources", "reports", "calendar", "timeline"].includes(view) && <OverviewView />}
            {!["projects", "milestones", "tasks", "changes", "client-delivery", "timesheets", "resources", "reports", "calendar", "timeline"].includes(view) && <ProjectsTrail />}
          </>
        ) : null}
      </div>
    </div>
  );
}

function healthTone(health: string) {
  return health === "late" ? "danger" : health === "at risk" ? "warning" : health === "done" ? "success" : "neutral";
}

function ProjectsTrail() {
  const trail = useProjectsStore((state) => state.trail);
  return <TrailPanel entries={trail} />;
}

/** Hours people worked on projects. Logged by day; a person cannot log more than 12 hours in a day. */
function TimesheetsView({ me }: { me: string }) {
  const projects = useProjectsStore((state) => state.projects);
  const timesheets = useProjectsStore((state) => state.timesheets);
  const logHours = useProjectsStore((state) => state.logHours);
  const directory = useDirectory();
  const people = directory.map((u) => ({ key: u.user_id, name: u.name }));
  const [projectId, setProjectId] = React.useState("");
  const [person, setPerson] = React.useState(me);
  const [date, setDate] = React.useState(TODAY);
  const [hours, setHours] = React.useState("");
  const [note, setNote] = React.useState("");

  function save() {
    const problem = logHours({ projectId, person, date, hours: Number(hours), note }, me);
    if (problem) return toast.error(problem);
    toast.success("Hours logged");
    setHours(""); setNote("");
  }

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Log hours</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">Log the hours a person worked on a project, by day. Hours are entered, not estimated. A day cannot go over 12 hours for one person.</p>
          <div className="grid gap-3 sm:grid-cols-6">
            <select aria-label="Project" className={selectClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}><option value="">Project…</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <select aria-label="Person" className={selectClass} value={person} onChange={(e) => setPerson(e.target.value)}>{people.map((u) => <option key={u.key} value={u.name}>{u.name}</option>)}</select>
            <Input aria-label="Date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
            <Input aria-label="Hours" type="number" min={0.5} max={12} step={0.5} placeholder="Hours" value={hours} onChange={(e) => setHours(e.target.value)} />
            <Input aria-label="Note" placeholder="What was done" value={note} onChange={(e) => setNote(e.target.value)} />
            <Button disabled={!projectId || !person || !(Number(hours) > 0)} onClick={save}>Log hours</Button>
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[640px] text-sm">
            <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Date</th><th className="px-4 py-2">Person</th><th className="px-4 py-2">Project</th><th className="px-4 py-2 text-right">Hours</th><th className="px-4 py-2">Note</th></tr></thead>
            <tbody>
              {timesheets.length === 0 ? <tr><td colSpan={5} className="px-4 py-6 text-center text-muted-foreground">No hours logged yet.</td></tr> : null}
              {timesheets.map((t) => (
                <tr key={t.id} className="border-b border-border last:border-0">
                  <td className="px-4 py-3">{t.date}</td>
                  <td className="px-4 py-3">{t.person}</td>
                  <td className="px-4 py-3">{projects.find((p) => p.id === t.projectId)?.name ?? "—"}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{t.hours}</td>
                  <td className="px-4 py-3 text-muted-foreground">{t.note || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </>
  );
}

/** Planned share of each person's week across projects, with the hours they logged this week. Over 100% is flagged. */
function ResourcesView() {
  const projects = useProjectsStore((state) => state.projects);
  const allocations = useProjectsStore((state) => state.allocations);
  const timesheets = useProjectsStore((state) => state.timesheets);
  const setAllocation = useProjectsStore((state) => state.setAllocation);
  const session = useSession();
  const me = session.user.name ?? session.user.email ?? "You";
  const directory = useDirectory();
  const people = directory.map((u) => ({ key: u.user_id, name: u.name }));
  const [projectId, setProjectId] = React.useState("");
  const [person, setPerson] = React.useState("");
  const [percent, setPercent] = React.useState("");
  const weekStart = addDays(TODAY, -6);

  function save() {
    const problem = setAllocation(projectId, person, Number(percent), me);
    if (problem) return toast.error(problem);
    toast.success("Allocation saved");
    setPercent("");
  }

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Plan a share of someone&apos;s week</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Allocation project" className={selectClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}><option value="">Project…</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <select aria-label="Allocation person" className={selectClass} value={person} onChange={(e) => setPerson(e.target.value)}><option value="">Person…</option>{people.map((u) => <option key={u.key} value={u.name}>{u.name}</option>)}</select>
            <Input aria-label="Share of week" type="number" min={1} max={100} placeholder="% of week" value={percent} onChange={(e) => setPercent(e.target.value)} />
            <Button disabled={!projectId || !person || !(Number(percent) > 0)} onClick={save}>Save share</Button>
          </div>
        </CardContent>
      </Card>
      {people.map((u) => {
        const mine = allocations.filter((a) => a.person === u.name);
        const total = mine.reduce((sum, a) => sum + a.percent, 0);
        const logged = timesheets.filter((t) => t.person === u.name && t.date >= weekStart && t.date <= TODAY).reduce((sum, t) => sum + t.hours, 0);
        if (mine.length === 0 && logged === 0) return null;
        return (
          <Card key={u.key}>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                {u.name}
                <Badge variant={total > 100 ? "danger" : "neutral"}>{total}% planned</Badge>
              </CardTitle>
            </CardHeader>
            <CardContent className="grid gap-1 text-sm">
              {mine.map((a) => <p key={a.id}>{projects.find((p) => p.id === a.projectId)?.name ?? "Project"} · {a.percent}%</p>)}
              <p className="text-xs text-muted-foreground">{logged} hours logged in the last 7 days.{total > 100 ? " Over-allocated: the planned shares add up to more than the week." : ""}</p>
            </CardContent>
          </Card>
        );
      })}
    </>
  );
}

/** Profit per project to date: accepted milestones billed, against the cost of the hours logged. People without a rate use the default. */
function ProfitabilityView() {
  const session = useSession();
  const me = session.user.name ?? session.user.email ?? "You";
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const timesheets = useProjectsStore((state) => state.timesheets);
  const rates = useProjectsStore((state) => state.rates);
  const setCostRate = useProjectsStore((state) => state.setCostRate);
  const directoryPeople = useDirectory();
  const costPeople = directoryPeople.map((u) => ({ key: u.user_id, name: u.name }));
  const [person, setPerson] = React.useState("");
  const [hourly, setHourly] = React.useState("");

  function save() {
    const problem = setCostRate(person, Number(hourly), me);
    if (problem) return toast.error(problem);
    toast.success("Cost saved");
    setHourly("");
  }

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Cost per hour</CardTitle></CardHeader>
        <CardContent className="grid gap-3 text-sm">
          <p className="text-xs text-muted-foreground">Project cost is hours logged times what each person costs an hour. A person with no cost set uses ₹{DEFAULT_HOURLY_COST} an hour.</p>
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Cost person" className={selectClass} value={person} onChange={(e) => setPerson(e.target.value)}><option value="">Person…</option>{costPeople.map((u) => <option key={u.key} value={u.name}>{u.name}</option>)}</select>
            <Input aria-label="Cost per hour" type="number" min={0} placeholder="₹ per hour" value={hourly} onChange={(e) => setHourly(e.target.value)} />
            <Button disabled={!person || hourly === ""} onClick={save}>Save cost</Button>
          </div>
          <p className="text-xs text-muted-foreground">{rates.length === 0 ? "No cost set yet; everyone uses the default." : rates.map((r) => `${r.person}: ₹${r.hourlyCost}/hr`).join(" · ")}</p>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[640px] text-sm tabular-nums">
            <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Project</th><th className="px-4 py-2 text-right">Billed</th><th className="px-4 py-2 text-right">Hours</th><th className="px-4 py-2 text-right">Cost</th><th className="px-4 py-2 text-right">Margin</th></tr></thead>
            <tbody>
              {projects.map((p) => {
                const r = projectProfitability(p, milestones, timesheets, rates);
                return (
                  <tr key={p.id} className="border-b border-border last:border-0">
                    <td className="px-4 py-3 font-medium">{p.name}<span className="block text-xs font-normal text-muted-foreground">{p.client}</span></td>
                    <td className="px-4 py-3 text-right">{money(r.billed)}</td>
                    <td className="px-4 py-3 text-right">{r.hours}</td>
                    <td className="px-4 py-3 text-right">{money(r.cost)}</td>
                    <td className={`px-4 py-3 text-right ${r.margin !== null && r.margin < 0 ? "text-danger" : ""}`}>{r.margin === null ? "no billing yet" : `${r.margin}%`}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </>
  );
}

/** Dated work over the next eight weeks: milestones due, tasks due, and project end dates, grouped by the week they fall in. */
function CalendarView() {
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const tasks = useProjectsStore((state) => state.tasks);
  const start = addDays(TODAY, -((new Date(Date.parse(TODAY)).getUTCDay() + 6) % 7));
  const weeks = Array.from({ length: 8 }, (_, i) => addDays(start, i * 7));
  type Entry = { date: string; label: string; kind: "milestone" | "task" | "project end" };
  const entries: Entry[] = [
    ...milestones.filter((m) => m.status !== "accepted").map((m) => ({ date: m.due, label: `${m.name} · ${projects.find((p) => p.id === m.projectId)?.name ?? "project"}`, kind: "milestone" as const })),
    ...tasks.filter((t) => t.status !== "done").map((t) => ({ date: t.due, label: `${t.title} · ${t.assignee}`, kind: "task" as const })),
    ...projects.filter((p) => p.status !== "done").map((p) => ({ date: p.end, label: p.name, kind: "project end" as const })),
  ];

  return (
    <>
      <p className="text-xs text-muted-foreground">Open milestones, open tasks and project end dates for the next eight weeks, from the Monday of this week. Overdue items are listed in the first week.</p>
      {weeks.map((weekStart, index) => {
        const weekEnd = addDays(weekStart, 6);
        const inWeek = entries.filter((e) => (index === 0 ? e.date <= weekEnd : e.date >= weekStart && e.date <= weekEnd)).sort((a, b) => a.date.localeCompare(b.date));
        return (
          <Card key={weekStart}>
            <CardHeader><CardTitle className="text-base">Week of {weekStart}{index === 0 ? " (including overdue)" : ""}</CardTitle></CardHeader>
            <CardContent className="grid gap-1 text-sm">
              {inWeek.length === 0 ? <p className="text-muted-foreground">Nothing due.</p> : null}
              {inWeek.map((e, i) => (
                <p key={`${e.kind}-${i}-${e.label}`}><span className="text-muted-foreground">{e.date} · {e.kind} · </span>{e.label}{e.date < TODAY ? " · overdue" : ""}</p>
              ))}
            </CardContent>
          </Card>
        );
      })}
    </>
  );
}

function OverviewView() {
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const tasks = useProjectsStore((state) => state.tasks);
  const counts = { active: projects.filter((p) => p.status !== "done").length, late: projects.filter((p) => projectHealth(p, milestones, tasks) === "late").length, atRisk: projects.filter((p) => projectHealth(p, milestones, tasks) === "at risk").length, openTasks: tasks.filter((t) => t.status !== "done").length, overdueTasks: tasks.filter((t) => t.status !== "done" && t.due < TODAY).length };
  const to = (view: string, extra: Record<string, string> = {}) => workspaceHref("projects-delivery", view, extra);
  const order = { late: 0, "at risk": 1, "on track": 2, done: 3 } as const;
  return (
    <>
      {projects.length === 0 ? <Card><CardContent className="p-6 text-sm text-muted-foreground">No projects yet. Create one from Projects; it draws its budget from a fund allocation.</CardContent></Card> : null}
      <div className="grid gap-3 sm:grid-cols-4">
        <Kpi label="Active projects" value={String(counts.active)} href={to("projects")} />
        <Kpi label="Late" value={String(counts.late)} detail={counts.late ? "Past their end, or tasks overdue" : undefined} tone={counts.late > 0 ? "warning" : undefined} href={to("projects", { health: "late" })} />
        <Kpi label="At risk" value={String(counts.atRisk)} detail={counts.atRisk ? "Milestone or task due soon" : undefined} tone={counts.atRisk > 0 ? "warning" : undefined} href={to("projects", { health: "at risk" })} />
        <Kpi label="Open tasks" value={String(counts.openTasks)} detail={counts.overdueTasks ? `${counts.overdueTasks} overdue` : undefined} href={to("tasks", counts.overdueTasks ? { show: "overdue" } : {})} />
      </div>
      <Card>
        <CardHeader><CardTitle className="text-base">Project health</CardTitle><p className="text-xs text-muted-foreground">Late first. Open a project to see it in the list.</p></CardHeader>
        <CardContent className="grid gap-2 text-sm">
          {[...projects].sort((a, b) => order[projectHealth(a, milestones, tasks)] - order[projectHealth(b, milestones, tasks)]).map((p) => { const open = tasks.filter((t) => t.projectId === p.id && t.status !== "done"); const done = tasks.filter((t) => t.projectId === p.id).length - open.length; const all = open.length + done; return <Link key={p.id} href={to("projects", { project: p.id })} className="-mx-2 flex items-center justify-between gap-3 rounded-md px-2 py-1.5 transition-colors hover:bg-surface-2">
            <span className="min-w-0"><span className="font-medium">{p.name}</span> <span className="text-muted-foreground">· {p.client}</span>
              {all ? <span className="mt-1 flex items-center gap-2 text-xs text-muted-foreground"><span className="h-1.5 w-24 overflow-hidden rounded-full bg-surface-2"><span className="block h-full rounded-full bg-accent" style={{ width: `${(done / all) * 100}%` }} /></span>{done} of {all} tasks done</span> : null}</span>
            <Badge variant={healthTone(projectHealth(p, milestones, tasks)) as "neutral"}>{projectHealth(p, milestones, tasks)}</Badge></Link>; })}
        </CardContent>
      </Card>
    </>
  );
}

function ProjectsView({ me }: { me: string }) {
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const tasks = useProjectsStore((state) => state.tasks);
  const addProject = useProjectsStore((state) => state.addProject);
  const closeProject = useProjectsStore((state) => state.closeProject);
  const lines = useFinanceStore((state) => state.budgetLines);
  const [form, setForm] = React.useState({ name: "", client: "", customerId: "", type: PROJECT_TYPES[0] as string, owner: me, ownerId: "", start: TODAY, end: addDays(TODAY, 60), budget: "", budgetLineId: "" });
  const [saving, setSaving] = React.useState(false);
  // The server's copy of each project's core fields is loaded when the screen opens (real mode only).
  React.useEffect(() => {
    refreshProjectRecords().catch(() => {
      /* the screen keeps its own copy if the server cannot be reached */
    });
    // The budget lines a project draws from are the server's too; the Finance screen is not opened first.
    syncBudgetLines().catch(() => {
      /* the choice stays empty until the server can be reached */
    });
  }, []);
  // The company directory, for choosing an owner by account (real mode only).
  const people = useDirectory();
  const links = useCrmLinkOptions();
  const set = (patch: Partial<typeof form>) => setForm((current) => ({ ...current, ...patch }));
  const params = useSearchParams();
  type Health = "all" | "late" | "at risk" | "on track" | "done";
  const [health, setHealth] = React.useState<Health>(() => { const asked = params.get("health"); return asked === "late" || asked === "at risk" || asked === "on track" || asked === "done" ? asked : "all"; });
  const [picked, setPicked] = React.useState(() => params.get("project") ?? "");
  const healthOf = (p: Project) => projectHealth(p, milestones, tasks);
  const shown = projects.filter((p) => (health === "all" || healthOf(p) === health) && (!picked || p.id === picked));
  const pickedProject = projects.find((p) => p.id === picked);

  async function save() {
    if (saving) return;
    setSaving(true);
    try {
      const ownerChosen = form.ownerId || undefined;
      const problem = await addProject({ name: form.name, client: form.client.trim() || links.customers.find((c) => c.id === form.customerId)?.label || "Internal", customerId: form.customerId || undefined, type: form.type as Project["type"], owner: form.owner.trim() || me, start: form.start, end: form.end, budget: Number(form.budget), budgetLineId: form.budgetLineId }, me);
      if (problem) return toast.error(problem);
      toast.success("Project created; its budget is drawn from the fund line");
      setForm({ ...form, name: "", client: "", customerId: "", budget: "" });
      // The project's timeline and team are created with it. A failure here is reported, never blocks the project.
      const created = useProjectsStore.getState().projects.at(-1);
      if (created) {
        mirrorNewProject(created, created.owner, ownerChosen)
          .then((links) => { if (Object.keys(links).length > 0) useProjectsStore.getState().linkPeople(created.id, links); })
          .catch((error: unknown) => toast.warning(`Project saved here, but not on the server: ${message(error)}`));
        syncProjectTimeline(created, projectPersonRefs(created, [], [], created.id))
          .then((result) => {
            if (result) useProjectsStore.getState().linkPeople(created.id, result.links);
            if (result && result.unmatched.length > 0) toast.warning(`Timeline created. Could not match: ${describeUnmatched(result.unmatched)}. Fix the names, then sync the team.`);
          })
          .catch((error: unknown) => toast.error(`Timeline not created: ${message(error)}`));
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">New project</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">The budget is drawn from the chosen budget line in Finance, so the line&apos;s remaining balance stays correct. A project cannot spend more than its line has left.</p>
          <div className="grid gap-3 sm:grid-cols-4">
            <div className="flex flex-col gap-1.5 sm:col-span-2"><Label htmlFor="pj-name">Name</Label><Input id="pj-name" value={form.name} onChange={(e) => set({ name: e.target.value })} /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-client">Client (blank for internal)</Label><Input id="pj-client" value={form.client} onChange={(e) => set({ client: e.target.value, customerId: "" })} /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-customer">CRM customer (who is billed)</Label><select id="pj-customer" className={selectClass} value={form.customerId} onChange={(e) => { const picked = links.customers.find((c) => c.id === e.target.value); set({ customerId: e.target.value, client: picked?.label ?? form.client }); }}><option value="">None, not billed</option>{links.customers.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}</select></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-type">Type</Label><select id="pj-type" className={selectClass} value={form.type} onChange={(e) => set({ type: e.target.value })}>{PROJECT_TYPES.map((t) => <option key={t}>{t}</option>)}</select></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-owner">Owner</Label>{people.length === 0 ? <Input id="pj-owner" value={form.owner} onChange={(e) => set({ owner: e.target.value, ownerId: "" })} /> : <select id="pj-owner" className={selectClass} value={form.ownerId} onChange={(e) => { const person = people.find((p) => p.user_id === e.target.value); set({ owner: person?.name ?? "", ownerId: e.target.value }); }}><option value="">Choose a person…</option>{people.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select>}</div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-start">Start</Label><Input id="pj-start" type="date" value={form.start} onChange={(e) => set({ start: e.target.value })} /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-end">End</Label><Input id="pj-end" type="date" value={form.end} onChange={(e) => set({ end: e.target.value })} /></div>
            <div className="flex flex-col gap-1.5"><Label htmlFor="pj-budget">Budget (₹)</Label><Input id="pj-budget" type="number" min={0} value={form.budget} onChange={(e) => set({ budget: e.target.value })} /></div>
            <div className="flex flex-col gap-1.5 sm:col-span-2"><Label htmlFor="pj-line">Budget line</Label><select id="pj-line" className={selectClass} value={form.budgetLineId} onChange={(e) => set({ budgetLineId: e.target.value })}><option value="">Choose…</option>{lines.map((l) => <option key={l.id} value={l.id}>{l.name} · {money(l.allocated - l.drawn)} left</option>)}</select></div>
          </div>
          <Button className="w-fit" disabled={saving} onClick={save}>{saving ? "Creating…" : "Create project"}</Button>
        </CardContent>
      </Card>
      {projects.length > 0 ? <div className="flex flex-wrap items-center justify-between gap-2">
        <FilterChips<Health> label="Show projects" value={health} onChange={(value) => { setHealth(value); setPicked(""); }} options={[{ value: "all", label: "All", count: projects.length }, ...(["late", "at risk", "on track", "done"] as const).map((value) => ({ value, label: value === "done" ? "Closed" : value[0].toUpperCase() + value.slice(1), count: projects.filter((p) => healthOf(p) === value).length, tone: value === "late" || value === "at risk" ? "warning" as const : undefined }))]} />
        {pickedProject ? <p className="text-xs text-muted-foreground">Showing {pickedProject.name} only. <button type="button" className="text-accent hover:underline" onClick={() => setPicked("")}>Show all</button></p> : null}
      </div> : null}
      <Card>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[760px] text-sm">
            <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Project</th><th className="px-4 py-2">Type</th><th className="px-4 py-2">Owner</th><th className="px-4 py-2">End</th><th className="px-4 py-2 text-right">Budget</th><th className="px-4 py-2">Health</th><th className="px-4 py-2" /></tr></thead>
            <tbody>
              {projects.length === 0 ? <tr><td colSpan={7} className="px-4 py-6 text-center text-muted-foreground">No projects yet.</td></tr> : null}
              {projects.length > 0 && shown.length === 0 ? <tr><td colSpan={7} className="px-4 py-6 text-center text-muted-foreground">No project is {health === "done" ? "closed" : health}. <button type="button" className="text-accent hover:underline" onClick={() => { setHealth("all"); setPicked(""); }}>Show all</button></td></tr> : null}
              {shown.map((p) => {
                const health = projectHealth(p, milestones, tasks);
                return (
                  <tr key={p.id} className="border-b border-border last:border-0">
                    <td className="px-4 py-3 font-medium">{p.name}<span className="block text-xs text-muted-foreground">{p.client} · {milestones.filter((m) => m.projectId === p.id).length} milestones · {tasks.filter((t) => t.projectId === p.id && t.status !== "done").length} open tasks</span></td>
                    <td className="px-4 py-3">{p.type}</td>
                    <td className="px-4 py-3">{p.owner}</td>
                    <td className="px-4 py-3">{p.end}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{money(p.budget)}</td>
                    <td className="px-4 py-3"><Badge variant={healthTone(health) as "neutral"}>{health}</Badge></td>
                    <td className="px-4 py-3 text-right">{p.status === "done" ? <span className="text-xs text-muted-foreground">Closed</span> : <Button size="sm" variant="ghost" onClick={async () => { const closed = await closeProject(p.id, me); if ("problem" in closed) toast.error(closed.problem); else { toast.success(`${p.name} closed${closed.released ? "; unused budget released" : ""}. Closure summary saved.`); archiveProjectTimeline(p.id).catch((error: unknown) => toast.error(`Timeline not closed: ${message(error)}`)); } }}>Close project</Button>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </>
  );
}

function MilestonesView({ me }: { me: string }) {
  React.useEffect(() => {
    const ids = [...new Set(useProjectsStore.getState().milestones.map((m) => m.projectId))];
    for (const id of ids) refreshMilestones(id).catch(() => { /* keep the screen's copy */ });
  }, []);
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const addMilestone = useProjectsStore((state) => state.addMilestone);
  const complete = useProjectsStore((state) => state.completeMilestone);
  const accept = useProjectsStore((state) => state.acceptMilestone);
  const invoices = useFinanceStore((state) => state.invoices);
  const creditNotes = useFinanceStore((state) => state.creditNotes);
  const raiseDispute = useProjectsStore((state) => state.raiseDispute);
  const resolveDispute = useProjectsStore((state) => state.resolveDispute);
  const [disputeFor, setDisputeFor] = React.useState("");
  const [disputeReason, setDisputeReason] = React.useState("");
  const [projectId, setProjectId] = React.useState("");
  const [name, setName] = React.useState("");
  const [due, setDue] = React.useState(TODAY);
  const [amount, setAmount] = React.useState("");

  const [accepting, setAccepting] = React.useState<Milestone | null>(null);
  async function acceptOne(m: Milestone, sameState: boolean | null, billTo?: { customer: string; company: string }) {
    const problem = await accept(m.id, me, sameState, billTo);
    if (problem) return problem;
    mirrorMilestoneStatus(m.projectId, m.id, "accepted").catch((error: unknown) => toast.warning(`Not accepted on the server: ${message(error)}`));
    toast.success(m.amount > 0 ? "Accepted; invoice created in Finance" : "Accepted");
    return null;
  }

  const open = milestones.filter((m) => m.dispute);
  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Disputes · {open.length} open</CardTitle></CardHeader>
        <CardContent className="grid gap-3 text-sm">
          <p className="text-xs text-muted-foreground">A disputed milestone cannot be accepted or billed until the dispute is resolved. An accepted milestone is already billed, so it is handled as a credit note in Finance.</p>
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Milestone in dispute" className={selectClass} value={disputeFor} onChange={(e) => setDisputeFor(e.target.value)}><option value="">Milestone…</option>{milestones.filter((m) => m.status !== "accepted" && !m.dispute).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</select>
            <Input aria-label="What is in dispute" placeholder="What is in dispute" value={disputeReason} onChange={(e) => setDisputeReason(e.target.value)} />
            <Button disabled={!disputeFor || disputeReason.trim().length < 5} onClick={() => { const p = raiseDispute(disputeFor, disputeReason, me); if (p) toast.error(p); else { toast.success("Milestone is in dispute; billing is stopped"); setDisputeFor(""); setDisputeReason(""); } }}>Raise dispute</Button>
          </div>
          {open.map((m) => (
            <div key={m.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2 last:border-0">
              <span>{m.name} · <span className="text-muted-foreground">{m.dispute?.reason} · raised by {m.dispute?.raisedBy} on {m.dispute?.date}</span></span>
              <Button size="sm" variant="secondary" onClick={() => { const p = resolveDispute(m.id, me); if (p) toast.error(p); else toast.success("Dispute resolved"); }}>Resolve dispute</Button>
            </div>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle className="text-base">Add a milestone</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">Accepting a milestone creates an invoice for its amount in Finance. The person who completed the milestone cannot accept it.</p>
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Project" className={selectClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}><option value="">Project…</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <Input aria-label="Milestone name" placeholder="Milestone" value={name} onChange={(e) => setName(e.target.value)} />
            <Input aria-label="Due date" type="date" value={due} onChange={(e) => setDue(e.target.value)} />
            <Input aria-label="Billing amount" type="number" min={0} placeholder="Amount (₹, before GST)" value={amount} onChange={(e) => setAmount(e.target.value)} />
          </div>
          <Button className="w-fit" disabled={!projectId || name.trim().length < 3} onClick={() => { const p = addMilestone({ projectId, name, due, amount: Number(amount) || 0 }); if (p) return toast.error(p); const added = useProjectsStore.getState().milestones.at(-1); if (added) mirrorMilestone(projectId, added).catch((error: unknown) => toast.warning(`Milestone saved here, not on the server: ${message(error)}`)); toast.success("Milestone added"); setName(""); setAmount(""); }}>Add milestone</Button>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[760px] text-sm">
            <thead><tr className="border-b border-border bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2">Milestone</th><th className="px-4 py-2">Project</th><th className="px-4 py-2">Due</th><th className="px-4 py-2 text-right">Amount</th><th className="px-4 py-2">Status</th><th className="px-4 py-2" /></tr></thead>
            <tbody>
              {milestones.length === 0 ? <tr><td colSpan={6} className="px-4 py-6 text-center text-muted-foreground">No milestones yet.</td></tr> : null}
              {milestones.map((m) => {
                const project = projects.find((p) => p.id === m.projectId);
                const invoice = m.invoiceNumber ? invoices.find((i) => i.number === m.invoiceNumber) : undefined;
                return (
                  <tr key={m.id} className="border-b border-border last:border-0">
                    <td className="px-4 py-3 font-medium">{m.name}{m.invoiceNumber ? <span className="block text-xs text-muted-foreground">Invoice {m.invoiceNumber} · {invoice ? money(dueAmount(invoice, creditNotes)) + " due" : ""}</span> : null}</td>
                    <td className="px-4 py-3">{project?.name}</td>
                    <td className="px-4 py-3">{m.due}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{money(m.amount)}</td>
                    <td className="px-4 py-3"><Badge variant={m.status === "accepted" ? "success" : m.status === "done" ? "warning" : "neutral"}>{m.status}</Badge>{m.dispute ? <Badge variant="danger" className="ml-1">in dispute</Badge> : null}{m.acceptedBy ? <span className="block text-xs text-muted-foreground">accepted by {m.acceptedBy}</span> : null}</td>
                    <td className="px-4 py-3 text-right"><div className="flex justify-end gap-1">
                      {m.status === "planned" ? <Button size="sm" variant="secondary" onClick={() => { const p = complete(m.id, me); if (p) toast.error(p); else { mirrorMilestoneStatus(m.projectId, m.id, "done").catch((error: unknown) => toast.warning(`Not updated on the server: ${message(error)}`)); toast.success("Marked complete"); } }}>Mark complete</Button> : null}
                      {m.status === "done" && m.dispute ? <span className="self-center text-xs text-muted-foreground">Resolve the dispute to accept</span> : null}
                      {m.status === "done" && !m.dispute && m.completedBy === me ? <span className="self-center text-xs text-muted-foreground">Completed by you — someone else must accept</span> : null}
                      {m.status === "done" && !m.dispute && m.completedBy !== me ? <Button size="sm" variant="secondary" onClick={() => { if (m.amount > 0) setAccepting(m); else void acceptOne(m, null).then((p) => { if (p) toast.error(p); }); }}>Accept</Button> : null}
                    </div></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>
      {accepting ? <AcceptMilestoneDialog milestone={accepting} project={projects.find((p) => p.id === accepting.projectId)} onAccept={(sameState, billTo) => acceptOne(accepting, sameState, billTo)} onClose={() => setAccepting(null)} /> : null}
    </>
  );
}

/** Accepting a milestone bills it: says whom and how much, and asks for the place of supply when Janus does not know it. */
function AcceptMilestoneDialog({ milestone, project, onAccept, onClose }: { milestone: Milestone; project: Project | undefined; onAccept: (sameState: boolean | null, billTo: { customer: string; company: string }) => Promise<string | null>; onClose: () => void }) {
  // Billing the project is enough to learn whom to bill and their state: opening them in the CRM is not needed.
  const bills = can(useSession(), "billing:manage");
  const lookup = useApi<{ customerState: string | null; customer: string | null; customerCompany: string | null }>(project?.customerId && bills ? `/project-records/${encodeURIComponent(project.id)}/customer-state` : null);
  const customers = useCrmLinkOptions().customers;
  const linkCustomer = useProjectsStore((state) => state.linkCustomer);
  const me = useSession().user.name ?? "";
  const [pickedId, setPickedId] = React.useState("");
  const picked = customers.find((c) => c.id === pickedId);
  const linked = lookup.data?.customer ? lookup.data : null;
  const billTo = picked ? { customer: picked.label, company: "" } : linked ? { customer: linked.customer ?? "", company: linked.customerCompany ?? "" } : null;
  const known = useSupply(billTo?.customer ?? "", billTo?.company ?? "", !picked && linked ? { state: linked.customerState } : null);
  const [supply, setSupply] = React.useState<boolean | null>(null);
  const sameState = supply ?? known.sameState;
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState("");
  // Asked for only when the project has no customer that can be billed.
  const needsCustomer = bills && !linked && !(project?.customerId && lookup.loading);

  async function save() {
    if (!billTo) return setError("Link the CRM customer this project is for. A milestone is billed to nobody else.");
    if (sameState === null) return setError("Choose whether the client is in your state.");
    setSaving(true);
    if (picked && project) linkCustomer(project.id, picked.id, picked.label, me);
    const problem = await onAccept(sameState, billTo);
    setSaving(false);
    if (problem) setError(problem); else onClose();
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader><DialogTitle>Accept {milestone.name}</DialogTitle><DialogDescription>{billTo ? `This bills ${billTo.customer} ${money(milestone.amount)} plus 18% GST, due in 30 days.` : !bills ? "Accepting this milestone raises an invoice, which needs access to Finance." : needsCustomer ? `This project has no CRM customer, so its ${money(milestone.amount)} cannot be billed yet.` : "Finding the customer to bill…"}</DialogDescription></DialogHeader>
        {needsCustomer ? customers.length ? <div className="flex flex-col gap-1.5"><Label htmlFor="ms-customer">CRM customer</Label><select id="ms-customer" className={selectClass} value={pickedId} onChange={(e) => { setPickedId(e.target.value); setSupply(null); setError(""); }}><option value="">Choose the customer…</option>{customers.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}</select><p className="text-xs text-muted-foreground">The project is linked to them, and the invoice goes in their name.</p></div> : <p className="text-sm text-muted-foreground">Ask someone who can open this customer in the CRM to link them to the project.</p> : null}
        {billTo ? <PlaceOfSupplyField id="ms-supply" value={sameState} why={known.why} onChange={setSupply} /> : null}
        {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
        <DialogFooter><Button variant="secondary" onClick={onClose}>Cancel</Button><Button disabled={saving || !billTo} onClick={save}>{saving ? "Accepting…" : "Accept and invoice"}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TasksView() {
  React.useEffect(() => {
    const ids = [...new Set(useProjectsStore.getState().tasks.map((t) => t.projectId))];
    for (const id of ids) refreshTasks(id).catch(() => { /* keep the screen's copy */ });
  }, []);
  const projects = useProjectsStore((state) => state.projects);
  const tasks = useProjectsStore((state) => state.tasks);
  const addTask = useProjectsStore((state) => state.addTask);
  const setStatus = useProjectsStore((state) => state.setTaskStatus);
  const [projectId, setProjectId] = React.useState("");
  const [title, setTitle] = React.useState("");
  const [assignee, setAssignee] = React.useState("");
  const [due, setDue] = React.useState(addDays(TODAY, 7));
  const params = useSearchParams();
  type Show = "open" | "overdue" | "mine" | "done" | "all";
  const [show, setShow] = React.useState<Show>(() => params.get("show") === "overdue" ? "overdue" : "open");
  const [onProject, setOnProject] = React.useState("");
  const me = useSession().user.name ?? "";
  const late = (t: (typeof tasks)[number]) => t.status !== "done" && t.due < TODAY;
  const match = (t: (typeof tasks)[number], kind: Show) => kind === "all" || (kind === "open" ? t.status !== "done" : kind === "overdue" ? late(t) : kind === "done" ? t.status === "done" : t.status !== "done" && t.assignee.toLowerCase() === me.toLowerCase());
  const inProject = tasks.filter((t) => !onProject || t.projectId === onProject);
  const shown = inProject.filter((t) => match(t, show)).sort((a, b) => Number(b.status !== "done") - Number(a.status !== "done") || a.due.localeCompare(b.due));

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Add a task</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Project" className={selectClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}><option value="">Project…</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <Input aria-label="Task title" placeholder="Task" value={title} onChange={(e) => setTitle(e.target.value)} />
            <Input aria-label="Assignee" placeholder="Assignee" value={assignee} onChange={(e) => setAssignee(e.target.value)} />
            <Input aria-label="Due date" type="date" value={due} onChange={(e) => setDue(e.target.value)} />
          </div>
          <Button className="w-fit" disabled={!projectId || title.trim().length < 3 || assignee.trim().length < 2} onClick={() => { const p = addTask({ projectId, milestoneId: null, title, assignee: assignee.trim(), due }); if (p) return toast.error(p); const added = useProjectsStore.getState().tasks.at(-1); if (added) mirrorTask(projectId, added).catch((error: unknown) => toast.warning(`Task saved here, not on the server: ${message(error)}`)); toast.success("Task added"); setTitle(""); }}>Add task</Button>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="grid grid-cols-1 gap-2 p-4 text-sm">
          {tasks.length > 0 ? <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <FilterChips<Show> label="Show tasks" value={show} onChange={setShow} options={[{ value: "open", label: "Open", count: inProject.filter((t) => match(t, "open")).length }, { value: "overdue", label: "Overdue", count: inProject.filter(late).length, tone: "warning" }, ...(me ? [{ value: "mine" as const, label: "Mine", count: inProject.filter((t) => match(t, "mine")).length }] : []), { value: "done", label: "Done", count: inProject.filter((t) => t.status === "done").length }, { value: "all", label: "All", count: inProject.length }]} />
            {projects.length > 1 ? <select aria-label="Tasks for project" className="h-8 max-w-full rounded-md border border-input bg-surface px-2 text-xs" value={onProject} onChange={(e) => setOnProject(e.target.value)}><option value="">Every project</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select> : null}
          </div> : null}
          {tasks.length === 0 ? <p className="text-muted-foreground">No tasks yet.</p> : null}
          {tasks.length > 0 && shown.length === 0 ? <p className="text-muted-foreground">No task here. <button type="button" className="text-accent hover:underline" onClick={() => { setShow("all"); setOnProject(""); }}>Show all</button></p> : null}
          {shown.map((t) => {
            const project = projects.find((p) => p.id === t.projectId);
            const overdue = t.status !== "done" && t.due < TODAY;
            return (
              <div key={t.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2 last:border-0">
                <span><span className="font-medium">{t.title}</span> · {project?.name} · {t.assignee} · due {t.due}{overdue ? <Badge variant="warning" className="ml-2">overdue</Badge> : null}</span>
                <select aria-label={`Status of ${t.title}`} className="h-8 rounded-md border border-input bg-surface px-2 text-xs" value={t.status} onChange={(e) => { setStatus(t.id, e.target.value as typeof t.status); mirrorTaskStatus(t.projectId, t.id, e.target.value as "todo" | "doing" | "done").catch((error: unknown) => toast.warning(`Not updated on the server: ${message(error)}`)); }}><option value="todo">To do</option><option value="doing">Doing</option><option value="done">Done</option></select>
              </div>
            );
          })}
        </CardContent>
      </Card>
    </>
  );
}

function ChangesView({ me }: { me: string }) {
  const projects = useProjectsStore((state) => state.projects);
  const changes = useProjectsStore((state) => state.changes);
  const requestChange = useProjectsStore((state) => state.requestChange);
  const decide = useProjectsStore((state) => state.decideChange);
  const versions = useProjectsStore((state) => state.versions);
  const [projectId, setProjectId] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [budgetChange, setBudgetChange] = React.useState("0");
  const [dayChange, setDayChange] = React.useState("0");
  const [busy, setBusy] = React.useState(false);
  // The server keeps the changes: those asked for or decided elsewhere show here too.
  React.useEffect(() => {
    refreshProjectChanges(me).catch(() => { /* the screen keeps its own copy if the server cannot be reached */ });
  }, [me]);
  async function run(work: Promise<string | null>, success: string) {
    setBusy(true);
    const problem = await work;
    setBusy(false);
    if (problem) toast.error(problem);
    else toast.success(success);
    return !problem;
  }

  return (
    <>
      <Card>
        <CardHeader><CardTitle className="text-base">Plan versions</CardTitle></CardHeader>
        <CardContent className="grid gap-3 text-sm">
          <p className="text-xs text-muted-foreground">Each approved change adds a version. Earlier versions are kept, so the plan can be read as it was before any change.</p>
          {versions.length === 0 ? <p className="text-muted-foreground">No change has been approved yet, so there is only the plan as first set.</p> : null}
          {projects.filter((p) => versions.some((v) => v.projectId === p.id)).map((p) => (
            <div key={p.id} className="grid gap-1">
              <p className="font-medium">{p.name}</p>
              {versions.filter((v) => v.projectId === p.id).map((v) => (
                <p key={v.id} className="text-xs text-muted-foreground">v{v.number} · budget {money(v.budget)} · ends {v.end} · {v.note} · by {v.by} on {v.date}</p>
              ))}
            </div>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle className="text-base">Request a change</CardTitle></CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">Approval by someone other than the requester. Approving changes the project&apos;s budget and end date, draws or releases the difference on its budget line, and keeps a record of the decision.</p>
          <div className="grid gap-3 sm:grid-cols-4">
            <select aria-label="Project" className={selectClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}><option value="">Project…</option>{projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
            <Input aria-label="Change description" className="sm:col-span-2" placeholder="What changes" value={description} onChange={(e) => setDescription(e.target.value)} />
            <Input aria-label="Budget change" type="number" value={budgetChange} onChange={(e) => setBudgetChange(e.target.value)} />
            <Input aria-label="Days change" type="number" value={dayChange} onChange={(e) => setDayChange(e.target.value)} />
          </div>
          <Button className="w-fit" disabled={busy || !projectId || description.trim().length < 5} onClick={async () => { if (await run(requestChange({ projectId, description, budgetChange: Number(budgetChange), dayChange: Number(dayChange) }, me), "Change request sent")) setDescription(""); }}>Send request</Button>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="grid gap-2 p-4 text-sm">
          {changes.length === 0 ? <p className="text-muted-foreground">No change requests yet.</p> : null}
          {changes.map((c) => {
            const project = projects.find((p) => p.id === c.projectId);
            return (
              <div key={c.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2 last:border-0">
                <span>{project?.name} · {c.description} · budget {c.budgetChange >= 0 ? "+" : ""}{money(c.budgetChange)} · {c.dayChange >= 0 ? "+" : ""}{c.dayChange} days · by {c.requestedBy}</span>
                {c.status === "pending" ? <span className="flex gap-1"><Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(decide(c.id, true, me), "Change approved")}>Approve</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(decide(c.id, false, me), "Change rejected")}>Reject</Button></span> : <Badge variant={c.status === "approved" ? "success" : "danger"}>{c.status}</Badge>}
              </div>
            );
          })}
        </CardContent>
      </Card>
    </>
  );
}

function ClientView() {
  const projects = useProjectsStore((state) => state.projects);
  const milestones = useProjectsStore((state) => state.milestones);
  const tasks = useProjectsStore((state) => state.tasks);
  const clients = Array.from(new Set(projects.map((p) => p.client)));
  if (clients.length === 0) return <Card><CardContent className="p-6 text-sm text-muted-foreground">No client projects yet.</CardContent></Card>;
  return (
    <>
      {clients.map((client) => (
        <Card key={client}>
          <CardHeader><CardTitle className="text-base">{client}</CardTitle></CardHeader>
          <CardContent className="grid gap-2 text-sm">
            {projects.filter((p) => p.client === client).map((p) => (
              <div key={p.id}>
                <p className="font-medium">{p.name} <Badge variant={healthTone(projectHealth(p, milestones, tasks)) as "neutral"}>{projectHealth(p, milestones, tasks)}</Badge></p>
                <p className="text-xs text-muted-foreground">Milestones delivered: {milestones.filter((m) => m.projectId === p.id && m.status === "accepted").length} of {milestones.filter((m) => m.projectId === p.id).length} accepted · open tasks: {tasks.filter((t) => t.projectId === p.id && t.status !== "done").length}</p>
              </div>
            ))}
          </CardContent>
        </Card>
      ))}
    </>
  );
}
