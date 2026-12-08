import { formatDateTime } from "@/lib/format";
/**
 * Workflows (automations): the shapes the API returns, and helpers for the step tree.
 *
 * A workflow's steps are a list; an If/else step holds two more lists, `yes` and `no`. A step's
 * place is its path, as the API writes it: "2" for the third step, "2.yes.0" for the first step of
 * its Yes branch. Runs and test results name each step by that path.
 */

export type Choice = { value: string; label: string };
export type FieldType = "text" | "number" | "money" | "date" | "choice" | "user";
export type RecordField = { key: string; label: string; type: FieldType };

export type CatalogTrigger = {
  type: string;
  label: string;
  /** The record a run is about (null when it is run by hand). */
  record: string | null;
  /** Every record its steps can use: a deal gives the deal and its lead. */
  gives: string[];
  module: string;
  group: string;
  filters: string[];
};

export type CatalogStep = {
  type: string;
  label: string;
  hint: string;
  module: string;
  group: string;
  /** The record the step works on, which the trigger must give. */
  needs: string | null;
  permissions: string[];
  /** It can message customers. */
  outbound: boolean;
  /** An AI step: it needs the company's AI key. */
  ai?: boolean;
  supported: boolean;
};

/** A tool an "AI decides the next step" step or an agent may be given, with a permission mode. */
export type AiTool = { key: string; label: string; hint: string; write: boolean; needs: string | null; permissions: string[] };
export type AiMode = "allow" | "approval" | "off";

export type AutomationCatalog = {
  modules: { id: string; label: string; connected: boolean }[];
  triggers: CatalogTrigger[];
  actions: CatalogStep[];
  fields: Record<string, RecordField[]>;
  records: Record<string, string>;
  operators: { op: string; label: string; types: FieldType[] }[];
  waitUntil: { field: string; label: string }[];
  choices: Record<string, Choice[]>;
  /** About the person asking, whom runs act as once they publish. */
  you?: { wholeCompany: boolean; canApprove: boolean };
  /** The company's time zone, which schedules run in (e.g. "Asia/Kolkata"). */
  timezone?: string;
  /** Who may approve runs (approvals:manage), by name. */
  approvers?: string[];
  /** Whether the company has an AI key (AI steps are skipped without one). */
  aiKey?: boolean;
  aiTools?: AiTool[];
  /** Where an Ask AI to extract step may save a value (only into an empty field). */
  aiSaveTo?: Choice[];
};

export type Rule = { field: string; op: string; value?: string; valueLabel?: string };

export type WorkflowStep = {
  id: string;
  action: string;
  module?: string;
  type?: string;
  title?: string;
  config: Record<string, unknown>;
  disabled?: boolean;
  /** If/else only: the steps when its rules match, and when they do not. */
  yes?: WorkflowStep[];
  no?: WorkflowStep[];
};

export type Workflow = {
  id: string;
  name: string;
  description: string;
  status: string;
  trigger: Record<string, unknown>;
  actions: WorkflowStep[];
  requiresApproval: boolean;
  workspaceId: string | null;
  folderId: string | null;
  updatedAt?: string | null;
  problems: string[];
  liveVersion: number | null;
  draftChanged: boolean;
  runAs: { id: string; name: string } | null;
  ownerId: string | null;
  ownerName: string | null;
  failureStreak: number;
  pausedReason: string | null;
  messagesCustomers: boolean;
  modules: string[];
  /** Worth knowing before publishing, but not blocking it (AI steps without the AI key). */
  warnings?: string[];
};

export type RunStep = {
  index: number;
  path: string;
  label: string;
  id: string;
  action: string;
  title?: string;
  status: string;
  detail?: string;
  branch?: "yes" | "no";
  until?: string;
  finishedAt?: string;
  error?: { code: string; message: string };
  /** AI steps: the model calls, tokens and cost of this step. */
  ai?: { calls?: number; tokens?: number; costUsd?: string; failed?: number };
  /** "AI decides" steps and agents: each tool the model called, with its input and result. */
  log?: AiLogEntry[];
};

export type AiLogEntry = { tool: string; label: string; input: string; status: "done" | "would_do" | "read" | "refused" | "failed" | "needs_approval"; result: string; approvedBy?: string };

export type WorkflowRun = {
  id: string;
  workflowId: string;
  /** On the company-wide list, for people who approve runs but cannot read the workflows. */
  workflowName?: string | null;
  status: string;
  event: Record<string, unknown>;
  result: Record<string, unknown>;
  approvedBy: string | null;
  createdAt: string;
  completedAt: string | null;
  recordRef: Record<string, unknown> | null;
  steps: RunStep[];
  version: number | null;
  subject: string | null;
  link: string | null;
  actedAs: string | null;
  wakeAt: string | null;
  error: string | null;
};

export type WorkflowVersion = {
  version: number;
  trigger: Record<string, unknown>;
  actions: WorkflowStep[];
  requiresApproval: boolean;
  runAs: { id: string; name: string };
  publishedBy: { id: string; name: string };
  publishedAt: string;
  changeNote: string;
  live: boolean;
  steps: number;
};

export type WorkflowStats = { workflowId: string; runs: number; completed: number; failed: number; waiting: number; lastRunAt: string | null; lastError: string | null };
export type WorkflowNotice = { id: string; workflowId: string; workflowName: string; executionId: string | null; kind: "failed" | "paused" | "skipped" | "approval"; message: string; createdAt: string };
export type RecordOption = { id: string; label: string; detail: string };
export type TestResult = { status: "ok" | "would_fail" | "refused"; steps: RunStep[]; subject: string; actedAs?: string; problems: string[] };

/** The run variables AI steps set ({{ai.temperature}}), in the order the steps run. */
export function aiVariables(steps: WorkflowStep[]): { key: string; type: "text" | "number" | "choice"; labels: string[] }[] {
  const found = new Map<string, { key: string; type: "text" | "number" | "choice"; labels: string[] }>();
  for (const [, step] of walkSteps(steps)) {
    const c = step.config ?? {};
    if (step.action === "ai_classify") {
      const key = String(c.saveAs || "category");
      found.set(key, { key, type: "choice", labels: (Array.isArray(c.labels) ? c.labels : []).map(String).filter(Boolean) });
    } else if (step.action === "ai_extract") {
      for (const f of Array.isArray(c.fields) ? (c.fields as Record<string, unknown>[]) : []) {
        const key = String(f.key ?? "");
        if (key) found.set(key, { key, type: f.type === "number" ? "number" : "text", labels: [] });
      }
    } else if (step.action === "ai_draft") {
      const key = String(c.saveAs || "draft");
      found.set(key, { key, type: "text", labels: [] });
    }
  }
  return [...found.values()];
}

/** The catalog with the AI results as a record If/else and text fields can use ("AI result"). */
export function withAiVariables(catalog: AutomationCatalog | null | undefined, steps?: WorkflowStep[]): AutomationCatalog | null | undefined {
  const vars = steps ? aiVariables(steps) : [];
  if (!catalog || !vars.length) return catalog;
  return {
    ...catalog,
    records: { ...catalog.records, ai: "AI result" },
    fields: { ...catalog.fields, ai: vars.map((v) => ({ key: v.key, label: v.key.replaceAll("_", " "), type: v.type })) },
    choices: { ...catalog.choices, ...Object.fromEntries(vars.filter((v) => v.labels.length).map((v) => [`ai.${v.key}`, v.labels.map((label) => ({ value: label, label }))])) },
  };
}

export type StepPath = (number | "yes" | "no")[];
export const pathKey = (path: StepPath) => path.join(".");

/** The list a path's step sits in, and its index there. */
function locate(steps: WorkflowStep[], path: StepPath): [WorkflowStep[], number] | null {
  let list = steps;
  for (let i = 0; i < path.length - 1; i += 2) {
    const step = list[path[i] as number];
    const branch = path[i + 1] as "yes" | "no";
    if (!step) return null;
    list = step[branch] ?? [];
  }
  const index = path[path.length - 1] as number;
  return [list, index];
}

export function stepAt(steps: WorkflowStep[], path: StepPath): WorkflowStep | undefined {
  const found = locate(steps, path);
  return found ? found[0][found[1]] : undefined;
}

/** A copy of the tree with the list at `listPath` (a branch, or [] for the top) changed. */
export function editList(steps: WorkflowStep[], listPath: StepPath, change: (list: WorkflowStep[]) => WorkflowStep[]): WorkflowStep[] {
  if (!listPath.length) return change([...steps]);
  const [index, branch, ...rest] = listPath as [number, "yes" | "no", ...StepPath];
  return steps.map((step, i) => (i === index ? { ...step, [branch]: editList(step[branch] ?? [], rest, change) } : step));
}

export function updateStep(steps: WorkflowStep[], path: StepPath, patch: Partial<WorkflowStep>): WorkflowStep[] {
  const index = path[path.length - 1] as number;
  return editList(steps, path.slice(0, -1), (list) => list.map((step, i) => (i === index ? { ...step, ...patch } : step)));
}

export function removeStep(steps: WorkflowStep[], path: StepPath): WorkflowStep[] {
  const index = path[path.length - 1] as number;
  return editList(steps, path.slice(0, -1), (list) => list.filter((_, i) => i !== index));
}

export function insertStep(steps: WorkflowStep[], listPath: StepPath, at: number, step: WorkflowStep): WorkflowStep[] {
  return editList(steps, listPath, (list) => [...list.slice(0, at), step, ...list.slice(at)]);
}

export function moveStep(steps: WorkflowStep[], path: StepPath, by: -1 | 1): WorkflowStep[] {
  const index = path[path.length - 1] as number;
  return editList(steps, path.slice(0, -1), (list) => {
    const target = index + by;
    if (target < 0 || target >= list.length) return list;
    const next = [...list];
    [next[index], next[target]] = [next[target], next[index]];
    return next;
  });
}

/** Every step with its path, depth first. */
export function walkSteps(steps: WorkflowStep[], prefix: StepPath = []): [StepPath, WorkflowStep][] {
  return steps.flatMap((step, index) => {
    const path: StepPath = [...prefix, index];
    const inner = step.action === "condition" ? [...walkSteps(step.yes ?? [], [...path, "yes"]), ...walkSteps(step.no ?? [], [...path, "no"])] : [];
    return [[path, step] as [StepPath, WorkflowStep], ...inner];
  });
}

/** "Step 3", or "Step 3 › Yes › 1", as the API names steps. */
export function pathLabel(path: StepPath) {
  return path.map((part, i) => (i === 0 ? `Step ${Number(part) + 1}` : part === "yes" ? "Yes" : part === "no" ? "No" : String(Number(part) + 1))).join(" › ");
}

/** Steps from the API or a template, each with an id and lists for If/else branches. */
export function normalizeSteps(raw: unknown): WorkflowStep[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object").map((item, index) => {
    const action = String(item.action ?? item.type ?? "");
    const step: WorkflowStep = {
      ...(item as Partial<WorkflowStep>),
      id: String(item.id ?? `step-${index}-${Math.random().toString(36).slice(2, 8)}`),
      action: action === "request_approval" || action === "require_approval" ? "approval" : action,
      config: (item.config && typeof item.config === "object" ? item.config : {}) as Record<string, unknown>,
    };
    if (step.action === "condition") {
      step.yes = normalizeSteps(item.yes);
      step.no = normalizeSteps(item.no);
    }
    return step;
  });
}

/** Whether a workflow's steps can message customers. */
export function messagesCustomers(steps: WorkflowStep[], catalog?: AutomationCatalog | null) {
  const outbound = new Set((catalog?.actions ?? []).filter((item) => item.outbound).map((item) => item.type));
  if (!outbound.size) outbound.add("send_chat_message");
  return walkSteps(steps).some(([, step]) => !step.disabled && outbound.has(step.action));
}

export function when(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : formatDateTime(date, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}
