"use client";

import { api, APIError } from "@/lib/api/client";
import type { ServerMovement } from "@/lib/finance/finance-records";
import { storeOpened } from "@/lib/stores/workspace-storage";


/** The project has no record on the server yet (it was created before the server mirror), so the change stays on this screen. */
export class ProjectNotOnServer extends Error {
  constructor() {
    super("This project is not on the server yet, so this change is saved on this screen only.");
  }
}

/**
 * Keeps the server's typed project record in step with the project the screens show. The screens still save
 * locally (the budget draw happens in the finance store), so this is a mirror: create it when the project is
 * created, mark it done when the project closes. A failure is reported by the caller and never undoes the local change.
 */
export async function createProjectRecord(project: {
  id: string;
  name: string;
  client: string;
  status: string;
  budget: number;
  start: string;
  end: string;
}): Promise<void> {
  await api("/project-records", {
    method: "POST",
    body: JSON.stringify({
      external_key: project.id,
      name: project.name,
      client: project.client || "Internal",
      status: project.status === "done" ? "done" : project.status === "active" ? "active" : "planned",
      budget: project.budget.toFixed(2),
      start_on: project.start,
      end_on: project.end,
    }),
  });
}

/**
 * Closes a project on the server, which releases to its budget line what it drew and `cost` did not use.
 * Returns that release, or null when there was nothing to hand back.
 */
export async function closeProjectRecord(projectId: string, cost: number): Promise<ServerMovement | null> {
  try {
    const closed = await api<{ budget_move: ServerMovement | null }>(`/project-records/${encodeURIComponent(projectId)}/close`, {
      method: "POST",
      body: JSON.stringify({ cost: cost.toFixed(2) }),
    });
    return closed.budget_move;
  } catch (error) {
    notOnServer(error, "close it");
  }
}

/**
 * Mirrors a new project and records its owner's company account, matched by name. Returns the links so the
 * screen data can store the same account ID. A name with no single account is left unlinked, not guessed.
 */
export async function mirrorNewProject(
  project: { id: string; name: string; client: string; status: string; budget: number; start: string; end: string },
  ownerName: string,
  chosenOwnerId?: string,
): Promise<Record<string, string>> {
  // A person picked from the directory is used as they are. Otherwise the name is matched, and never guessed.
  let ownerUserId = chosenOwnerId;
  if (!ownerUserId) {
    const directory = await api<{ user_id: string; name: string }[]>("/project-timelines/directory");
    const key = ownerName.trim().replace(/\s+/g, " ").toLowerCase();
    const matches = directory.filter((person) => person.name.trim().replace(/\s+/g, " ").toLowerCase() === key);
    ownerUserId = matches.length === 1 ? matches[0].user_id : undefined;
  }
  await api("/project-records", {
    method: "POST",
    body: JSON.stringify({
      external_key: project.id,
      name: project.name,
      client: project.client || "Internal",
      status: project.status === "active" ? "active" : "planned",
      budget: project.budget.toFixed(2),
      start_on: project.start,
      end_on: project.end,
      owner_user_id: ownerUserId ?? null,
    }),
  });
  return ownerUserId ? { [ownerName.trim()]: ownerUserId } : {};
}

/**
 * Brings the core fields of projects that exist on the server into the screen data: name, client, status,
 * budget and dates. Projects only on the screens are left as they are. Milestones, tasks and the budget line
 * stay where they are until those move to the server too.
 */
export async function refreshProjectRecords(): Promise<void> {
  const records = await api<
    { external_key: string; name: string; client: string; status: string; budget: string; start_on: string; end_on: string }[]
  >("/project-records");
  const { useProjectsStore } = await import("@/lib/stores/projects-store");
  const byKey = new Map(records.map((r) => [r.external_key, r]));
  useProjectsStore.setState((state) => ({
    projects: state.projects.map((p) => {
      const r = byKey.get(p.id);
      if (!r) return p;
      return {
        ...p,
        name: r.name,
        // A customer linked after the project was made names it better than the "Internal" it started with.
        client: r.client === "Internal" && p.customerId ? p.client : r.client,
        status: r.status as typeof p.status,
        budget: Number(r.budget),
        start: r.start_on,
        end: r.end_on,
      };
    }),
  }));
}

/** A project change request as the server keeps it. */
export interface ServerChange {
  id: string;
  project_key: string;
  description: string;
  budget_change: string;
  day_change: number;
  status: "pending" | "approved" | "rejected";
  requested_by_name: string;
  decided_by_name: string | null;
  /** What approving it drew or released on the project's budget line. */
  budget_move?: ServerMovement | null;
}

function notOnServer(error: unknown, then: string): never {
  if (error instanceof APIError && error.status === 404 && error.code === "not_found") throw new Error(`This project is not on the server yet. Open Projects again while connected so it is copied there, then ${then}.`);
  throw error;
}

/**
 * Asks for a change to a project's budget or end date. The server keeps it, and someone else decides it there.
 * `screenId` is the id of a change only the screens had: the server answers a repeat of it with the one it has.
 */
export async function sendProjectChange(projectId: string, change: { description: string; budgetChange: number; dayChange: number }, screenId?: string): Promise<ServerChange> {
  try {
    return await api<ServerChange>(`/project-records/${encodeURIComponent(projectId)}/changes`, {
      method: "POST",
      body: JSON.stringify({ description: change.description, budget_change: change.budgetChange.toFixed(2), day_change: Math.trunc(change.dayChange), screen_id: screenId }),
    });
  } catch (error) {
    notOnServer(error, "send the change");
  }
}

/** Approves or rejects a change on the server, which moves the project's budget and end date when it is approved. */
export async function decideProjectChange(projectId: string, serverId: string, approve: boolean): Promise<ServerChange> {
  return api<ServerChange>(`/project-records/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(serverId)}/decision`, {
    method: "POST",
    body: JSON.stringify({ approve }),
  });
}

/**
 * Brings the company's change requests from the server into the screen data, so changes asked for or decided
 * elsewhere show here. A change this person asked for before changes were saved on the server is sent there now,
 * as theirs; one someone else asked for waits for them.
 */
export async function refreshProjectChanges(me: string): Promise<void> {
  const { useProjectsStore } = await import("@/lib/stores/projects-store");
  // The store's own requests must be here first: they are matched with the server's below.
  await storeOpened(useProjectsStore);
  const known = new Set((await api<{ external_key: string }[]>("/project-records")).map((record) => record.external_key));
  for (const change of useProjectsStore.getState().changes) {
    if (change.serverId || change.status !== "pending" || change.requestedBy !== me || !known.has(change.projectId)) continue;
    const saved = await sendProjectChange(change.projectId, change, change.id);
    useProjectsStore.setState((state) => ({ changes: state.changes.map((c) => (c.id === change.id ? { ...c, serverId: saved.id } : c)) }));
  }
  const rows = await api<ServerChange[]>("/project-records/changes");
  useProjectsStore.setState((state) => {
    const local = new Map(state.changes.filter((c) => c.serverId).map((c) => [c.serverId, c]));
    const fromServer = rows.map((row) => ({
      id: local.get(row.id)?.id ?? `chg-${row.id}`,
      serverId: row.id,
      projectId: row.project_key,
      description: row.description,
      budgetChange: Number(row.budget_change),
      dayChange: row.day_change,
      status: row.status,
      requestedBy: row.requested_by_name,
      decidedBy: row.decided_by_name ?? undefined,
    }));
    return { changes: [...fromServer, ...state.changes.filter((c) => !c.serverId)] };
  });
}

/** Mirrors a new milestone of a project that has a server record. A project without one is skipped quietly. */
export async function mirrorMilestone(
  projectId: string,
  milestone: { id: string; name: string; due: string; amount: number },
): Promise<void> {
  try {
    await api(`/project-records/${encodeURIComponent(projectId)}/milestones`, {
      method: "POST",
      body: JSON.stringify({ external_key: milestone.id, name: milestone.name, due_on: milestone.due, amount: milestone.amount.toFixed(2) }),
    });
  } catch (error) {
    if (error instanceof APIError && error.code === "already_exists") return;
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
}

/** Moves a mirrored milestone to done or accepted on the server. The server enforces the same rules as the screen. */
export async function mirrorMilestoneStatus(projectId: string, milestoneId: string, status: "done" | "accepted"): Promise<void> {
  try {
    await api(`/project-records/${encodeURIComponent(projectId)}/milestones/${encodeURIComponent(milestoneId)}/status`, {
      method: "POST",
      body: JSON.stringify({ status }),
    });
  } catch (error) {
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
}

/** Brings the status of mirrored milestones of one project into the screen data. */
export async function refreshMilestones(projectId: string): Promise<void> {
  let rows: { external_key: string; status: string; name: string; amount: string }[];
  try {
    rows = await api(`/project-records/${encodeURIComponent(projectId)}/milestones`);
  } catch (error) {
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
  const { useProjectsStore } = await import("@/lib/stores/projects-store");
  const byKey = new Map(rows.map((r) => [r.external_key, r]));
  useProjectsStore.setState((state) => ({
    milestones: state.milestones.map((m) => {
      const r = byKey.get(m.id);
      if (!r) return m;
      return { ...m, status: r.status as typeof m.status, name: r.name, amount: Number(r.amount) };
    }),
  }));
}

async function accountFor(name: string): Promise<string | undefined> {
  const directory = await api<{ user_id: string; name: string }[]>("/project-timelines/directory");
  const key = name.trim().replace(/\s+/g, " ").toLowerCase();
  const matches = directory.filter((p) => p.name.trim().replace(/\s+/g, " ").toLowerCase() === key);
  return matches.length === 1 ? matches[0].user_id : undefined;
}

/** Mirrors a new task. The assignee is matched to one company account by name; an unmatched name is left unlinked. */
export async function mirrorTask(
  projectId: string,
  task: { id: string; title: string; milestoneId: string | null; assignee: string; due: string },
): Promise<void> {
  try {
    await api(`/project-records/${encodeURIComponent(projectId)}/tasks`, {
      method: "POST",
      body: JSON.stringify({
        external_key: task.id,
        title: task.title,
        milestone_key: task.milestoneId,
        assignee_user_id: (await accountFor(task.assignee)) ?? null,
        due_on: task.due,
      }),
    });
  } catch (error) {
    if (error instanceof APIError && error.code === "already_exists") return;
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
}

export async function mirrorTaskStatus(projectId: string, taskId: string, status: "todo" | "doing" | "done"): Promise<void> {
  try {
    await api(`/project-records/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/status`, {
      method: "POST",
      body: JSON.stringify({ status }),
    });
  } catch (error) {
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
}

/** Brings the status of mirrored tasks of one project into the screen data. */
export async function refreshTasks(projectId: string): Promise<void> {
  let rows: { external_key: string; status: string }[];
  try {
    rows = await api(`/project-records/${encodeURIComponent(projectId)}/tasks`);
  } catch (error) {
    if (error instanceof APIError && error.status === 404) throw new ProjectNotOnServer();
    throw error;
  }
  const { useProjectsStore } = await import("@/lib/stores/projects-store");
  const byKey = new Map(rows.map((r) => [r.external_key, r.status]));
  useProjectsStore.setState((state) => ({
    tasks: state.tasks.map((t) => (byKey.has(t.id) ? { ...t, status: byKey.get(t.id) as typeof t.status } : t)),
  }));
}

let repairing: Promise<number> | null = null;

/**
 * Copies to the server any project that exists only on the screens: its record and its timeline. A
 * project is saved on the screens first, and if the server was out of reach then, its milestones and
 * timeline had nowhere to live. Runs once at a time; returns how many projects were copied.
 */
export function repairMissingProjects(): Promise<number> {
  repairing ??= (async () => {
    const records = await api<{ external_key: string }[]>("/project-records");
    const known = new Set(records.map((record) => record.external_key));
    const { useProjectsStore } = await import("@/lib/stores/projects-store");
    const { syncProjectTimeline } = await import("@/lib/projects/timeline-sync");
    const { projectPersonRefs } = await import("@/lib/projects/timeline-team");
    let copied = 0;
    for (const project of useProjectsStore.getState().projects.filter((item) => !known.has(item.id))) {
      const links = await mirrorNewProject(project, project.owner);
      if (Object.keys(links).length > 0) useProjectsStore.getState().linkPeople(project.id, links);
      await syncProjectTimeline(project, projectPersonRefs(project, [], [], project.id));
      copied += 1;
    }
    return copied;
  })().finally(() => {
    repairing = null;
  });
  return repairing;
}
