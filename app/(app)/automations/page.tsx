"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, Archive, Folder, MoreHorizontal, Plus, Power, Search, Trash2, Workflow as WorkflowIcon, X, XCircle } from "lucide-react";
import { toast } from "sonner";
import { AiPageShell } from "@/components/ai/ai-shell";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useApi } from "@/lib/api/use-api";
import { api, message } from "@/lib/api/client";
import { firstTrigger, workflowModule } from "@/components/automations/automation-meta";
import { RunsWaiting, StarterCards, StarterSetup, whenItStarts, type WorkflowStarter } from "@/components/business/workflow-starters";
import { when, type AutomationCatalog, type Workflow, type WorkflowNotice, type WorkflowRun, type WorkflowStats } from "@/lib/api/automations-types";

type FolderRow = { id: string; name: string; count?: number };
type Row = Workflow & { stats?: WorkflowStats };
const MODULE_NAMES: Record<string, string> = { communication: "Team Chat", crm_sales: "CRM & Sales", hr_people: "HR & People", finance_accounting: "Finance", projects_delivery: "Projects", customer_support: "Support", operations_inventory: "Operations", it_infrastructure: "IT" };
// The names templates use for the workspaces they touch.
const MODULE_LABEL: Record<string, string> = { crm_sales: "CRM & Sales", hr_people: "HR & People", finance_accounting: "Finance & Accounting", projects_delivery: "Projects & Delivery", customer_support: "Customer Support & Success", operations_inventory: "Operations & Inventory", it_infrastructure: "IT & Infrastructure", communication: "Team Chat" };
const on = (item: Workflow) => item.status === "active";

/**
 * The company's workflows. In CRM & Sales it lists only those that start from or act on leads,
 * deals, quotes and customer chats; elsewhere it lists them all. Run figures are counted on the
 * server for the last 7 days; test runs are not runs.
 */
/** Workflows are built and run by people who manage automations; everyone else is told so, plainly. */
export default function AutomationsPage() {
  const session = useSession();
  const manages = session.permissions.includes("*") || session.permissions.includes("automations:manage");
  if (manages) return <WorkflowsPage />;
  if (session.permissions.includes("approvals:manage")) return <ApprovalsOnly />;
  return <AiPageShell page="workflows" title="Workflows" description="Work Janus does by itself the moment something happens."><p className="border border-border bg-surface-2 px-4 py-3 text-sm text-muted-foreground">Workflows are set up by the people who manage automations in your company. Ask your manager or an admin if you need one.</p></AiPageShell>;
}

const NO_NAMES = new Map<string, string>();

/** Someone who approves workflow runs but does not build workflows: only the runs waiting for them. */
function ApprovalsOnly() {
  const search = useSearchParams();
  const waiting = useApi<WorkflowRun[]>("/business/automations/executions?status=pending_approval&limit=50");
  return <AiPageShell page="workflows" title="Workflow approvals" description="Workflow runs waiting for someone to approve them. Nothing after the approval happens until you decide. The workflows themselves are built by the people who manage automations.">
    {waiting.error ? <p role="alert" className="border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">Runs waiting for approval could not be loaded: {waiting.error}</p>
      : waiting.loading && !waiting.data ? <p className="py-12 text-sm text-muted-foreground">Loading runs waiting for approval…</p>
      : waiting.data?.length ? <RunsWaiting runs={waiting.data} names={NO_NAMES} canApprove onChanged={waiting.reload} focus={search.get("approve")} max={50} />
      : <EmptyState icon={WorkflowIcon} title="Nothing is waiting for your approval" description="When a workflow run needs a decision, it shows here and in your bell." />}
  </AiPageShell>;
}

function WorkflowsPage() {
  const router = useRouter();
  const search = useSearchParams();
  const session = useSession();
  const { workspaceId } = useWorkspace();
  const inCrm = workspaceId === "crm-sales";
  // Each workspace lists its own workflows and offers its own triggers; Business sees them all.
  const area = workflowModule(workspaceId);
  const moduleName = area ? MODULE_NAMES[area] : null;
  const canApprove = session.permissions.includes("*") || session.permissions.includes("approvals:manage");
  const workflows = useApi<Workflow[]>(`/business/automations${area ? `?module=${area}` : ""}`);
  const stats = useApi<WorkflowStats[]>("/business/automations/stats?days=7");
  const folders = useApi<FolderRow[]>("/business/automation-folders");
  const templates = useApi<WorkflowStarter[]>("/business/automation-templates");
  const catalog = useApi<AutomationCatalog>(`/business/automation-catalog${area ? `?module=${area}` : ""}`);
  const notices = useApi<WorkflowNotice[]>("/business/automation-notices");
  const waiting = useApi<WorkflowRun[]>("/business/automations/executions?status=pending_approval&limit=50");
  const [starter, setStarter] = React.useState<WorkflowStarter | null>(null);
  const [query, setQuery] = React.useState("");
  const [status, setStatus] = React.useState("all");
  const [folder, setFolder] = React.useState(search.get("folder") ?? "all");
  const [selected, setSelected] = React.useState<string[]>([]);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [templatesOpen, setTemplatesOpen] = React.useState(false);
  const [folderOpen, setFolderOpen] = React.useState(false);
  const [newName, setNewName] = React.useState("");
  const [newDescription, setNewDescription] = React.useState("");
  const [newFolderId, setNewFolderId] = React.useState("");
  const [newFolderName, setNewFolderName] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [createError, setCreateError] = React.useState<string | null>(null);
  const [confirm, setConfirm] = React.useState<{ title: string; text: string; action: string; run: () => void } | null>(null);

  const byId = React.useMemo(() => new Map((stats.data ?? []).map((row) => [row.workflowId, row])), [stats.data]);
  const rows: Row[] = React.useMemo(() => (workflows.data ?? []).map((item) => ({ ...item, stats: byId.get(item.id) })), [workflows.data, byId]);
  const names = React.useMemo(() => new Map(rows.map((item) => [item.id, item.name])), [rows]);
  const visibleIds = new Set(rows.map((item) => item.id));
  const shownNotices = (notices.data ?? []).filter((item) => visibleIds.has(item.workflowId));
  const shownWaiting = (waiting.data ?? []).filter((run) => visibleIds.has(run.workflowId));
  const starters = (templates.data ?? []).filter((item) => !area || (item.modules ?? []).includes(MODULE_LABEL[area] ?? ""));
  // Folders are the company's; each counts only this workspace's workflows in it.
  const folderRows = (folders.data ?? []).map((item) => ({ ...item, count: rows.filter((row) => row.folderId === item.id).length }));
  const totals = rows.reduce((sum, item) => ({ runs: sum.runs + (item.stats?.runs ?? 0), failed: sum.failed + (item.stats?.failed ?? 0), waiting: sum.waiting + (item.stats?.waiting ?? 0) }), { runs: 0, failed: 0, waiting: 0 });
  const attention = (item: Row) => Boolean(item.problems.length || item.stats?.failed || item.stats?.waiting || item.pausedReason);
  const visible = rows.filter((item) => {
    const q = query.trim().toLowerCase();
    const text = [item.name, item.description, whenItStarts(item.trigger, catalog.data)].join(" ").toLowerCase();
    const matchesStatus = status === "all" || (status === "on" && on(item)) || (status === "off" && item.status === "paused") || (status === "draft" && item.liveVersion === null) || (status === "attention" && attention(item));
    return (!q || text.includes(q)) && matchesStatus && (folder === "all" || item.folderId === folder);
  }).sort((a, b) => Date.parse(String(b.updatedAt ?? "")) - Date.parse(String(a.updatedAt ?? "")));
  const open = (item: Workflow) => router.push(`/automations/${item.id}?workspace=${workspaceId}`);
  const reload = () => { workflows.reload(); stats.reload(); waiting.reload(); notices.reload(); folders.reload(); };

  const switchOne = async (item: Workflow, next: "on" | "off") => {
    try {
      const out = await api<Workflow>(`/business/automations/${item.id}/${next}`, { method: "POST" });
      toast.success(next === "on" ? `“${item.name}” is on (v${out.liveVersion}).` : `“${item.name}” is off. Runs already started carry on.`);
    } catch (error) { toast.error(`${item.name}: ${message(error)}`); }
  };
  const toggle = (item: Workflow) => {
    const next = on(item) ? "off" : "on";
    const run = async () => { await switchOne(item, next); reload(); };
    if (next === "on" && item.liveVersion === null) { setConfirm({ title: `Publish “${item.name}”?`, text: "It has never been published. Turning it on publishes the draft as v1, and runs act as you. Open it to test it first.", action: "Publish and turn on", run: () => void run() }); return; }
    if (next === "on" && item.runAs && item.runAs.id !== session.user.id) { setConfirm({ title: `Turn on “${item.name}” as you?`, text: `${item.runAs.name} published it. Turning it on publishes the same steps as a new version whose runs act as you, with your permissions and your team's reach.${item.messagesCustomers ? " It can send WhatsApp or email messages to customers." : ""}`, action: "Turn on as me", run: () => void run() }); return; }
    if (next === "on" && item.messagesCustomers) { setConfirm({ title: "Turn on a workflow that messages customers?", text: `“${item.name}” can send WhatsApp or email messages to customers when it runs.`, action: "Turn on", run: () => void run() }); return; }
    void run();
  };
  const bulk = (action: "on" | "off" | "archive") => {
    const chosen = rows.filter((item) => selected.includes(item.id));
    if (!chosen.length) return;
    const run = async () => {
      for (const item of chosen) {
        if (action === "archive") { try { await api(`/business/automations/${item.id}`, { method: "DELETE" }); } catch (error) { toast.error(`${item.name}: ${message(error)}`); } }
        else if ((action === "on") !== on(item)) await switchOne(item, action);
      }
      setSelected([]); reload();
    };
    if (action === "archive") { setConfirm({ title: `Archive ${chosen.length} workflow${chosen.length === 1 ? "" : "s"}?`, text: "They stop, their unfinished runs are cancelled, and their history is kept.", action: "Archive", run: () => void run() }); return; }
    if (action === "on" && chosen.some((item) => item.messagesCustomers || item.liveVersion === null || (item.runAs && item.runAs.id !== session.user.id))) { setConfirm({ title: "Turn these on?", text: "Some of them message customers, have never been published, or were published by someone else. Turning those on publishes them as a new version whose runs act as you.", action: "Turn on", run: () => void run() }); return; }
    void run();
  };
  const archive = (item: Workflow) => setConfirm({ title: `Archive “${item.name}”?`, text: "It stops, its unfinished runs are cancelled, and its history is kept.", action: "Archive", run: async () => { try { await api(`/business/automations/${item.id}`, { method: "DELETE" }); toast.success("Workflow archived"); reload(); } catch (error) { toast.error(message(error)); } } });
  const move = async (item: Workflow, folderId: string | null) => { try { await api(`/business/automations/${item.id}/folder`, { method: "POST", body: JSON.stringify({ folderId: folderId ? Number(folderId) : null }) }); reload(); toast.success(folderId ? "Moved to the folder" : "Taken out of the folder"); } catch (error) { toast.error(message(error)); } };
  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!newName.trim()) return;
    setSaving(true);
    try {
      const out = await api<Workflow>("/business/automations", { method: "POST", body: JSON.stringify({ name: newName.trim(), description: newDescription.trim(), trigger: { type: (area && firstTrigger[area]) || "manual" }, actions: [], requiresApproval: false, folderId: newFolderId ? Number(newFolderId) : null, ...(area ? { workspace: area } : {}) }) });
      setCreateOpen(false); setNewName(""); setNewDescription(""); setCreateError(null);
      router.push(`/automations/${out.id}?workspace=${workspaceId}`);
    } catch (error) { setCreateError(message(error)); } finally { setSaving(false); }
  };
  const createFolder = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!newFolderName.trim()) return;
    try { await api("/business/automation-folders", { method: "POST", body: JSON.stringify({ name: newFolderName.trim() }) }); setFolderOpen(false); setNewFolderName(""); folders.reload(); toast.success("Folder created"); } catch (error) { toast.error(message(error)); }
  };
  const deleteFolder = (item: FolderRow) => setConfirm({ title: `Delete the folder “${item.name}”?`, text: "Its workflows stay, without a folder.", action: "Delete folder", run: async () => { try { await api(`/business/automation-folders/${item.id}`, { method: "DELETE" }); if (folder === item.id) setFolder("all"); reload(); toast.success("Folder deleted"); } catch (error) { toast.error(message(error)); } } });
  const dismissNotices = async () => { try { await api("/business/automation-notices/read", { method: "POST" }); notices.reload(); } catch (error) { toast.error(message(error)); } };

  const loading = workflows.loading && !workflows.data;
  return <AiPageShell page="workflows" title={inCrm ? "CRM workflows" : moduleName ? `${moduleName} workflows` : "Workflows"} description={inCrm ? "Work Janus does the moment something happens in sales: a lead comes in, a deal moves or is won, a quote is sent or answered, a customer writes. Each one can check the record, wait, and then act." : moduleName ? (catalog.data && catalog.data.triggers.every((t) => t.type === "manual") ? `${moduleName}'s own workflows. Nothing in ${moduleName} can start one by itself yet, so they start by hand; each can still check records, wait, and act.` : `${moduleName}'s own workflows: work Janus does the moment something happens here. Each can check the record, wait, and then act.`) : "Every workflow in the company, from every workspace: work Janus does the moment something happens: a lead comes in, a deal is won, a quote is sent, a ticket opens, money is asked for or a customer writes."} actions={<div className="flex flex-wrap items-center gap-2"><Button size="sm" variant="secondary" onClick={() => setTemplatesOpen(true)}><Folder className="size-3.5" />Templates</Button><Button size="sm" onClick={() => { setCreateError(null); setCreateOpen(true); }}><Plus className="size-3.5" />Create workflow</Button></div>}>
    <div className="grid min-h-0 flex-1 border border-border bg-surface md:grid-cols-[200px_minmax(0,1fr)]">
      <aside className="border-b border-border px-4 py-4 md:border-b-0 md:border-r">
        <p className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Folders</p>
        <div className="md:hidden"><select aria-label="Folder" value={folder} onChange={(event) => setFolder(event.target.value)} className="h-9 w-full border border-input bg-surface px-3 text-sm"><option value="all">All workflows ({rows.length})</option>{folderRows.map((item) => <option key={item.id} value={item.id}>{item.name} ({item.count ?? 0})</option>)}</select></div>
        <div className="hidden gap-1 md:grid">
          <FolderButton active={folder === "all"} label={inCrm ? "All CRM workflows" : moduleName ? `All ${moduleName} workflows` : "All workflows"} count={rows.length} onClick={() => setFolder("all")} />
          {folderRows.map((item) => <div key={item.id} className="group flex items-center gap-1"><div className="min-w-0 flex-1"><FolderButton active={folder === item.id} label={item.name} count={item.count} onClick={() => setFolder(item.id)} /></div><button type="button" aria-label={`Delete folder ${item.name}`} className="p-1 text-muted-foreground opacity-0 hover:text-danger focus:opacity-100 group-hover:opacity-100" onClick={() => deleteFolder(item)}><Trash2 className="size-3.5" /></button></div>)}
          <Button variant="ghost" size="sm" className="justify-start text-xs" onClick={() => setFolderOpen(true)}><Plus className="size-3.5" />New folder</Button>
        </div>
      </aside>
      <div className="min-w-0 px-4 py-4 sm:px-5">
        <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          <Tile label="Workflows" value={rows.length} note={`${rows.filter((item) => item.liveVersion === null).length} never published`} />
          <Tile label="On" value={rows.filter(on).length} note="running now" tone={rows.some(on) ? "text-success" : ""} />
          <Tile label="Runs (7 days)" value={totals.runs} note={stats.error ? "could not be counted" : "tests not counted"} />
          <Tile label="Failed (7 days)" value={totals.failed} note="can be retried" tone={totals.failed ? "text-danger" : ""} />
          <Tile label="Not finished" value={totals.waiting} note="waiting or for approval" tone={totals.waiting ? "text-warning" : ""} />
        </div>
        {shownNotices.length > 0 && <section aria-label="Workflow problems" className="mb-4 border border-danger/30 bg-danger/5 p-3 text-sm">
          <div className="flex items-start gap-2"><AlertTriangle className="mt-0.5 size-4 shrink-0 text-danger" aria-hidden /><div className="min-w-0 flex-1"><p className="font-medium text-danger">{shownNotices.length === 1 ? "A workflow needs you" : `${shownNotices.length} workflow notices need you`}</p><ul className="mt-1 grid gap-1">{shownNotices.slice(0, 4).map((item) => <li key={item.id}><Link href={`/automations/${item.workflowId}?workspace=${workspaceId}&tab=runs`} className="hover:underline">{item.message}</Link> <span className="text-xs text-muted-foreground">· {when(item.createdAt)}</span></li>)}</ul></div><button type="button" aria-label="Dismiss these notices" onClick={() => void dismissNotices()}><X className="size-4" /></button></div>
        </section>}
        <RunsWaiting runs={shownWaiting} names={names} canApprove={canApprove} onChanged={reload} focus={search.get("approve")} />
        <div className="flex flex-wrap items-center gap-2 border-b border-border pb-4">
          <div className="relative min-w-[200px] flex-1"><Search className="absolute left-2.5 top-2.5 size-3.5 text-muted-foreground" aria-hidden /><Input aria-label="Search workflows" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search workflows…" className="h-9 pl-8" /></div>
          <select aria-label="Show" value={status} onChange={(event) => setStatus(event.target.value)} className="h-9 border border-input bg-surface px-3 text-xs"><option value="all">All</option><option value="on">On</option><option value="off">Off</option><option value="draft">Never published</option><option value="attention">Needs attention</option></select>
        </div>
        {selected.length > 0 && <div className="my-3 flex flex-wrap items-center gap-2 border border-accent/30 bg-accent-muted px-3 py-2 text-xs"><span className="font-medium">{selected.length} selected</span><Button size="sm" variant="secondary" onClick={() => bulk("on")}><Power className="size-3.5" />Turn on</Button><Button size="sm" variant="secondary" onClick={() => bulk("off")}><XCircle className="size-3.5" />Turn off</Button><Button size="sm" variant="secondary" onClick={() => bulk("archive")}><Archive className="size-3.5" />Archive</Button></div>}
        {workflows.error ? <p role="alert" className="my-4 border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">Workflows could not be loaded: {workflows.error}</p>
          : loading ? <p className="py-12 text-sm text-muted-foreground">Loading workflows…</p>
          : !rows.length && starters.length ? <div className="py-6"><h2 className="text-base font-semibold">Start with one that runs today</h2><p className="mb-4 mt-1 max-w-2xl text-sm text-muted-foreground">Pick one, answer a question, and switch it on. You can change every step afterwards.</p><StarterCards starters={starters} catalog={catalog.data} onPick={setStarter} /><Button variant="ghost" size="sm" className="mt-4" onClick={() => setCreateOpen(true)}><Plus className="size-3.5" />Or build your own</Button></div>
          : !visible.length ? <div className="py-12"><EmptyState icon={WorkflowIcon} title={rows.length ? "No workflows match" : "No workflows yet"} description={rows.length ? "Try another search, filter or folder." : "Build one, or start from a template."} action={!rows.length ? <Button onClick={() => setCreateOpen(true)}><Plus className="size-3.5" />Create workflow</Button> : undefined} /></div>
          : <>
            <div className="mt-3 hidden overflow-hidden border border-border xl:block"><table className="w-full table-fixed text-sm"><thead><tr className="border-b border-border bg-surface-2 text-left text-[10px] uppercase tracking-wide text-muted-foreground"><th className="w-10 px-3 py-2.5"><input type="checkbox" aria-label="Select all workflows" checked={visible.length > 0 && selected.length === visible.length} onChange={() => setSelected(selected.length === visible.length ? [] : visible.map((item) => item.id))} /></th><th className="w-16 px-2 py-2.5">On</th><th className="px-3 py-2.5">Workflow</th><th className="w-[30%] px-3 py-2.5">When</th><th className="w-[17%] px-3 py-2.5">Last 7 days</th><th className="w-12 px-2 py-2.5" /></tr></thead>
              <tbody>{visible.map((item) => <tr key={item.id} className="cursor-pointer border-b border-border align-top last:border-0 hover:bg-surface-2" onClick={() => open(item)}>
                <td className="px-3 py-3" onClick={(event) => event.stopPropagation()}><input type="checkbox" aria-label={`Select ${item.name}`} checked={selected.includes(item.id)} onChange={(event) => setSelected((current) => event.target.checked ? [...current, item.id] : current.filter((id) => id !== item.id))} /></td>
                <td className="px-2 py-3" onClick={(event) => event.stopPropagation()}><Switch checked={on(item)} onCheckedChange={() => toggle(item)} aria-label={on(item) ? `Turn ${item.name} off` : `Turn ${item.name} on`} /></td>
                <td className="px-3 py-3"><Summary item={item} /></td>
                <td className="px-3 py-3 text-xs"><p>{whenItStarts(item.trigger, catalog.data)}</p><p className="mt-0.5 text-muted-foreground">{item.modules.length ? `→ ${item.modules.map((m) => MODULE_NAMES[m] ?? m).join(", ")}` : "No steps yet"}</p></td>
                <td className="px-3 py-3 text-xs"><RunFigures item={item} /></td>
                <td className="px-2 py-3" onClick={(event) => event.stopPropagation()}><RowMenu item={item} folders={folderRows} onOpen={() => open(item)} onMove={(id) => void move(item, id)} onArchive={() => archive(item)} /></td>
              </tr>)}</tbody></table></div>
            <ul className="mt-3 grid gap-2 xl:hidden">{visible.map((item) => <li key={item.id} className="border border-border bg-surface p-3">
              <div className="flex items-start gap-3"><button type="button" className="min-w-0 flex-1 text-left" onClick={() => open(item)}><Summary item={item} /></button><Switch checked={on(item)} onCheckedChange={() => toggle(item)} aria-label={on(item) ? `Turn ${item.name} off` : `Turn ${item.name} on`} /></div>
              <p className="mt-2 text-xs">{whenItStarts(item.trigger, catalog.data)}</p>
              <div className="mt-1 flex items-center justify-between gap-2 text-xs"><RunFigures item={item} /><RowMenu item={item} folders={folderRows} onOpen={() => open(item)} onMove={(id) => void move(item, id)} onArchive={() => archive(item)} /></div>
            </li>)}</ul>
          </>}
        <p className="mt-4 text-xs text-muted-foreground">A workflow starts when something happens, when a lead or deal has had no activity for some days, or on a schedule. It can check a record (If/else), wait, ask for approval, assign and tag leads, change their stage, add follow-ups, create and update deals, message customers in chats, email, notify a person, post in Team Chat, call another app and add project tasks. What runs is its published version; saving changes keeps them as a draft until you publish.</p>
      </div>
    </div>

    <Dialog open={createOpen} onOpenChange={setCreateOpen}><DialogContent><DialogHeader><DialogTitle>Create a workflow</DialogTitle><DialogDescription>It opens in the editor as a draft. Nothing runs until you publish it.</DialogDescription></DialogHeader>
      <form onSubmit={create} className="grid gap-4">
        <div className="grid gap-1.5"><Label htmlFor="new-name">Name</Label><Input id="new-name" value={newName} maxLength={160} onChange={(event) => setNewName(event.target.value)} placeholder={inCrm ? "Route IndiaMART leads" : "Flag urgent tickets"} required />{newName.length >= 160 && <p role="status" className="text-xs text-warning">A name stops at 160 characters.</p>}</div>
        <div className="grid gap-1.5"><Label htmlFor="new-description">What it is for (optional)</Label><Textarea id="new-description" value={newDescription} maxLength={1000} onChange={(event) => setNewDescription(event.target.value)} /></div>
        {folderRows.length > 0 && <div className="grid gap-1.5"><Label htmlFor="new-folder">Folder</Label><select id="new-folder" value={newFolderId} onChange={(event) => setNewFolderId(event.target.value)} className="h-9 border border-input bg-surface px-2 text-sm"><option value="">No folder</option>{folderRows.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></div>}
        {createError && <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-danger">{createError}</p>}
        <DialogFooter><Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>Cancel</Button><Button type="submit" disabled={saving || !newName.trim()}>{saving ? "Creating…" : "Create and open"}</Button></DialogFooter>
      </form></DialogContent></Dialog>
    <Dialog open={folderOpen} onOpenChange={setFolderOpen}><DialogContent><DialogHeader><DialogTitle>New folder</DialogTitle><DialogDescription>File workflows by team or purpose. Deleting a folder keeps its workflows.</DialogDescription></DialogHeader><form onSubmit={createFolder} className="grid gap-4"><div className="grid gap-1.5"><Label htmlFor="folder-name">Name</Label><Input id="folder-name" value={newFolderName} maxLength={80} onChange={(event) => setNewFolderName(event.target.value)} required /></div><DialogFooter><Button type="button" variant="ghost" onClick={() => setFolderOpen(false)}>Cancel</Button><Button type="submit" disabled={!newFolderName.trim()}>Create folder</Button></DialogFooter></form></DialogContent></Dialog>
    <Dialog open={templatesOpen} onOpenChange={setTemplatesOpen}><DialogContent className="max-h-[90vh] max-w-4xl overflow-y-auto"><DialogHeader><DialogTitle>Templates</DialogTitle><DialogDescription>Ready-made workflows that run as they are once you answer a question. Each can be changed afterwards.</DialogDescription></DialogHeader>{starters.length ? <StarterCards starters={starters} catalog={catalog.data} onPick={(item) => { setTemplatesOpen(false); setStarter(item); }} /> : <EmptyState icon={Folder} title="No templates here" description="Create a workflow from scratch instead." />}</DialogContent></Dialog>
    <Dialog open={Boolean(confirm)} onOpenChange={(value) => { if (!value) setConfirm(null); }}><DialogContent><DialogHeader><DialogTitle>{confirm?.title}</DialogTitle><DialogDescription>{confirm?.text}</DialogDescription></DialogHeader><DialogFooter><Button variant="secondary" onClick={() => setConfirm(null)}>Cancel</Button><Button onClick={() => { confirm?.run(); setConfirm(null); }}>{confirm?.action}</Button></DialogFooter></DialogContent></Dialog>
    {starter && <StarterSetup starter={starter} catalog={catalog.data} onClose={() => setStarter(null)} onDone={(id) => { setStarter(null); reload(); router.push(`/automations/${id}?workspace=${workspaceId}`); }} />}
  </AiPageShell>;
}

function Tile({ label, value, note, tone = "" }: { label: string; value: number; note: string; tone?: string }) {
  return <div className="border border-border bg-surface p-3"><p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p><p className={`mt-1 text-xl font-bold tabular-nums ${tone}`}>{value}</p><p className="mt-0.5 text-[10px] text-muted-foreground">{note}</p></div>;
}

function FolderButton({ active, label, count, onClick }: { active: boolean; label: string; count?: number; onClick: () => void }) {
  return <button type="button" onClick={onClick} className={`flex w-full items-center justify-between gap-2 px-2 py-2 text-left text-xs ${active ? "bg-accent-muted font-medium" : "text-muted-foreground hover:bg-surface-2"}`}><span className="flex min-w-0 items-center gap-2"><Folder className="size-3.5 shrink-0" aria-hidden /><span className="truncate">{label}</span></span>{count !== undefined && <span className="tabular-nums">{count}</span>}</button>;
}

function Summary({ item }: { item: Row }) {
  return <>
    <p className="flex flex-wrap items-center gap-1.5 font-medium">{item.name}{item.liveVersion === null ? <Badge variant="warning">Draft</Badge> : <Badge variant="neutral">v{item.liveVersion}</Badge>}{item.draftChanged && <Badge variant="info">Changes not live</Badge>}</p>
    {item.description && <p className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">{item.description}</p>}
    {item.pausedReason ? <p className="mt-1 flex items-start gap-1 text-xs text-danger"><AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden />{item.pausedReason}</p>
      : item.problems.length ? <p className="mt-1 flex items-start gap-1 text-xs text-warning"><AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden /><span>Draft not ready: {item.problems[0]}{item.problems.length > 1 ? ` (and ${item.problems.length - 1} more)` : ""}</span></p>
      : item.stats?.lastError && item.stats.failed ? <p className="mt-1 text-xs text-danger">Last failure: {item.stats.lastError}</p> : null}
  </>;
}

function RunFigures({ item }: { item: Row }) {
  const s = item.stats;
  if (!s?.runs && !s?.waiting) return <span className="text-muted-foreground">No runs{s?.lastRunAt ? ` · last ${when(s.lastRunAt)}` : ""}</span>;
  return <span className="flex flex-wrap items-center gap-1.5"><span>{s.runs} run{s.runs === 1 ? "" : "s"}</span>{s.failed > 0 && <Badge variant="danger">{s.failed} failed</Badge>}{s.waiting > 0 && <Badge variant="warning">{s.waiting} waiting</Badge>}<span className="w-full text-muted-foreground">Last {when(s.lastRunAt)}</span></span>;
}

function RowMenu({ item, folders, onOpen, onMove, onArchive }: { item: Workflow; folders: FolderRow[]; onOpen: () => void; onMove: (folderId: string | null) => void; onArchive: () => void }) {
  const [open, setOpen] = React.useState(false);
  return <div className="relative flex justify-end">
    <Button size="icon" variant="ghost" aria-label={`More for ${item.name}`} aria-expanded={open} onClick={() => setOpen((value) => !value)}><MoreHorizontal className="size-4" /></Button>
    {open && <div className="absolute right-0 top-9 z-30 min-w-[190px] border border-border bg-surface p-1 shadow-lg" onMouseLeave={() => setOpen(false)}>
      <button type="button" className="flex w-full px-2 py-2 text-left text-xs hover:bg-surface-2" onClick={onOpen}>Open</button>
      {folders.length > 0 && <div className="my-1 border-t border-border pt-1"><p className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Move to folder</p>{folders.filter((folder) => folder.id !== item.folderId).map((folder) => <button key={folder.id} type="button" className="flex w-full items-center gap-2 px-2 py-1.5 text-left text-xs hover:bg-surface-2" onClick={() => { setOpen(false); onMove(folder.id); }}><Folder className="size-3.5" />{folder.name}</button>)}{item.folderId && <button type="button" className="flex w-full px-2 py-1.5 text-left text-xs hover:bg-surface-2" onClick={() => { setOpen(false); onMove(null); }}>No folder</button>}</div>}
      <button type="button" className="flex w-full items-center gap-2 px-2 py-2 text-left text-xs text-danger hover:bg-danger/5" onClick={() => { setOpen(false); onArchive(); }}><Trash2 className="size-3.5" />Archive</button>
    </div>}
  </div>;
}
