"use client";

import * as React from "react";
import { use } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, ArrowLeft, Copy, Download, FlaskConical, Loader2, Maximize2, Minimize2, MoreHorizontal, PanelRightClose, PanelRightOpen, Play, Redo2, Rocket, Trash2, Undo2, X } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useSession } from "@/components/auth/session-provider";
import { StepConfigForm } from "@/components/business/step-config-form";
import { TriggerForm } from "@/components/business/workflow-trigger-form";
import { StepPicker, WorkflowCanvas } from "@/components/business/workflow-canvas";
import { WorkflowRuns, runStatus } from "@/components/business/workflow-runs";
import { WorkflowVersions } from "@/components/business/workflow-versions";
import { WorkflowTest } from "@/components/business/workflow-test";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { newId } from "@/lib/stores/new-id";
import { workflowModule } from "@/components/automations/automation-meta";
import { insertStep, messagesCustomers, moveStep, normalizeSteps, pathKey, pathLabel, removeStep, stepAt, updateStep, walkSteps, type AutomationCatalog, type CatalogStep, type RunStep, type StepPath, type TestResult, type Workflow, type WorkflowNotice, type WorkflowRun, type WorkflowStep } from "@/lib/api/automations-types";

type Tab = "editor" | "runs" | "versions" | "settings";
const TABS: [Tab, string][] = [["editor", "Editor"], ["runs", "Runs"], ["versions", "Versions"], ["settings", "Settings"]];
type Draft = { name: string; description: string; trigger: Record<string, unknown>; actions: WorkflowStep[]; requiresApproval: boolean; ownerId: string | null };
type Folder = { id: string; name: string };
type Member = { user_id: string; name: string };

const draftOf = (item: Workflow): Draft => ({ name: item.name, description: item.description, trigger: item.trigger ?? { type: "manual" }, actions: normalizeSteps(item.actions), requiresApproval: item.requiresApproval, ownerId: item.ownerId });
const parsePath = (key: string): StepPath => key.split(".").map((part) => (part === "yes" || part === "no" ? part : Number(part)));

export default function WorkflowEditorPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const search = useSearchParams();
  const { workspaceId } = useWorkspace();
  const session = useSession();
  const tab: Tab = TABS.some(([key]) => key === search.get("tab")) ? (search.get("tab") as Tab) : "editor";
  const workflowApi = useApi<Workflow>(`/business/automations/${id}`);
  // Only this workspace's triggers (and starting by hand); Business offers them all.
  const triggerModule = workflowModule(workspaceId);
  const catalogApi = useApi<AutomationCatalog>(`/business/automation-catalog${triggerModule ? `?module=${triggerModule}` : ""}`);
  const foldersApi = useApi<Folder[]>("/business/automation-folders");
  const noticesApi = useApi<WorkflowNotice[]>("/business/automation-notices");
  const catalog = catalogApi.data;
  const [workflow, setWorkflow] = React.useState<Workflow | null>(null);
  const [draft, setDraft] = React.useState<Draft | null>(null);
  const [past, setPast] = React.useState<Draft[]>([]);
  const [future, setFuture] = React.useState<Draft[]>([]);
  const [saveState, setSaveState] = React.useState<"saved" | "unsaved" | "saving" | "error">("saved");
  const [saveError, setSaveError] = React.useState<string | null>(null);
  const [selected, setSelected] = React.useState("trigger");
  const [panelTab, setPanelTab] = React.useState<"setup" | "test">("setup");
  const [sheetOpen, setSheetOpen] = React.useState(false);
  const [picker, setPicker] = React.useState<{ listPath: StepPath; at: number } | null>(null);
  const [publishOpen, setPublishOpen] = React.useState(false);
  const [changeNote, setChangeNote] = React.useState("");
  const [busy, setBusy] = React.useState<string | null>(null);
  const [confirm, setConfirm] = React.useState<{ title: string; text: string; action: string; run: () => void } | null>(null);
  const [testResult, setTestResult] = React.useState<TestResult | null>(null);
  // What the canvas shows on each step: the last test, or a past run opened from Runs.
  const [shownRun, setShownRun] = React.useState<WorkflowRun | null>(null);
  const [focusPanel, setFocusPanel] = React.useState(0);
  const panelRef = React.useRef<HTMLElement>(null);
  const sheetRef = React.useRef<HTMLDivElement>(null);
  const [moreOpen, setMoreOpen] = React.useState(false);
  const saved = React.useRef("");
  const draftRef = React.useRef<Draft | null>(null);
  React.useEffect(() => { draftRef.current = draft; }, [draft]);

  React.useEffect(() => {
    if (!workflowApi.data || workflow) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the first load fills the editor once
    setWorkflow(workflowApi.data);
    const first = draftOf(workflowApi.data);
    setDraft(first);
    saved.current = JSON.stringify(first);
  }, [workflowApi.data, workflow]);

  const save = React.useCallback(async (next: Draft): Promise<boolean> => {
    const body = JSON.stringify(next);
    if (body === saved.current) return true;
    setSaveState("saving");
    try {
      const out = await api<Workflow>(`/business/automations/${id}/draft`, { method: "PATCH", body: JSON.stringify({ name: next.name.trim() || "Untitled workflow", description: next.description, trigger: next.trigger, actions: next.actions, requiresApproval: next.requiresApproval, ownerId: next.ownerId ? Number(next.ownerId) : undefined }) });
      saved.current = body;
      setWorkflow(out);
      setSaveState(JSON.stringify(draftRef.current) === body ? "saved" : "unsaved");
      setSaveError(null);
      return true;
    } catch (error) {
      setSaveState("error");
      setSaveError(message(error));
      return false;
    }
  }, [id]);

  // Autosave the draft. It never changes the live version, so saving while editing is safe.
  React.useEffect(() => {
    if (!draft || JSON.stringify(draft) === saved.current) return;
    const timer = window.setTimeout(() => { void save(draft); }, 900);
    return () => window.clearTimeout(timer);
  }, [draft, save]);

  const change = (next: Draft) => {
    if (!draft) return;
    setPast((items) => [...items.slice(-29), draft]);
    setFuture([]);
    setDraft(next);
    setSaveState("unsaved");
    setTestResult(null);
    setShownRun(null);
  };
  const undo = () => { const previous = past[past.length - 1]; if (!previous || !draft) return; setFuture((items) => [draft, ...items]); setPast((items) => items.slice(0, -1)); setDraft(previous); setSaveState("unsaved"); };
  const redo = () => { const next = future[0]; if (!next || !draft) return; setPast((items) => [...items, draft]); setFuture((items) => items.slice(1)); setDraft(next); setSaveState("unsaved"); };
  const flush = async () => (draftRef.current ? save(draftRef.current) : true);
  const undoRef = React.useRef(undo);
  React.useEffect(() => { undoRef.current = undo; });

  const results = React.useMemo(() => new Map<string, RunStep>((testResult?.steps ?? []).map((step) => [step.path, step])), [testResult]);
  const overlaySteps = shownRun?.steps ?? testResult?.steps;
  const overlayResults = React.useMemo(() => (overlaySteps ? new Map<string, RunStep>(overlaySteps.map((step) => [step.path, step])) : undefined), [overlaySteps]);
  const selectedPath = selected === "trigger" ? null : parsePath(selected);
  const selectedStep = selectedPath && draft ? stepAt(draft.actions, selectedPath) : undefined;
  const gives = catalog?.triggers.find((item) => item.type === draft?.trigger.type)?.gives ?? [];
  const live = workflow?.status === "active";
  const outbound = draft ? messagesCustomers(draft.actions, catalog) || Boolean(workflow?.messagesCustomers) : false;
  const problems = workflow?.problems ?? [];
  // The checks come from the saved draft: while a change is still being saved they may be a step
  // behind, so the editor says so instead of showing them as if they were current.
  const checking = saveState === "unsaved" || saveState === "saving";
  // A manager's workflow acts only on records they could open: their team's and unassigned ones.
  const teamOnly = Boolean(catalog?.you && !catalog.you.wholeCompany && gives.some((record) => ["lead", "deal", "quote"].includes(record)));
  const folderName = foldersApi.data?.find((item) => item.id === workflow?.folderId)?.name;
  const myNotices = (noticesApi.data ?? []).filter((item) => item.workflowId === id);
  const inCrm = workspaceId === "crm-sales";
  const listHref = `/automations?workspace=${workspaceId}`;

  // "Bigger canvas": the editor fills the screen (remembered in this browser); Esc goes back.
  // Read on first render: the page shows "Loading" on the server, so this cannot mismatch.
  const [big, setBig] = React.useState(() => { try { return typeof window !== "undefined" && window.localStorage.getItem("janus.workflow-big") === "1"; } catch { return false; } });
  const [panelHidden, setPanelHidden] = React.useState(false);
  const setBigView = React.useCallback((on: boolean) => { setBig(on); try { window.localStorage.setItem("janus.workflow-big", on ? "1" : "0"); } catch { /* storage off */ } }, []);
  React.useEffect(() => {
    if (!big) return;
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing = target && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
      if (event.key === "Escape" && !typing && !document.querySelector("[role=dialog]")) setBigView(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [big, setBigView]);
  const go = (next: Tab) => router.replace(`/automations/${id}?workspace=${workspaceId}${next === "editor" ? "" : `&tab=${next}`}`);
  const openTest = () => { setSelected("trigger"); setPanelTab("test"); setSheetOpen(true); if (tab !== "editor") go("editor"); };
  const openPublish = () => void flush().then(() => setPublishOpen(true));
  const publishOff = busy !== null || (Boolean(workflow) && workflow!.liveVersion !== null && !workflow!.draftChanged && saveState === "saved");
  const select = (key: string, focus?: boolean) => { setSelected(key); setPanelTab("setup"); setSheetOpen(true); if (focus) { setPanelHidden(false); setFocusPanel((n) => n + 1); } };
  // A double-click on a node opens its setup with the first field ready to type in.
  React.useEffect(() => {
    if (!focusPanel) return;
    const timer = window.setTimeout(() => {
      const root = isDesktop() ? panelRef.current : sheetRef.current;
      root?.querySelector<HTMLElement>("input:not([type=hidden]):not([type=checkbox]), textarea, select, [role=combobox]")?.focus();
    }, 60);
    return () => window.clearTimeout(timer);
  }, [focusPanel, selected]);

  const addStep = (item: CatalogStep) => {
    if (!draft || !picker) return;
    const step: WorkflowStep = { id: newId(item.type), action: item.type, module: item.module, title: item.label, config: item.type === "wait" ? { mode: "for", amount: 1, unit: "days" } : item.type === "condition" ? { match: "all", rules: [] } : {}, ...(item.type === "condition" ? { yes: [], no: [] } : {}) };
    change({ ...draft, actions: insertStep(draft.actions, picker.listPath, picker.at, step) });
    select(pathKey([...picker.listPath, picker.at]));
    setPicker(null);
  };
  const remove = (path: StepPath) => {
    if (!draft) return;
    const step = stepAt(draft.actions, path);
    if (!step) return;
    const inner = step.action === "condition" ? walkSteps([...(step.yes ?? []), ...(step.no ?? [])]).length : 0;
    const run = () => { change({ ...draft, actions: removeStep(draft.actions, path) }); setSelected(""); setSheetOpen(false); };
    // One step goes at once, with Undo; an If/else with steps in its branches asks first.
    if (inner) { setConfirm({ title: `Delete ${pathLabel(path).toLowerCase()}?`, text: `It is an If/else: the ${inner} step${inner === 1 ? "" : "s"} in its branches go too. You can undo this.`, action: "Delete", run }); return; }
    run();
    toast(`Deleted ${pathLabel(path).toLowerCase()}`, { action: { label: "Undo", onClick: () => undoRef.current() } });
  };
  const toggleStep = (path: StepPath) => {
    if (!draft) return;
    const step = stepAt(draft.actions, path);
    if (step) change({ ...draft, actions: updateStep(draft.actions, path, { disabled: !step.disabled }) });
  };

  const publish = async () => {
    setBusy("publish");
    try {
      if (!(await flush())) throw new Error(saveError ?? "The draft could not be saved.");
      const out = await api<Workflow>(`/business/automations/${id}/publish`, { method: "POST", body: JSON.stringify({ changeNote: changeNote.trim() }) });
      setWorkflow(out); setPublishOpen(false); setChangeNote("");
      toast.success(`Published v${out.liveVersion}. It is on and runs as you.`);
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };
  const toggle = () => {
    if (!workflow) return;
    if (!live && workflow.liveVersion === null) { setPublishOpen(true); return; }
    const next = live ? "off" : "on";
    const run = async () => {
      setBusy("toggle");
      try {
        const out = await api<Workflow>(`/business/automations/${id}/${next}`, { method: "POST" });
        setWorkflow(out);
        toast.success(next === "on" ? `On: v${out.liveVersion} runs for each new event, acting as ${out.runAs?.name ?? "you"}.` : "Off: no new runs start. Runs already started carry on.");
      } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
    };
    if (next === "on" && workflow.runAs && workflow.runAs.id !== session.user.id) { setConfirm({ title: "Turn it on as you?", text: `${workflow.runAs.name} published it. Turning it on publishes the same steps as a new version whose runs act as you, ${session.user.name}, with your permissions and your team's reach.${workflow.messagesCustomers ? " It can send WhatsApp or email messages to customers." : ""}`, action: "Turn on as me", run: () => void run() }); return; }
    if (next === "on" && workflow.messagesCustomers) { setConfirm({ title: "Turn on a workflow that messages customers?", text: `v${workflow.liveVersion} can send WhatsApp or email messages to customers when it runs.`, action: "Turn on", run: () => void run() }); return; }
    void run();
  };
  const runNow = async () => {
    setBusy("run");
    try {
      await api(`/business/automations/${id}/run`, { method: "POST" });
      toast.success(`Started a run of v${workflow?.liveVersion}.`);
      go("runs");
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  };
  const duplicate = async () => {
    if (!draft) return;
    try {
      const out = await api<Workflow>("/business/automations", { method: "POST", body: JSON.stringify({ name: `${draft.name} (copy)`.slice(0, 160), description: draft.description, trigger: draft.trigger, actions: draft.actions, requiresApproval: draft.requiresApproval, folderId: workflow?.folderId ? Number(workflow.folderId) : null }) });
      toast.success("Copied as a draft, switched off.");
      router.push(`/automations/${out.id}?workspace=${workspaceId}`);
    } catch (error) { toast.error(message(error)); }
  };
  const exportJson = () => {
    if (!draft) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify({ name: draft.name, description: draft.description, trigger: draft.trigger, actions: draft.actions, requiresApproval: draft.requiresApproval }, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `${draft.name.replace(/[^a-z0-9]+/gi, "-").toLowerCase() || "workflow"}.json`; link.click(); URL.revokeObjectURL(url);
  };
  const archive = () => setConfirm({ title: "Archive this workflow?", text: "It stops, runs that have not finished are cancelled, and its run history is kept.", action: "Archive", run: async () => {
    try { await api(`/business/automations/${id}`, { method: "DELETE" }); toast.success("Workflow archived"); router.push(listHref); } catch (error) { toast.error(message(error)); }
  } });
  const readNotices = async () => { try { await api(`/business/automation-notices/read?workflowId=${id}`, { method: "POST" }); noticesApi.reload(); } catch (error) { toast.error(message(error)); } };

  if (workflowApi.error && !workflow) return <div className="mx-auto max-w-xl px-6 py-16 text-center"><h1 className="text-lg font-semibold">This workflow could not be opened</h1><p className="mt-2 text-sm text-muted-foreground">{workflowApi.error}</p><Button className="mt-4" variant="secondary" asChild><Link href={listHref}>Back to workflows</Link></Button></div>;
  if (!workflow || !draft) return <div className="px-6 py-10 text-sm text-muted-foreground"><Loader2 className="mr-2 inline size-4 animate-spin" />Loading workflow…</div>;

  const status = workflow.status === "active" ? { label: `On · v${workflow.liveVersion} live`, tone: "success" as const } : workflow.status === "paused" && workflow.liveVersion ? { label: `Off · v${workflow.liveVersion}`, tone: "neutral" as const } : { label: "Draft · never published", tone: "warning" as const };
  const panel = selected === "trigger" ? <div className="grid gap-4">
    <PanelTabs value={panelTab} onChange={setPanelTab} />
    {panelTab === "setup" ? <TriggerForm trigger={draft.trigger} catalog={catalog} onChange={(trigger) => change({ ...draft, trigger })} /> : <WorkflowTest key={String(draft.trigger.type)} workflowId={id} trigger={draft.trigger} catalog={catalog} hasAi={walkSteps(draft.actions).some(([, step]) => step.action.startsWith("ai_") && !step.disabled)} beforeTest={flush} onResult={setTestResult} />}
  </div> : selectedStep && selectedPath ? <div className="grid gap-4">
    <PanelTabs value={panelTab} onChange={setPanelTab} />
    {panelTab === "setup" ? <>
      <div className="grid gap-1.5"><Label htmlFor="step-name">Name on the card</Label><Input id="step-name" value={selectedStep.title ?? ""} maxLength={120} onChange={(event) => change({ ...draft, actions: updateStep(draft.actions, selectedPath, { title: event.target.value }) })} /></div>
      <StepConfigForm action={selectedStep.action} config={selectedStep.config} trigger={String(draft.trigger.type ?? "")} catalog={catalog} workflowId={id} steps={draft.actions} onChange={(config) => change({ ...draft, actions: updateStep(draft.actions, selectedPath, { config }) })} />
      <label className="flex items-center gap-2 border-t border-border pt-3 text-xs"><input type="checkbox" checked={Boolean(selectedStep.disabled)} onChange={(event) => change({ ...draft, actions: updateStep(draft.actions, selectedPath, { disabled: event.target.checked }) })} />Switch this step off (it is passed over{selectedStep.action === "condition" ? ", with its branches" : ""})</label>
    </> : <>
      {results.get(pathKey(selectedPath)) ? <StepResult step={results.get(pathKey(selectedPath))!} /> : <p className="text-xs text-muted-foreground">{testResult ? "The test did not reach this step (an earlier one stopped it, or it is in the branch not taken)." : "Test the workflow on a record to see what this step would do."}</p>}
      <WorkflowTest key={String(draft.trigger.type)} workflowId={id} trigger={draft.trigger} catalog={catalog} hasAi={walkSteps(draft.actions).some(([, step]) => step.action.startsWith("ai_") && !step.disabled)} beforeTest={flush} onResult={setTestResult} />
    </>}
  </div> : <p className="text-sm text-muted-foreground">Choose the trigger or a step to set it up.</p>;
  const panelTitle = selected === "trigger" ? "How it starts" : selectedPath ? `${pathLabel(selectedPath)}: ${selectedStep?.title || catalog?.actions.find((item) => item.type === selectedStep?.action)?.label || ""}` : "";

  return <div className="mx-auto flex w-full max-w-[1500px] flex-col">
    <header className="z-30 border-b sm:sticky sm:top-0 border-border bg-background/95 px-4 py-3 backdrop-blur sm:px-6">
      <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
        <Link href={listHref} className="inline-flex items-center gap-1 hover:text-foreground"><ArrowLeft className="size-3.5" />{inCrm ? "CRM & Sales · Workflows" : "Workflows"}</Link>
        {folderName && <span>/ {folderName}</span>}
      </nav>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-2">
        <Input aria-label="Workflow name" value={draft.name} maxLength={160} onChange={(event) => change({ ...draft, name: event.target.value })} className="h-9 min-w-[12rem] flex-1 sm:max-w-[24rem] border-transparent bg-transparent px-1 text-lg font-semibold hover:border-input focus:border-input" />
        <Badge variant={status.tone}>{status.label}</Badge>
        {draft.name.length >= 160 && <span role="status" className="text-xs text-warning">A name stops at 160 characters.</span>}
        <span className="text-xs text-muted-foreground" aria-live="polite">{saveState === "saving" ? "Saving draft…" : saveState === "unsaved" ? "Unsaved changes" : saveState === "error" ? <span className="text-danger">Not saved: {saveError}</span> : workflow.draftChanged ? "Draft saved · not live yet" : "Draft saved"}</span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button size="icon" variant="ghost" aria-label="Undo" disabled={!past.length} onClick={undo}><Undo2 className="size-4" /></Button>
          <Button size="icon" variant="ghost" aria-label="Redo" disabled={!future.length} onClick={redo}><Redo2 className="size-4" /></Button>
          <label className="flex items-center gap-2 text-xs"><Switch checked={live} disabled={busy !== null} onCheckedChange={toggle} aria-label={live ? "Turn off" : "Turn on"} />{live ? "On" : "Off"}</label>
          <Button size="sm" variant="secondary" onClick={openTest}><FlaskConical className="size-3.5" />Test</Button>
          {live && draft.trigger.type === "manual" && <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void runNow()}><Play className="size-3.5" />Run now</Button>}
          <Button size="sm" onClick={openPublish} disabled={publishOff}><Rocket className="size-3.5" />Publish</Button>
          <div className="relative">
            <Button size="icon" variant="ghost" aria-label="More" aria-expanded={moreOpen} onClick={() => setMoreOpen((open) => !open)}><MoreHorizontal className="size-4" /></Button>
            {moreOpen && <div className="absolute right-0 top-10 z-40 min-w-[200px] border border-border bg-surface p-1 shadow-lg" onMouseLeave={() => setMoreOpen(false)}>
              <MenuItem onClick={() => { setMoreOpen(false); void duplicate(); }}><Copy className="size-3.5" />Duplicate as a draft</MenuItem>
              <MenuItem onClick={() => { setMoreOpen(false); exportJson(); }}><Download className="size-3.5" />Download as JSON</MenuItem>
              <MenuItem danger onClick={() => { setMoreOpen(false); archive(); }}><Trash2 className="size-3.5" />Archive</MenuItem>
            </div>}
          </div>
        </div>
      </div>
      <div role="tablist" aria-label="Workflow" className="-mb-3 mt-2 flex gap-1 overflow-x-auto">{TABS.map(([key, label]) => <button key={key} role="tab" aria-selected={tab === key} type="button" onClick={() => go(key)} className={`border-b-2 px-3 py-2 text-sm ${tab === key ? "border-accent font-medium text-foreground" : "border-transparent text-muted-foreground hover:text-foreground"}`}>{label}</button>)}</div>
    </header>

    <div className="grid gap-3 px-4 pt-4 sm:px-6">
      {workflow.pausedReason && <Banner tone="danger"><strong>Switched off.</strong> {workflow.pausedReason} Fix the step, publish or switch it back on, then retry the failed runs.</Banner>}
      {myNotices.length > 0 && <Banner tone="danger"><span className="flex-1">{myNotices[0].message}{myNotices.length > 1 ? ` (and ${myNotices.length - 1} more)` : ""} <button type="button" className="underline" onClick={() => go("runs")}>See runs</button></span><button type="button" aria-label="Dismiss" onClick={() => void readNotices()}><X className="size-4" /></button></Banner>}
      {workflow.liveVersion !== null && workflow.draftChanged && tab === "editor" && <Banner tone="info">Changes are saved as a draft. v{workflow.liveVersion} keeps running{live ? "" : " when switched on"} until you publish.</Banner>}
    </div>

    {tab === "editor" && <div className={big ? "fixed inset-0 z-40 flex flex-col bg-background" : "contents"}>
      {big && <div className="flex items-center gap-2 border-b border-border bg-surface px-4 py-2">
        <Button size="sm" variant="ghost" onClick={() => setBigView(false)} title="Back to the normal view (Esc)"><Minimize2 className="size-3.5" />Normal view</Button>
        <p className="min-w-0 flex-1 truncate text-sm font-semibold">{draft.name || workflow.name}</p>
        <span className="hidden text-xs text-muted-foreground sm:inline">{saveState === "saved" ? "Draft saved" : saveState === "error" ? "Not saved" : "Saving…"}</span>
        <Button size="sm" variant="ghost" onClick={undo} title="Undo (Ctrl/⌘+Z)" aria-label="Undo"><Undo2 className="size-3.5" /></Button>
        <Button size="sm" variant="ghost" onClick={redo} title="Redo (Ctrl/⌘+Shift+Z)" aria-label="Redo"><Redo2 className="size-3.5" /></Button>
        <Button size="sm" variant="ghost" className="hidden lg:inline-flex" onClick={() => setPanelHidden((now) => !now)} aria-pressed={panelHidden}>{panelHidden ? <PanelRightOpen className="size-3.5" /> : <PanelRightClose className="size-3.5" />}{panelHidden ? "Show panel" : "Hide panel"}</Button>
        <Button size="sm" variant="secondary" onClick={openTest}><FlaskConical className="size-3.5" />Test</Button>
        <Button size="sm" onClick={openPublish} disabled={publishOff}><Rocket className="size-3.5" />Publish</Button>
      </div>}
    <div className={`grid gap-4 px-4 py-4 sm:px-6 ${big && panelHidden ? "" : "lg:grid-cols-[minmax(0,1fr)_380px]"} ${big ? "min-h-0 flex-1" : ""}`}>
      <div className={`min-w-0 ${big ? "flex min-h-0 flex-col" : ""}`}>
        {!big && <div className="mb-2 flex justify-end"><Button size="sm" variant="ghost" onClick={() => setBigView(true)} title="Fill the screen with the canvas"><Maximize2 className="size-3.5" />Bigger canvas</Button></div>}
        {/* Folded to one line so the canvas keeps its room; each step also shows "Needs setup". */}
        {problems.length > 0 && <details className={`group mb-3 border border-warning/40 bg-warning-muted px-3 py-2 text-xs ${checking ? "opacity-60" : ""}`} aria-busy={checking}><summary className="cursor-pointer font-medium"><AlertTriangle className="mr-1.5 inline size-3.5 align-[-2px]" aria-hidden />Before it can be published: {problems.length} thing{problems.length === 1 ? "" : "s"} to finish<span className="ml-1 font-normal text-muted-foreground group-open:hidden">(show)</span>{checking && <span className="ml-1 font-normal text-muted-foreground">checking your latest change…</span>}</summary><ul className="mt-1 list-disc pl-4">{problems.slice(0, 6).map((text) => <li key={text}>{text}</li>)}</ul>{problems.length > 6 && <p className="mt-1">And {problems.length - 6} more.</p>}</details>}
        <div className={big ? "min-h-0 flex-1" : ""}><WorkflowCanvas tall={big} layoutKey={`janus.workflow-layout.${id}`} trigger={draft.trigger} steps={draft.actions} catalog={catalog} selected={selected} onSelect={select} onDeselect={() => { setSelected(""); setSheetOpen(false); }} onAdd={(listPath, at) => setPicker({ listPath, at })} onMove={(path, by) => change({ ...draft, actions: moveStep(draft.actions, path, by) })} onRemove={remove} onToggle={toggleStep} onUndo={undo} onRedo={redo} results={overlayResults} problems={checking ? [] : problems}
          overlay={shownRun ? { title: `Run of ${shownRun.subject ?? "a record"}`, note: `${runStatus(shownRun.status).label}${shownRun.version ? ` · ran v${shownRun.version}` : ""}, shown on the draft`, onClear: () => setShownRun(null) } : testResult ? { title: `Test on ${testResult.subject || "a run"}`, note: testResult.status === "ok" ? "every step would work" : testResult.status === "refused" ? "has steps Janus does not carry out" : "a step would fail", onClear: () => setTestResult(null) } : null} />
      </div></div>
      <aside ref={panelRef} className={`${big && panelHidden ? "lg:!hidden" : ""} hidden min-w-0 self-start border border-border bg-surface p-4 lg:block lg:overflow-y-auto ${big ? "lg:max-h-full" : "lg:sticky lg:top-36 lg:max-h-[calc(100vh-10rem)]"}`}>
        <h2 className="mb-3 text-sm font-semibold">{panelTitle}</h2>
        {panel}
      </aside>
      <Sheet open={sheetOpen && !isDesktop()} onOpenChange={setSheetOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto p-4 sm:max-w-md lg:hidden">
          <SheetHeader><SheetTitle className="text-left text-sm">{panelTitle}</SheetTitle></SheetHeader>
          <div ref={sheetRef} className="mt-3">{panel}</div>
        </SheetContent>
      </Sheet>
    </div>
    </div>}

    {tab === "runs" && <div className="px-4 py-4 sm:px-6"><WorkflowRuns workflowId={id} onChanged={() => noticesApi.reload()} onShowOnCanvas={(run) => { setShownRun(run); go("editor"); }} /></div>}
    {tab === "versions" && <div className="px-4 py-4 sm:px-6"><WorkflowVersions workflow={workflow} catalog={catalog} onRestored={(out) => { setWorkflow(out); const next = draftOf(out); setDraft(next); saved.current = JSON.stringify(next); go("editor"); }} /></div>}
    {tab === "settings" && <div className="px-4 py-4 sm:px-6"><SettingsTab workflow={workflow} draft={draft} folders={foldersApi.data ?? []} onChange={change} onFolder={async (folderId) => { try { setWorkflow(await api<Workflow>(`/business/automations/${id}/folder`, { method: "POST", body: JSON.stringify({ folderId: folderId ? Number(folderId) : null }) })); toast.success("Folder changed"); } catch (error) { toast.error(message(error)); } }} onArchive={archive} /></div>}

    <StepPicker open={Boolean(picker)} onOpenChange={(open) => { if (!open) setPicker(null); }} catalog={catalog} gives={gives} depth={picker ? picker.listPath.filter((part) => typeof part === "string").length : 0} onPick={addStep} />
    <Dialog open={publishOpen} onOpenChange={setPublishOpen}>
      <DialogContent>
        <DialogHeader><DialogTitle>Publish v{(workflow.liveVersion ?? 0) + 1}</DialogTitle><DialogDescription>{workflow.liveVersion ? `New runs use v${(workflow.liveVersion ?? 0) + 1}; runs already started finish on the version they started with.` : "Publishing switches it on: it runs for each new event from now on."}</DialogDescription></DialogHeader>
        {problems.length ? <div className="border border-warning/40 bg-warning-muted px-3 py-2 text-xs"><p className="font-medium">Finish these first:</p><ul className="mt-1 list-disc pl-4">{problems.map((text) => <li key={text}>{text}</li>)}</ul></div> : <div className="grid gap-3 text-sm">
          <p>Runs will act as you, <strong>{session.user.name}</strong>, with your permissions{workflow.runAs && workflow.runAs.id !== session.user.id ? ` (now ${workflow.runAs.name})` : ""}.</p>
          {teamOnly && <p className="flex items-start gap-2 border border-warning/40 bg-warning-muted px-3 py-2 text-xs"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden /><span><strong>This workflow only acts on your team&apos;s leads.</strong> Runs on leads and deals owned by anyone outside your team (for example a web-form lead that lands on an admin) are skipped, and each shows in Runs with the reason. To act on every lead, ask an admin to publish it.</span></p>}
          {outbound && <p className="flex items-start gap-2 border border-warning/40 bg-warning-muted px-3 py-2 text-xs"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />This workflow messages customers on WhatsApp or email. Test it on a real chat first.</p>}
          {draft.requiresApproval && <p className="text-xs text-muted-foreground">Every run waits for approval before its first step.</p>}
          <div className="grid gap-1.5"><Label htmlFor="change-note">What changed (optional)</Label><Textarea id="change-note" value={changeNote} maxLength={500} onChange={(event) => setChangeNote(event.target.value)} placeholder="Give IndiaMART leads to the Pune team" /></div>
        </div>}
        <DialogFooter><Button variant="secondary" onClick={() => setPublishOpen(false)}>Cancel</Button><Button disabled={problems.length > 0 || busy !== null || saveState === "error"} onClick={() => void publish()}>{busy === "publish" && <Loader2 className="size-3.5 animate-spin" />}Publish and switch on</Button></DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog open={Boolean(confirm)} onOpenChange={(open) => { if (!open) setConfirm(null); }}>
      <DialogContent><DialogHeader><DialogTitle>{confirm?.title}</DialogTitle><DialogDescription>{confirm?.text}</DialogDescription></DialogHeader><DialogFooter><Button variant="secondary" onClick={() => setConfirm(null)}>Cancel</Button><Button onClick={() => { confirm?.run(); setConfirm(null); }}>{confirm?.action}</Button></DialogFooter></DialogContent>
    </Dialog>
  </div>;
}

function isDesktop() { return typeof window !== "undefined" && window.matchMedia("(min-width: 1024px)").matches; }

function PanelTabs({ value, onChange }: { value: "setup" | "test"; onChange: (value: "setup" | "test") => void }) {
  return <div role="tablist" className="grid grid-cols-2 border border-border text-xs">{(["setup", "test"] as const).map((key) => <button key={key} role="tab" type="button" aria-selected={value === key} onClick={() => onChange(key)} className={`py-1.5 ${value === key ? "bg-accent-muted font-medium text-accent" : "text-muted-foreground hover:bg-surface-2"}`}>{key === "setup" ? "Set up" : "Test"}</button>)}</div>;
}

function StepResult({ step }: { step: RunStep }) {
  const bad = step.status === "would_fail" || step.status === "refused";
  return <div className={`border px-3 py-2 text-xs ${bad ? "border-danger/30 bg-danger/5 text-danger" : "border-success/40 bg-success-muted"}`}><p className="font-medium">{bad ? "Would fail" : step.status === "would_wait" ? "Would wait" : "Would work"}</p><p className="mt-0.5">{step.error?.message ?? step.detail}</p></div>;
}

function Banner({ tone, children }: { tone: "danger" | "info"; children: React.ReactNode }) {
  return <div role={tone === "danger" ? "alert" : "status"} className={`flex items-start gap-2 border px-3 py-2 text-sm ${tone === "danger" ? "border-danger/30 bg-danger/5 text-danger" : "border-info/30 bg-info-muted text-foreground"}`}>{children}</div>;
}

function MenuItem({ children, onClick, danger }: { children: React.ReactNode; onClick: () => void; danger?: boolean }) {
  return <button type="button" onClick={onClick} className={`flex w-full items-center gap-2 px-2 py-2 text-left text-xs hover:bg-surface-2 ${danger ? "text-danger" : ""}`}>{children}</button>;
}

function SettingsTab({ workflow, draft, folders, onChange, onFolder, onArchive }: { workflow: Workflow; draft: Draft; folders: Folder[]; onChange: (draft: Draft) => void; onFolder: (folderId: string | null) => void; onArchive: () => void }) {
  const members = useApi<Member[]>("/members/directory");
  const select = "h-9 w-full border border-input bg-surface px-3 text-sm";
  return <div className="grid max-w-2xl gap-5">
    <div className="grid gap-1.5"><Label htmlFor="wf-description">What it is for</Label><Textarea id="wf-description" value={draft.description} maxLength={1000} onChange={(event) => onChange({ ...draft, description: event.target.value })} placeholder="Give every IndiaMART lead an owner within a minute" /></div>
    <div className="grid gap-4 sm:grid-cols-2">
      <div className="grid gap-1.5"><Label htmlFor="wf-folder">Folder</Label><select id="wf-folder" className={select} value={workflow.folderId ?? ""} onChange={(event) => onFolder(event.target.value || null)}><option value="">No folder</option>{folders.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></div>
      <div className="grid gap-1.5"><Label htmlFor="wf-owner">Owner (told when it fails)</Label><select id="wf-owner" className={select} value={draft.ownerId ?? ""} onChange={(event) => onChange({ ...draft, ownerId: event.target.value || null })}>{!members.data && draft.ownerId && <option value={draft.ownerId}>{workflow.ownerName ?? "Current owner"}</option>}{(members.data ?? []).map((item) => <option key={item.user_id} value={item.user_id}>{item.name}</option>)}</select></div>
    </div>
    <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={draft.requiresApproval} onChange={(event) => onChange({ ...draft, requiresApproval: event.target.checked })} /><span>Ask for approval before every run<span className="block text-xs text-muted-foreground">Someone who approves workflows approves or turns down each run on the Workflows page. To wait at one point only, add a “Wait for approval” step instead.</span></span></label>
    <div className="border border-border bg-surface p-3 text-sm">
      <p className="font-medium">Who runs act as</p>
      <p className="mt-1 text-muted-foreground">{workflow.runAs ? `${workflow.runAs.name}, who published the live version. Each step can do only what they can do on the screen.` : "The person who publishes it. Each step can do only what they can do on the screen."} Approving a run does not change who it acts as. Switching it on when someone else published it makes you the person runs act as.</p>
      <p className="mt-2 font-medium">When runs fail</p>
      <p className="mt-1 text-muted-foreground">The owner is told (at most once an hour). After 5 failed runs in a row it switches itself off and says why{workflow.failureStreak ? `; ${workflow.failureStreak} in a row now` : ""}.</p>
    </div>
    <div><Button variant="secondary" className="text-danger" onClick={onArchive}><Trash2 className="size-3.5" />Archive workflow</Button><p className="mt-1 text-xs text-muted-foreground">Its run history is kept.</p></div>
  </div>;
}
