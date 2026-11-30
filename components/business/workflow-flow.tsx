"use client";

import * as React from "react";
import "@xyflow/react/dist/style.css";
import "./workflow-flow.css";
import { Background, BackgroundVariant, BaseEdge, EdgeLabelRenderer, Handle, MarkerType, MiniMap, Panel, Position, ReactFlow, ReactFlowProvider, getBezierPath, useReactFlow, type Edge, type EdgeProps, type Node, type NodeChange, type NodeProps } from "@xyflow/react";
import { AlertTriangle, ArrowLeft, ArrowRight, Check, Clock, LayoutGrid, Map as MapIcon, Maximize, MessageSquare, Minus, Pencil, Plus, Power, Sparkles, Trash2, X, Zap } from "lucide-react";
import { triggerWords } from "@/components/business/workflow-trigger-form";
import { STEP_ICONS, stepSummary, type CanvasProps } from "@/components/business/workflow-canvas";
import { pathKey, pathLabel, withAiVariables, type AutomationCatalog, type RunStep, type StepPath, type WorkflowStep } from "@/lib/api/automations-types";

/*
 * The workflow as a node editor, left to right: the trigger, then each step; an If/else splits into
 * a Yes lane above and a No lane below that join again before the next step. Positions are laid
 * out from the step tree (nothing is stored), and glide to their new place when the tree changes.
 */

const W = 240;
const H = 100;
const H_RESULT = 136;
const GAP = 68;
const VGAP = 44;
const ADD = 30;
const JOIN = 12;
const GLIDE_MS = 170;
const READABLE = 0.9;

type Tone = "condition" | "pause" | "ai" | "plain";
type ResultTone = "ok" | "fail" | "wait" | "skipped";
type StepData = { key: string; label: string; title: string; summary: string; action: string; tone: Tone; ai: boolean; disabled: boolean; condition: boolean; issue: string | null; noAiKey: boolean; selected: boolean; first: boolean; last: boolean; result: { tone: ResultTone; text: string } | null };
type TriggerData = { text: string; selected: boolean; result: { tone: ResultTone; text: string } | null };
type AddData = { list: string; at: number; label: string; first?: boolean };
const FIRST_W = 168;
type StepNode = Node<StepData, "step">;
type TriggerNode = Node<TriggerData, "trigger">;
type AddNode = Node<AddData, "add">;
type JoinNode = Node<Record<string, never>, "join">;
type FlowNode = StepNode | TriggerNode | AddNode | JoinNode;
type EdgeData = { insert?: { list: string; at: number; label: string }; branch?: "yes" | "no"; join?: boolean };
type FlowEdge = Edge<EdgeData, "flow">;

/** What the nodes and edges call; kept in a ref so the graph never re-renders for new callbacks. */
type Actions = { select: (key: string, focus?: boolean) => void; add: (list: string, at: number) => void; move: (key: string, by: -1 | 1) => void; remove: (key: string) => void; toggle: (key: string) => void };
const ActionsContext = React.createContext<Actions | null>(null);
const useActions = () => React.useContext(ActionsContext)!;

const parseKey = (key: string): StepPath => (key === "" ? [] : key.split(".").map((part) => (part === "yes" || part === "no" ? part : Number(part))));
const BAD = new Set(["would_fail", "failed", "refused"]);
const WAITING = new Set(["would_wait", "waiting", "pending_approval"]);
const PASSED = new Set(["skipped", "cancelled", "rejected", "retried"]);

function resultOf(result: RunStep | undefined): { tone: ResultTone; text: string } {
  if (!result) return { tone: "skipped", text: "Not reached" };
  if (BAD.has(result.status)) return { tone: "fail", text: result.error?.message ?? "Would fail" };
  if (WAITING.has(result.status)) return { tone: "wait", text: result.detail ?? "Waits here" };
  if (PASSED.has(result.status)) return { tone: "skipped", text: result.error?.message ?? result.detail ?? result.status.replaceAll("_", " ") };
  return { tone: "ok", text: result.detail ?? "Done" };
}

/** The label the API puts at the start of a problem about one step, as on the list view. */
function issueFor(problems: string[], path: StepPath) {
  const label = pathLabel(path);
  const issue = problems.find((text) => text.startsWith(label) && /^(:| (?!›))/.test(text.slice(label.length)));
  return issue ? issue.slice(label.length).replace(/^:\s*/, "") : null;
}

type Size = { width: number; above: number; below: number };

function measure(list: WorkflowStep[], h: number): Size {
  let width = 0, above = h / 2, below = h / 2;
  for (const step of list) {
    if (step.action !== "condition") { width += W + GAP; continue; }
    const yes = measure(step.yes ?? [], h), no = measure(step.no ?? [], h);
    above = Math.max(above, yes.above + yes.below + VGAP / 2);
    below = Math.max(below, no.above + no.below + VGAP / 2);
    width += W + GAP + Math.max(yes.width, no.width) + GAP + JOIN + GAP;
  }
  return { width: width + ADD, above, below };
}

type Built = { nodes: FlowNode[]; edges: FlowEdge[]; centers: Map<string, { x: number; y: number }> };
type BuildInput = { trigger: Record<string, unknown>; steps: WorkflowStep[]; catalog?: AutomationCatalog | null; selected: string; results?: Map<string, RunStep>; problems: string[] };

/** Lays the step tree out left to right. Deterministic: the same steps always land in the same place. */
function build({ trigger, steps, catalog, selected, results, problems }: BuildInput): Built {
  const h = results ? H_RESULT : H;
  const nodes: FlowNode[] = [];
  const edges: FlowEdge[] = [];
  const centers = new Map<string, { x: number; y: number }>();
  const edge = (source: string, target: string, data: EdgeData, sourceHandle?: string) => edges.push({ id: `${source}${sourceHandle ? `:${sourceHandle}` : ""}->${target}`, source, target, sourceHandle, type: "flow", data, markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 } });
  nodes.push({ id: "trigger", type: "trigger", position: { x: 0, y: -h / 2 }, width: W, height: h, data: { text: triggerWords(trigger, catalog), selected: selected === "trigger", result: results ? { tone: "ok", text: "Started the run" } : null } });
  centers.set("trigger", { x: W / 2, y: 0 });

  const place = (list: WorkflowStep[], listPath: StepPath, x0: number, cy: number, incoming: { id: string; handle?: string; branch?: "yes" | "no" }, joinTo: string | null, owner: string) => {
    let x = x0;
    let from = incoming;
    const listKey = pathKey(listPath);
    list.forEach((step, index) => {
      const path: StepPath = [...listPath, index];
      const key = pathKey(path);
      const spec = catalog?.actions.find((item) => item.type === step.action);
      const condition = step.action === "condition";
      const label = pathLabel(path);
      edge(from.id, step.id, { insert: { list: listKey, at: index, label: `Add a step before ${label}` }, branch: from.branch }, from.handle);
      nodes.push({ id: step.id, type: "step", position: { x, y: cy - h / 2 }, width: W, height: h, data: {
        key, label, title: step.title || spec?.label || step.action.replaceAll("_", " "), summary: stepSummary(step, catalog), action: step.action,
        tone: condition ? "condition" : step.action === "wait" || step.action === "approval" ? "pause" : spec?.ai ? "ai" : "plain",
        ai: Boolean(spec?.ai), disabled: Boolean(step.disabled), condition, issue: issueFor(problems, path), noAiKey: Boolean(spec?.ai && catalog?.aiKey === false && !step.disabled),
        selected: selected === key, first: index === 0, last: index === list.length - 1, result: results ? resultOf(results.get(key)) : null,
      } });
      centers.set(key, { x: x + W / 2, y: cy });
      if (!condition) { x += W + GAP; from = { id: step.id }; return; }
      const yes = measure(step.yes ?? [], h), no = measure(step.no ?? [], h);
      const lanes = Math.max(yes.width, no.width);
      const join = `join:${step.id}`;
      place(step.yes ?? [], [...path, "yes"], x + W + GAP, cy - yes.below - VGAP / 2, { id: step.id, handle: "yes", branch: "yes" }, join, step.id);
      place(step.no ?? [], [...path, "no"], x + W + GAP, cy + no.above + VGAP / 2, { id: step.id, handle: "no", branch: "no" }, join, step.id);
      const joinX = x + W + GAP + lanes + GAP;
      nodes.push({ id: join, type: "join", position: { x: joinX, y: cy - JOIN / 2 }, width: JOIN, height: JOIN, data: {} });
      x = joinX + JOIN + GAP;
      from = { id: join };
    });
    const branch = listPath[listPath.length - 1];
    const addId = `add:${owner}${typeof branch === "string" ? `:${branch}` : ""}`;
    const addLabel = typeof branch === "string" ? `Add a step to the ${branch === "yes" ? "Yes" : "No"} branch of ${pathLabel(listPath.slice(0, -1))}` : "Add a step at the end";
    // An empty workflow says what to do next instead of showing a bare "+".
    const first = !listPath.length && !list.length;
    nodes.push({ id: addId, type: "add", position: { x, y: cy - ADD / 2 }, width: first ? FIRST_W : ADD, height: ADD, data: { list: listKey, at: list.length, label: first ? "Add the first step" : addLabel, first } });
    edge(from.id, addId, { branch: from.branch }, from.handle);
    if (joinTo) edge(addId, joinTo, { join: true });
  };
  place(steps, [], W + GAP, 0, { id: "trigger" }, null, "root");
  return { nodes, edges, centers };
}

/** Keeps each node object while nothing about it changed, so React Flow only redraws what did. */
function useStable<T extends { id: string }>(items: T[], same: (a: T, b: T) => boolean): T[] {
  // The last result, kept the way React suggests for "information from previous renders".
  const [kept, setKept] = React.useState<{ items: T[]; out: T[] }>({ items: [], out: [] });
  if (kept.items === items) return kept.out;
  const before = new Map(kept.out.map((item) => [item.id, item]));
  const out = items.map((item) => { const old = before.get(item.id); return old && same(old, item) ? old : item; });
  setKept({ items, out });
  return out;
}

const shallow = (a: object | undefined, b: object | undefined) => {
  if (a === b) return true;
  if (!a || !b) return false;
  const ka = Object.keys(a), kb = Object.keys(b);
  return ka.length === kb.length && ka.every((key) => {
    const va = (a as Record<string, unknown>)[key], vb = (b as Record<string, unknown>)[key];
    return va === vb || (typeof va === "object" && typeof vb === "object" && JSON.stringify(va) === JSON.stringify(vb));
  });
};
const sameNode = (a: FlowNode, b: FlowNode) => a.type === b.type && a.position.x === b.position.x && a.position.y === b.position.y && a.height === b.height && shallow(a.data, b.data);
const sameEdge = (a: FlowEdge, b: FlowEdge) => a.source === b.source && a.target === b.target && a.sourceHandle === b.sourceHandle && shallow(a.data, b.data);

/** Moves nodes from where they were to their new place over a few frames instead of jumping. */
function useGlide(target: FlowNode[]): FlowNode[] {
  const [shown, setShown] = React.useState(target);
  const shownRef = React.useRef(target);
  // A layout effect, so the first frame is drawn from the old places before the browser paints.
  React.useLayoutEffect(() => {
    const before = new Map(shownRef.current.map((node) => [node.id, node.position]));
    const moving = target.filter((node) => { const was = before.get(node.id); return was && (was.x !== node.position.x || was.y !== node.position.y); });
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!moving.length || reduce) { shownRef.current = target; setShown(target); return; }
    let frame = 0;
    const start = performance.now();
    const step = (now: number) => {
      const t = Math.min(1, (now - start) / GLIDE_MS);
      const ease = 1 - (1 - t) ** 3;
      const next = t >= 1 ? target : target.map((node) => {
        const was = before.get(node.id);
        if (!was || (was.x === node.position.x && was.y === node.position.y)) return node;
        return { ...node, position: { x: was.x + (node.position.x - was.x) * ease, y: was.y + (node.position.y - was.y) * ease } };
      });
      shownRef.current = next;
      setShown(next);
      if (t < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target]);
  return shown;
}

const RESULT_STYLE: Record<ResultTone, { icon: React.ComponentType<{ className?: string }>; box: string; word: string }> = {
  ok: { icon: Check, box: "bg-success text-white", word: "Worked" },
  fail: { icon: X, box: "bg-danger text-white", word: "Failed" },
  wait: { icon: Clock, box: "bg-warning text-white", word: "Waits" },
  skipped: { icon: Minus, box: "bg-surface-3 text-muted-foreground", word: "Skipped" },
};

function ResultBadge({ result }: { result: { tone: ResultTone; text: string } }) {
  const style = RESULT_STYLE[result.tone];
  const Icon = style.icon;
  return <span className={`absolute -right-2.5 -top-2.5 z-10 flex size-5 items-center justify-center ${style.box}`} title={style.word}><Icon className="size-3" aria-hidden /></span>;
}

function ResultLine({ result }: { result: { tone: ResultTone; text: string } }) {
  return <span className={`mt-auto line-clamp-2 border-t border-border pt-1.5 text-[11px] leading-4 ${result.tone === "fail" ? "text-danger" : result.tone === "ok" ? "text-success" : result.tone === "wait" ? "text-warning" : "text-muted-foreground"}`}>{result.text}</span>;
}

const handleStyle = { width: 6, height: 6, minWidth: 0, minHeight: 0, borderRadius: 0, border: 0, background: "var(--border-strong)" } as const;
const hidden = { ...handleStyle, opacity: 0 } as const;

const TriggerNodeView = React.memo(function TriggerNodeView({ data, height }: NodeProps<TriggerNode>) {
  const actions = useActions();
  const words = `Trigger: ${data.text}`;
  return <div style={{ width: W, height }} className="relative">
    {data.result && <ResultBadge result={data.result} />}
    <button type="button" data-flow-key="trigger" aria-label={words} aria-pressed={data.selected} onClick={() => actions.select("trigger")} onDoubleClick={() => actions.select("trigger", true)}
      className={`flex size-full flex-col border border-l-4 bg-surface p-2.5 text-left outline-none transition-[border-color,box-shadow] focus-visible:ring-2 focus-visible:ring-accent ${data.selected ? "border-accent border-l-accent ring-1 ring-accent" : "border-border border-l-accent hover:border-accent-border hover:border-l-accent"}`}>
      <span className="flex items-center gap-2">
        <span className="flex size-7 shrink-0 items-center justify-center bg-accent text-accent-foreground"><Zap className="size-4" aria-hidden /></span>
        <span className="text-[11px] font-semibold uppercase tracking-wide text-accent">Trigger · starts when</span>
      </span>
      <span className="mt-1.5 line-clamp-2 text-sm font-medium leading-5">{data.text}</span>
      {data.result && <ResultLine result={data.result} />}
    </button>
    <Handle type="source" position={Position.Right} isConnectable={false} style={handleStyle} />
  </div>;
});

const TONES: Record<Tone, string> = { condition: "bg-info-muted text-info", pause: "bg-warning-muted text-warning", ai: "bg-accent-muted text-accent", plain: "bg-surface-3 text-foreground" };

const StepNodeView = React.memo(function StepNodeView({ data, height }: NodeProps<StepNode>) {
  const actions = useActions();
  const Icon = STEP_ICONS[data.action] ?? MessageSquare;
  const chip = data.issue ? "Needs setup" : data.noAiKey ? "No AI key" : data.disabled ? "Off" : null;
  const words = `${data.label}: ${data.title}. ${data.summary}${data.disabled ? ". Switched off" : ""}${data.issue ? `. Needs setup: ${data.issue}` : ""}${data.result ? `. ${RESULT_STYLE[data.result.tone].word}: ${data.result.text}` : ""}`;
  const tool = "flex size-7 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:pointer-events-none disabled:opacity-35";
  return <div style={{ width: W, height }} className="group/node relative">
    <Handle type="target" position={Position.Left} isConnectable={false} style={hidden} />
    <div className="absolute -top-9 left-0 z-20 hidden pb-1.5 group-hover/node:block group-focus-within/node:block">
      <div className="flex border border-border bg-surface shadow-sm" role="toolbar" aria-label={`${data.label} actions`}>
        <button type="button" className={tool} aria-label={`Edit ${data.label}`} title="Edit" onClick={() => actions.select(data.key, true)}><Pencil className="size-3.5" /></button>
        <button type="button" className={tool} aria-label={`Move ${data.label} earlier`} title="Move earlier" disabled={data.first} onClick={() => actions.move(data.key, -1)}><ArrowLeft className="size-3.5" /></button>
        <button type="button" className={tool} aria-label={`Move ${data.label} later`} title="Move later" disabled={data.last} onClick={() => actions.move(data.key, 1)}><ArrowRight className="size-3.5" /></button>
        <button type="button" className={`${tool} ${data.disabled ? "text-warning" : ""}`} aria-label={data.disabled ? `Switch ${data.label} back on` : `Switch ${data.label} off`} title={data.disabled ? "Switch on" : "Switch off"} onClick={() => actions.toggle(data.key)}><Power className="size-3.5" /></button>
        <button type="button" className={`${tool} hover:text-danger`} aria-label={`Delete ${data.label}`} title="Delete" onClick={() => actions.remove(data.key)}><Trash2 className="size-3.5" /></button>
      </div>
    </div>
    {data.result && <ResultBadge result={data.result} />}
    <button type="button" data-flow-key={data.key} aria-label={words} aria-pressed={data.selected} onClick={() => actions.select(data.key)} onDoubleClick={() => actions.select(data.key, true)}
      className={`flex size-full flex-col border bg-surface p-2.5 text-left outline-none transition-[border-color,box-shadow,opacity] focus-visible:ring-2 focus-visible:ring-accent ${data.selected ? "border-accent ring-1 ring-accent" : data.issue ? "border-warning/70 hover:border-warning" : "border-border hover:border-accent-border"} ${data.disabled || data.result?.tone === "skipped" ? "opacity-60" : ""}`}>
      <span className="flex items-center gap-2">
        <span className={`relative flex size-7 shrink-0 items-center justify-center ${TONES[data.tone]}`}><Icon className="size-4" aria-hidden />{data.ai && data.action !== "ai_classify" && <Sparkles className="absolute -right-1 -top-1 size-3 text-accent" aria-hidden />}</span>
        <span className="min-w-0 flex-1 truncate text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{data.label}{data.ai ? " · AI" : ""}</span>
        {chip && <span className={`flex shrink-0 items-center gap-1 border px-1 text-[10px] font-medium leading-4 ${chip === "Off" ? "border-border text-muted-foreground" : "border-warning/50 bg-warning-muted text-warning"}`} title={data.issue ?? undefined}>{chip !== "Off" && <AlertTriangle className="size-2.5" aria-hidden />}{chip}</span>}
      </span>
      <span className="mt-1.5 truncate text-sm font-medium leading-5">{data.title}</span>
      <span className={`${data.result ? "line-clamp-1" : "line-clamp-2"} text-xs leading-4 text-muted-foreground`}>{data.summary}</span>
      {data.result && <ResultLine result={data.result} />}
    </button>
    {data.condition ? <>
      <Handle id="yes" type="source" position={Position.Right} isConnectable={false} style={{ ...handleStyle, top: "30%", background: "var(--success)" }} />
      <Handle id="no" type="source" position={Position.Right} isConnectable={false} style={{ ...handleStyle, top: "70%" }} />
    </> : <Handle type="source" position={Position.Right} isConnectable={false} style={handleStyle} />}
  </div>;
});

const AddNodeView = React.memo(function AddNodeView({ data }: NodeProps<AddNode>) {
  const actions = useActions();
  return <div style={{ width: data.first ? FIRST_W : ADD, height: ADD }}>
    <Handle type="target" position={Position.Left} isConnectable={false} style={hidden} />
    <button type="button" aria-label={data.label} title={data.label} onClick={() => actions.add(data.list, data.at)} className="flex size-full items-center justify-center border border-dashed border-border-strong bg-surface text-muted-foreground outline-none transition-colors hover:border-accent hover:bg-accent-muted hover:text-accent focus-visible:ring-2 focus-visible:ring-accent"><Plus className="size-4" />{data.first && <span className="ml-1.5 text-xs font-medium">Add the first step</span>}</button>
    <Handle type="source" position={Position.Right} isConnectable={false} style={hidden} />
  </div>;
});

const JoinNodeView = React.memo(function JoinNodeView() {
  return <div style={{ width: JOIN, height: JOIN }} className="border border-border-strong bg-surface-3" aria-hidden>
    <Handle type="target" position={Position.Left} isConnectable={false} style={hidden} />
    <Handle type="source" position={Position.Right} isConnectable={false} style={hidden} />
  </div>;
});

const FlowEdgeView = React.memo(function FlowEdgeView({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data }: EdgeProps<FlowEdge>) {
  const actions = useActions();
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, curvature: 0.35 });
  const branch = data?.branch;
  const insert = data?.insert;
  // On a Yes/No edge the label sits mid-way and the "+" just before the step it would precede.
  const plus = branch ? { x: targetX - 18, y: targetY } : { x: labelX, y: labelY };
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} style={{ stroke: branch === "yes" ? "var(--success)" : "var(--border-strong)", strokeWidth: 1.5, strokeDasharray: data?.join ? "4 4" : undefined }} />
    <EdgeLabelRenderer>
      {branch && <div className="nodrag nopan pointer-events-none absolute border bg-surface px-1 text-[10px] font-semibold uppercase leading-4 tracking-wide" style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`, color: branch === "yes" ? "var(--success)" : "var(--muted-foreground)", borderColor: branch === "yes" ? "var(--success)" : "var(--border-strong)" }}>{branch === "yes" ? "Yes" : "No"}</div>}
      {insert && <button type="button" aria-label={insert.label} title={insert.label} onClick={() => actions.add(insert.list, insert.at)} className="nodrag nopan absolute flex size-5 items-center justify-center border border-border-strong bg-surface text-muted-foreground opacity-70 outline-none transition hover:scale-110 hover:border-accent hover:text-accent hover:opacity-100 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-accent" style={{ transform: `translate(-50%, -50%) translate(${plus.x}px, ${plus.y}px)`, pointerEvents: "all" }}><Plus className="size-3" /></button>}
    </EdgeLabelRenderer>
  </>;
});

function ViewButton({ label, pressed, onClick, children }: { label: string; pressed?: boolean; onClick: () => void; children: React.ReactNode }) {
  return <button type="button" aria-label={label} title={label} aria-pressed={pressed} onClick={onClick} className={`flex size-8 items-center justify-center border-r border-border last:border-r-0 hover:bg-surface-2 hover:text-foreground ${pressed ? "text-accent" : "text-muted-foreground"}`}>{children}</button>;
}

function readMoved(key?: string): Record<string, { x: number; y: number }> {
  if (!key) return {};
  try { return JSON.parse(window.localStorage.getItem(key) ?? "{}") ?? {}; } catch { return {}; }
}
function writeMoved(key: string | undefined, value: Record<string, { x: number; y: number }>) {
  if (!key) return;
  try { if (Object.keys(value).length) window.localStorage.setItem(key, JSON.stringify(value)); else window.localStorage.removeItem(key); } catch { /* storage off: positions last this visit */ }
}

const nodeTypes = { step: StepNodeView, trigger: TriggerNodeView, add: AddNodeView, join: JoinNodeView };
const edgeTypes = { flow: FlowEdgeView };

const isTyping = (target: EventTarget | null) => target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));

export type FlowCanvasProps = CanvasProps & { layoutKey?: string; tall?: boolean; onToggle: (path: StepPath) => void; onDeselect: () => void; onUndo?: () => void; onRedo?: () => void; overlay?: { title: string; note?: string; onClear: () => void } | null };

function Flow(props: FlowCanvasProps) {
  const { trigger, steps, selected, results, problems, overlay } = props;
  const catalog = React.useMemo(() => withAiVariables(props.catalog, steps), [props.catalog, steps]);
  const problemKey = problems.join("\n");
  const built = React.useMemo(() => build({ trigger, steps, catalog, selected, results, problems: problemKey ? problemKey.split("\n") : [] }), [trigger, steps, catalog, selected, results, problemKey]);
  // Cards people dragged keep their place (per workflow, in this browser); "Tidy up" clears it.
  const [moved, setMoved] = React.useState<Record<string, { x: number; y: number }>>(() => readMoved(props.layoutKey));
  const placed = React.useMemo(() => {
    if (!Object.keys(moved).length) return built.nodes;
    const auto = new Map(built.nodes.map((node) => [node.id, node]));
    // A "+" or a join point that was not dragged itself keeps its place beside the card before it.
    const follows = new Map<string, string>();
    for (const edge of built.edges) {
      const target = auto.get(edge.target);
      if (target && (target.type === "add" || target.type === "join") && !moved[edge.target] && moved[edge.source]) follows.set(edge.target, edge.source);
    }
    return built.nodes.map((node) => {
      if (moved[node.id]) return { ...node, position: moved[node.id] };
      const lead = follows.get(node.id);
      const from = lead ? auto.get(lead) : undefined;
      if (!lead || !from) return node;
      const to = moved[lead];
      return { ...node, position: { x: to.x + node.position.x - from.position.x, y: to.y + node.position.y - from.position.y } };
    });
  }, [built.nodes, built.edges, moved]);
  const stableNodes = useStable(placed, sameNode);
  const edges = useStable(built.edges, sameEdge);
  const glided = useGlide(stableNodes);
  const [dragging, setDragging] = React.useState<Record<string, { x: number; y: number }>>({});
  const nodes = React.useMemo(() => Object.keys(dragging).length ? glided.map((node) => dragging[node.id] ? { ...node, position: dragging[node.id] } : node) : glided, [glided, dragging]);
  const onNodesChange = React.useCallback((changes: NodeChange<FlowNode>[]) => {
    for (const change of changes) {
      if (change.type !== "position" || !change.position) continue;
      const { id, position } = change;
      if (change.dragging) setDragging((now) => ({ ...now, [id]: position }));
      else {
        setDragging((now) => { const rest = { ...now }; delete rest[id]; return rest; });
        setMoved((now) => { const next = { ...now, [id]: position }; writeMoved(props.layoutKey, next); return next; });
      }
    }
  }, [props.layoutKey]);
  const tidy = React.useCallback(() => { setMoved({}); writeMoved(props.layoutKey, {}); }, [props.layoutKey]);
  const flow = useReactFlow();
  const wrapper = React.useRef<HTMLDivElement>(null);
  // The map earns its space only on long workflows; it can be shown any time.
  const [minimap, setMinimap] = React.useState(() => stableNodes.length > 10);
  const [ready, setReady] = React.useState(false);

  /** Fits the whole workflow on screen. On first open a long workflow is not shrunk past reading
   * size: it starts at the trigger, readable, and the rest is a pan away. */
  const fitScreen = React.useCallback((readable: boolean, duration = 200) => {
    const box = wrapper.current?.getBoundingClientRect();
    if (!box) return;
    const bounds = flow.getNodesBounds(flow.getNodes());
    const pad = 40;
    const zoom = Math.min((box.width - pad * 2) / bounds.width, (box.height - pad * 2) / bounds.height, 1);
    if (!readable || zoom >= READABLE) { void flow.fitView({ padding: 0.12, maxZoom: 1, duration }); return; }
    void flow.setViewport({ x: pad - bounds.x * READABLE, y: box.height / 2 - (bounds.y + bounds.height / 2) * READABLE, zoom: READABLE }, { duration });
  }, [flow]);

  const latest = React.useRef(props);
  React.useEffect(() => { latest.current = props; });
  const actions = React.useMemo<Actions>(() => ({
    select: (key, focus) => latest.current.onSelect(key, focus),
    add: (list, at) => latest.current.onAdd(parseKey(list), at),
    move: (key, by) => latest.current.onMove(parseKey(key), by),
    remove: (key) => latest.current.onRemove(parseKey(key)),
    toggle: (key) => latest.current.onToggle(parseKey(key)),
  }), []);

  const centers = built.centers;
  // How many steps worked, failed, wait or were passed over, for the overlay's summary line.
  const tally = React.useMemo(() => {
    const out: Record<ResultTone, number> = { ok: 0, fail: 0, wait: 0, skipped: 0 };
    for (const node of built.nodes) if (node.type === "step" && node.data.result) out[node.data.result.tone] += 1;
    return out;
  }, [built.nodes]);
  const reveal = React.useCallback((key: string) => {
    const point = centers.get(key);
    const box = wrapper.current?.getBoundingClientRect();
    if (!point || !box) return;
    const { x, y, zoom } = flow.getViewport();
    const sx = point.x * zoom + x, sy = point.y * zoom + y;
    const margin = (W / 2) * zoom + 24;
    if (sx < margin || sx > box.width - margin || sy < 60 || sy > box.height - 60) void flow.setCenter(point.x, point.y, { zoom, duration: 200 });
  }, [centers, flow]);

  const focusKey = React.useCallback((key: string) => {
    requestAnimationFrame(() => wrapper.current?.querySelector<HTMLElement>(`[data-flow-key="${key}"]`)?.focus({ preventScroll: true }));
  }, []);

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (isTyping(event.target)) return;
    const mod = event.metaKey || event.ctrlKey;
    if (mod && event.key.toLowerCase() === "z") { event.preventDefault(); (event.shiftKey ? props.onRedo : props.onUndo)?.(); return; }
    if (mod && event.key.toLowerCase() === "y") { event.preventDefault(); props.onRedo?.(); return; }
    if (mod || event.altKey) return;
    if (event.key === "Escape") { if (selected) { event.preventDefault(); props.onDeselect(); } return; }
    if ((event.key === "Delete" || event.key === "Backspace") && selected && selected !== "trigger") { event.preventDefault(); props.onRemove(parseKey(selected)); return; }
    if ((event.key === "Tab" && !event.shiftKey) || event.key === "/") {
      if (!selected) return;
      event.preventDefault();
      if (selected === "trigger") props.onAdd([], 0);
      else { const path = parseKey(selected); props.onAdd(path.slice(0, -1), Number(path[path.length - 1]) + 1); }
      return;
    }
    const dir = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (!dir) return;
    event.preventDefault();
    const here = centers.get(selected);
    let next = selected || "trigger";
    if (here) {
      let best = Infinity;
      for (const [key, point] of centers) {
        const dx = point.x - here.x, dy = point.y - here.y;
        const along = dir[0] ? dx * dir[0] : dy * dir[1];
        if (along <= 1) continue;
        const score = dir[0] ? along + 3 * Math.abs(dy) : along + 0.5 * Math.abs(dx);
        if (score < best) { best = score; next = key; }
      }
    }
    if (next !== selected) props.onSelect(next);
    reveal(next);
    focusKey(next);
  };

  return <ActionsContext.Provider value={actions}>
    <div ref={wrapper} className={`janus-flow relative size-full transition-opacity duration-150 ${ready ? "opacity-100" : "opacity-0"}`} onKeyDown={onKeyDown}>
      <ReactFlow<FlowNode, FlowEdge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
        onInit={() => { fitScreen(true, 0); setReady(true); }} minZoom={0.1} maxZoom={1.75}
        nodesDraggable onNodesChange={onNodesChange} nodeDragThreshold={4} nodesConnectable={false} elementsSelectable={false} nodesFocusable={false} edgesFocusable={false} disableKeyboardA11y
        panOnDrag panOnScroll zoomOnScroll={false} zoomOnPinch zoomOnDoubleClick={false} deleteKeyCode={null} selectionKeyCode={null} multiSelectionKeyCode={null}
        onPaneClick={() => { if (latest.current.selected) latest.current.onDeselect(); }}
        attributionPosition="top-right" aria-label="Workflow canvas">
        <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--border-strong)" />
        {overlay && <Panel position="top-center" className="!m-2">
          <div role="status" className="flex max-w-[90vw] items-center gap-2 border border-border bg-surface px-3 py-1.5 text-xs shadow-sm">
            <span className="flex gap-2">{(["ok", "fail", "wait", "skipped"] as const).filter((tone) => tally[tone]).map((tone) => { const S = RESULT_STYLE[tone]; return <span key={tone} className="flex items-center gap-1" title={S.word}><span className={`flex size-4 items-center justify-center ${S.box}`}><S.icon className="size-2.5" aria-hidden /></span><span className="tabular-nums">{tally[tone]}<span className="sr-only"> {S.word.toLowerCase()}</span></span></span>; })}</span>
            <span className="min-w-0 truncate"><span className="font-medium">{overlay.title}</span>{overlay.note ? <span className="text-muted-foreground"> · {overlay.note}</span> : null}</span>
            <button type="button" onClick={overlay.onClear} className="ml-1 inline-flex items-center gap-1 border border-border px-1.5 py-0.5 hover:bg-surface-2"><X className="size-3" aria-hidden />Clear</button>
          </div>
        </Panel>}
        <Panel position="bottom-left" className="!m-3">
          <div className="flex border border-border bg-surface shadow-sm" role="group" aria-label="Canvas view">
            <ViewButton label="Zoom in" onClick={() => void flow.zoomIn({ duration: 160 })}><Plus className="size-4" /></ViewButton>
            <ViewButton label="Zoom out" onClick={() => void flow.zoomOut({ duration: 160 })}><Minus className="size-4" /></ViewButton>
            <ViewButton label="Fit to screen" onClick={() => fitScreen(false)}><Maximize className="size-4" /></ViewButton>
            {Object.keys(moved).length > 0 && <ViewButton label="Tidy up: put every card back in its place" onClick={tidy}><LayoutGrid className="size-4" /></ViewButton>}
            <ViewButton label={minimap ? "Hide the map" : "Show the map"} pressed={minimap} onClick={() => setMinimap((on) => !on)}><MapIcon className="size-4" /></ViewButton>
          </div>
        </Panel>
        {minimap && <MiniMap pannable zoomable position="bottom-right" style={{ width: 168, height: 104 }} ariaLabel="Map of the workflow" nodeBorderRadius={0} nodeStrokeWidth={0}
          nodeColor={(node) => node.type === "trigger" ? "var(--accent)" : node.type === "step" ? ((node.data as StepData).issue ? "var(--warning)" : "var(--border-strong)") : "transparent"} />}
      </ReactFlow>
    </div>
  </ActionsContext.Provider>;
}

/** The node editor. A client component: React Flow measures and draws in the browser. */
export default function WorkflowFlow(props: FlowCanvasProps) {
  return <ReactFlowProvider><Flow {...props} /></ReactFlowProvider>;
}
