"use client";

import { use, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Building2, ChevronRight,
  Pencil, Plus, Trash2, UserMinus, Users, Shield, ShieldCheck, Eye,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { sessionChanged } from "@/components/auth/session-provider";
import type { CrmWorkspace, CrmMember } from "@/lib/api/types";
import type { AnalyticsPipeline, AnalyticsSummary } from "@/lib/api/analytics-types";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { PipelineStagesDialog } from "@/components/crm/pipeline-stages-dialog";
import { cn, formatCurrencyINR, formatDateTime, formatRelativeTime } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { MetricCard } from "@/components/shared/metric-card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useFieldAccess } from "@/lib/crm/field-access";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogDescription,
  DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

interface Person { user_id: string; name: string; status?: string }

export default function CrmDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const crm = useApi<CrmWorkspace>(`/crm-workspaces/${id}`);
  const members = useApi<CrmMember[]>(`/crm-workspaces/${id}/members`);
  // Changing a workspace is for people who manage settings; the server checks the same.
  const canManage = can(useSession(), "settings:manage");
  const team = useApi<Person[]>(canManage ? "/members/directory" : null);
  const stats = useApi<AnalyticsSummary>(`/crm/analytics/summary?crm_id=${id}&cmp=none`);
  const pipeline = useApi<AnalyticsPipeline>(`/crm/analytics/pipeline?crm_id=${id}`);
  // A role that hides deal value gets counts only; the server sends no money.
  const valueHidden = useFieldAccess().hidden("amount");

  const [editingGeneral, setEditingGeneral] = useState(false);
  const [editingStages, setEditingStages] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [addingMember, setAddingMember] = useState(false);
  const [removingMember, setRemovingMember] = useState<CrmMember | null>(null);
  const [busy, setBusy] = useState(false);

  const ws = crm.data;

  async function patchCrm(body: Record<string, unknown>) {
    setBusy(true);
    try {
      await api(`/crm-workspaces/${id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast.success("Updated");
      crm.reload();
      window.dispatchEvent(new Event(sessionChanged));
      return true;
    } catch (e) { toast.error(message(e)); return false; } finally { setBusy(false); }
  }

  async function archiveCrm() {
    setBusy(true);
    try {
      await api(`/crm-workspaces/${id}/archive`, { method: "POST" });
      toast.success("CRM archived");
      setArchiving(false);
      window.dispatchEvent(new Event(sessionChanged));
      router.push("/crm?workspace=crm-sales");
    } catch (e) { toast.error(message(e)); } finally { setBusy(false); }
  }

  async function addMember(userId: string, role: string) {
    setBusy(true);
    try {
      await api(`/crm-workspaces/${id}/members`, { method: "POST", body: JSON.stringify({ userId, role }) });
      toast.success("Member added");
      setAddingMember(false);
      members.reload();
      crm.reload();
    } catch (e) { toast.error(message(e)); } finally { setBusy(false); }
  }

  async function removeMember(memberId: string) {
    setBusy(true);
    try {
      await api(`/crm-workspaces/${id}/members/${memberId}`, { method: "DELETE" });
      toast.success("Removed");
      setRemovingMember(null);
      members.reload();
      crm.reload();
    } catch (e) { toast.error(message(e)); } finally { setBusy(false); }
  }

  if (crm.error) {
    return (
      <div className="px-4 py-12 text-center">
        <Building2 className="mx-auto size-10 text-muted-foreground/30" />
        <p className="mt-3 text-sm text-danger">{crm.error}</p>
        <Button asChild size="sm" variant="secondary" className="mt-4">
          <Link href="/crm?workspace=crm-sales">Back</Link>
        </Button>
      </div>
    );
  }
  if (!ws) return (
    <div className="mx-auto flex max-w-[1200px] flex-col gap-4 px-6 py-6">
      <div className="h-3 w-32 animate-pulse rounded bg-surface-2" />
      <div className="flex items-center gap-2.5">
        <div className="size-9 animate-pulse rounded-lg bg-surface-2" />
        <div className="space-y-1.5"><div className="h-5 w-40 animate-pulse rounded bg-surface-2" /><div className="h-3 w-56 animate-pulse rounded bg-surface-2" /></div>
      </div>
      <div className="grid grid-cols-4 gap-2">
        {Array.from({ length: 4 }).map((_, i) => <div key={i} className="h-16 animate-pulse rounded-lg border border-border bg-surface-2" />)}
      </div>
      <div className="grid gap-3 lg:grid-cols-[1.4fr_1fr]">
        <div className="h-40 animate-pulse rounded-lg border border-border bg-surface-2" />
        <div className="h-40 animate-pulse rounded-lg border border-border bg-surface-2" />
      </div>
    </div>
  );

  const ml = members.data ?? [];
  const existing = new Set(ml.map((m) => m.userId));
  const available = (team.data ?? []).filter((t) => !existing.has(String(t.user_id)) && (t.status ?? "active") === "active");
  const s = stats.data;
  const open = new Map((pipeline.data?.stages ?? []).map((line) => [line.stage, line]));
  const openStages = ws.pipelineStages.filter((st) => String(st.key) !== ws.winStage && String(st.key) !== "lost");
  const maxOpen = Math.max(1, ...openStages.map((st) => open.get(String(st.key))?.deals ?? 0));
  const q = `crm=${id}&workspace=crm-sales`;

  return (
    <div className="mx-auto flex max-w-[1200px] flex-col gap-4 px-6 py-6">
      {/* Breadcrumb */}
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Link href="/crm?workspace=crm-sales" className="hover:text-foreground transition-colors">Pipelines</Link>
        <ChevronRight className="size-3" />
        <span className="text-foreground">{ws.name}</span>
      </div>

      {/* Header */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex size-9 items-center justify-center rounded-lg bg-accent/10">
            <Building2 className="size-4.5 text-accent" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-semibold">{ws.name}</h1>
              {ws.isDefault && <Badge variant="accent" className="text-[9px]">Default</Badge>}
            </div>
            <p className="text-[11px] text-muted-foreground">{ws.description || ws.slug}</p>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <Button size="sm" className="h-7 text-xs" asChild>
            <Link href={`/leads?crm=${id}&new=1&workspace=crm-sales`}><Plus className="size-3" /> New Lead</Link>
          </Button>
          <Button size="sm" variant="secondary" className="h-7 text-xs" asChild>
            <Link href={`/leads?${q}`}>Leads</Link>
          </Button>
          <Button size="sm" variant="secondary" className="h-7 text-xs" asChild>
            <Link href={`/deals?${q}`}>Deals</Link>
          </Button>
          {canManage && (
            <Button size="sm" variant="ghost" className="size-7 p-0" title="Edit" aria-label="Edit pipeline" onClick={() => setEditingGeneral(true)}>
              <Pencil className="size-3.5" />
            </Button>
          )}
          {canManage && !ws.isDefault && (
            <>
              <Button size="sm" variant="ghost" className="size-7 p-0" title="Archive" onClick={() => setArchiving(true)}>
                <Trash2 className="size-3.5 text-danger" />
              </Button>
            </>
          )}
        </div>
      </div>

      {/* Stats */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <MetricCard label="Leads" value={String(ws.leadCount ?? 0)}
          delta={s ? `+${s.current.leadsIn} this month` : undefined}
          trend={s && s.current.leadsIn > 0 ? "up" : undefined} />
        <MetricCard label="Open deals" value={String(s?.now.openDeals ?? ws.dealCount ?? 0)}
          delta={s ? (valueHidden ? "Value hidden for your role" : `${formatCurrencyINR(Number(s.now.openValue))} pipeline`) : undefined} />
        <MetricCard label="Won this month" value={String(s?.current.dealsWon ?? 0)}
          delta={s ? (valueHidden ? "Value hidden for your role" : formatCurrencyINR(Number(s.current.wonValue))) : undefined} trend={s && s.current.dealsWon > 0 ? "up" : undefined} />
        <MetricCard label="Win rate this month" value={s?.current.winRate != null ? `${s.current.winRate}%` : "—"}
          delta={s?.current.cycleMedianDays != null ? `${Math.round(s.current.cycleMedianDays)}d median cycle` : undefined} />
      </div>

      {/* Pipeline + Members */}
      <div className="grid gap-3 lg:grid-cols-[1.4fr_1fr]">
        {/* Pipeline */}
        <section className="rounded-lg border border-border bg-surface">
          <div className="flex items-center justify-between px-4 py-2.5 border-b border-border">
            <div>
              <h2 className="text-xs font-semibold">Pipeline</h2>
              <p className="mt-0.5 text-[10px] text-muted-foreground">Open deals by stage, as you can see them</p>
            </div>
            {canManage && (
              <Button size="sm" variant="ghost" className="h-6 px-1.5 text-[11px]" onClick={() => setEditingStages(true)}>
                <Pencil className="size-3" /> Edit stages
              </Button>
            )}
          </div>
          {/* Stage flow chips */}
          <div className="flex items-center gap-1 overflow-x-auto px-4 py-3">
            {ws.pipelineStages.map((stage, i) => {
              const key = String(stage.key);
              const closing = key === ws.winStage || key === "lost";
              return (
                <div key={key} className="flex items-center gap-1">
                  <div className="flex flex-col items-center">
                    <div className={cn("flex items-center justify-center rounded-md px-2 py-1 text-xs font-bold text-white min-w-[32px]", String(stage.color))}>
                      {closing ? (key === "lost" ? "✕" : "✓") : open.get(key)?.deals ?? 0}
                    </div>
                    <p className="mt-1 max-w-[56px] text-center text-[9px] leading-tight text-muted-foreground truncate">{String(stage.label)}</p>
                  </div>
                  {i < ws.pipelineStages.length - 1 && <div className="h-px w-2.5 bg-border mt-[-10px]" />}
                </div>
              );
            })}
          </div>
          {/* Open deals per stage */}
          {(pipeline.data?.stages.length ?? 0) > 0 && (
            <div className="space-y-1 px-4 pb-3">
              {openStages.filter((st) => (open.get(String(st.key))?.deals ?? 0) > 0).map((st) => {
                const line = open.get(String(st.key))!;
                return (
                  <Link key={String(st.key)} href={`/deals?${q}&stage=${encodeURIComponent(String(st.key))}`} className="flex items-center gap-2 hover:bg-surface-2/50">
                    <span className="w-20 text-right text-[10px] text-muted-foreground truncate">{String(st.label)}</span>
                    <div className="flex-1 h-4 rounded-sm bg-surface-2 overflow-hidden">
                      <div
                        className={cn("h-full rounded-sm", String(st.color) || "bg-accent")}
                        style={{ width: `${(line.deals / maxOpen) * 100}%`, minWidth: "3px" }}
                      />
                    </div>
                    <span className="w-6 text-right text-[11px] font-medium tabular-nums">{line.deals}</span>
                    {!valueHidden && <span className="w-16 text-right text-[9px] text-muted-foreground tabular-nums">{formatCurrencyINR(Number(line.value))}</span>}
                  </Link>
                );
              })}
            </div>
          )}
          {pipeline.data && pipeline.data.stages.length === 0 && (
            <p className="px-4 pb-3 text-[11px] text-muted-foreground">No open deals in this pipeline.</p>
          )}
        </section>

        {/* Access & Permissions */}
        <section className="rounded-lg border border-border bg-surface">
          <div className="flex items-center justify-between px-4 py-3 border-b border-border">
            <div>
              <h2 className="text-xs font-semibold flex items-center gap-1.5">
                <Shield className="size-3.5 text-accent" />
                Access &amp; Permissions
              </h2>
              <p className="mt-0.5 text-[10px] text-muted-foreground">
                {ml.length === 0 ? `Open to everyone with CRM access${crm.data?.membersOpen ? ` (${crm.data.memberCount} ${crm.data.memberCount === 1 ? "person" : "people"})` : ""}` : `${ml.length} member${ml.length > 1 ? "s" : ""} with restricted access`}
              </p>
            </div>
            {canManage && (
              <Button size="sm" variant="outline" className="h-7 text-[11px] gap-1" onClick={() => setAddingMember(true)}>
                <Plus className="size-3" /> Add
              </Button>
            )}
          </div>

          {/* Role comparison */}
          <div className="grid grid-cols-2 border-b border-border">
            <div className="px-4 py-3 border-r border-border">
              <div className="flex items-center gap-2 mb-2">
                <div className="flex size-6 items-center justify-center rounded-md bg-accent/10">
                  <ShieldCheck className="size-3.5 text-accent" />
                </div>
                <div>
                  <p className="text-[11px] font-semibold">Manager</p>
                  <p className="text-[9px] text-muted-foreground">Full control</p>
                </div>
              </div>
              <div className="space-y-1">
                {["All leads & deals", "Create, edit, delete", "Assign to others", "Import & export", "Manage members"].map((p) => (
                  <div key={p} className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
                    <span className="size-1 rounded-full bg-accent shrink-0" />
                    {p}
                  </div>
                ))}
              </div>
            </div>
            <div className="px-4 py-3">
              <div className="flex items-center gap-2 mb-2">
                <div className="flex size-6 items-center justify-center rounded-md bg-surface-2">
                  <Eye className="size-3.5 text-muted-foreground" />
                </div>
                <div>
                  <p className="text-[11px] font-semibold">Member</p>
                  <p className="text-[9px] text-muted-foreground">Own records</p>
                </div>
              </div>
              <div className="space-y-1">
                {["Own leads & deals", "Create & edit own", "Log activities", "View reports", "No delete or assign"].map((p) => (
                  <div key={p} className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
                    <span className="size-1 rounded-full bg-border-strong shrink-0" />
                    {p}
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Member list */}
          {ml.length === 0 ? (
            <div className="px-4 py-8 text-center">
              <div className="mx-auto flex size-10 items-center justify-center rounded-lg bg-surface-2">
                <Users className="size-5 text-muted-foreground/40" />
              </div>
              <p className="mt-3 text-xs font-medium">No restrictions</p>
              <p className="mt-1 max-w-[260px] mx-auto text-[10px] leading-relaxed text-muted-foreground">
                Everyone with CRM access can use this pipeline{crm.data?.membersOpen ? ` (${crm.data.memberCount} ${crm.data.memberCount === 1 ? "person" : "people"} today)` : ""}. Add members to restrict it to specific people.
              </p>
              {canManage && (
                <Button size="sm" variant="outline" className="mt-3 h-7 text-[11px] gap-1" onClick={() => setAddingMember(true)}>
                  <Plus className="size-3" /> Restrict access
                </Button>
              )}
            </div>
          ) : (
            <div>
              <div className="px-4 py-2 border-b border-border">
                <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Members</p>
              </div>
              <div className="divide-y divide-border">
                {ml.map((m) => (
                  <div key={m.id} className="flex items-center gap-3 px-4 py-3 group hover:bg-surface-2/50 transition-colors">
                    <div className={cn(
                      "flex size-8 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold",
                      m.role === "manager" ? "bg-accent/10 text-accent" : "bg-surface-3 text-muted-foreground",
                    )}>
                      {(m.memberName || "?")[0].toUpperCase()}
                    </div>
                    <div className="min-w-0 flex-1">
                      <p className="text-[13px] font-medium leading-tight truncate">{m.memberName || `#${m.membershipId}`}</p>
                      <p className="mt-0.5 text-[10px] text-muted-foreground">
                        {m.role === "manager"
                          ? "Can view all data, assign leads, and manage this pipeline"
                          : "Can view and edit their own leads and deals"}
                      </p>
                    </div>
                    {canManage ? (<>
                    <Select value={m.role} onValueChange={async (role) => {
                      setBusy(true);
                      try {
                        await api(`/crm-workspaces/${id}/members/${m.id}`, { method: "PATCH", body: JSON.stringify({ role }) });
                        toast.success(`${m.memberName ?? "Member"} is now ${role}`);
                        members.reload();
                      } catch (e) { toast.error(message(e)); } finally { setBusy(false); }
                    }}>
                      <SelectTrigger className={cn(
                        "w-[106px] h-7 text-[11px] font-medium",
                        m.role === "manager" ? "border-accent/30 text-accent" : "",
                      )}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="member">
                          <span className="flex items-center gap-1.5"><Eye className="size-3" /> Member</span>
                        </SelectItem>
                        <SelectItem value="manager">
                          <span className="flex items-center gap-1.5"><ShieldCheck className="size-3" /> Manager</span>
                        </SelectItem>
                      </SelectContent>
                    </Select>
                    <Button variant="ghost" size="sm" className="size-7 shrink-0 p-0 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 focus-visible:opacity-100 transition-opacity" title="Remove access" aria-label={`Remove ${m.memberName ?? "member"}`} onClick={() => setRemovingMember(m)}>
                      <UserMinus className="size-3.5 text-danger" />
                    </Button>
                    </>) : (
                      <Badge variant="outline" className="text-[10px] capitalize">{m.role}</Badge>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="border-t border-border bg-surface-2/30 px-4 py-2.5 flex items-start gap-2">
            <Shield className="size-3 mt-0.5 shrink-0 text-muted-foreground/50" />
            <p className="text-[10px] leading-relaxed text-muted-foreground">
              When members are added, <strong className="text-foreground/70">only they</strong> can access this pipeline&rsquo;s leads and deals. Without members, the pipeline is open to everyone with CRM permission.
            </p>
          </div>
        </section>
      </div>

      <LeadAssignmentSection workspace={ws} busy={busy} canManage={canManage} onSave={patchCrm} />

      {/* Details */}
      <section className="rounded-lg border border-border bg-surface">
        <div className="px-4 py-2.5 border-b border-border">
          <h2 className="text-xs font-semibold">Details</h2>
        </div>
        <div className="grid grid-cols-2 gap-px bg-border sm:grid-cols-3 lg:grid-cols-4">
          <InfoCell label="Slug" value={ws.slug} mono />
          <InfoCell label="Status" value={ws.active ? "Active" : "Archived"} />
          <InfoCell label="Default CRM" value={ws.isDefault ? "Yes" : "No"} />
          <InfoCell label="Win stage" value={ws.winStage} />
          <InfoCell label="Created by" value={ws.createdByName || "—"} />
          <InfoCell label="Created" value={formatDateTime(ws.createdAt)} />
          <InfoCell label="Updated" value={formatRelativeTime(ws.updatedAt)} />
        </div>
      </section>

      {/* ── Dialogs ── */}

      {editingGeneral && (
        <GeneralEditDialog open onOpenChange={() => setEditingGeneral(false)} ws={ws} busy={busy}
          onSave={async (d) => { if (await patchCrm(d)) setEditingGeneral(false); }} />
      )}

      <PipelineStagesDialog crmId={id} open={editingStages} onOpenChange={setEditingStages}
        onSaved={() => { crm.reload(); pipeline.reload(); window.dispatchEvent(new Event(sessionChanged)); }} />

      <ArchiveDialog open={archiving} onOpenChange={setArchiving} crmName={ws.name}
        isDefault={ws.isDefault} leadCount={ws.leadCount ?? 0} dealCount={ws.dealCount ?? 0}
        busy={busy} onConfirm={archiveCrm} />

      <AddMemberDialog open={addingMember} onOpenChange={setAddingMember}
        available={available} loading={!team.data && !team.error} busy={busy} onAdd={addMember} />

      <Dialog open={Boolean(removingMember)} onOpenChange={() => setRemovingMember(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove member?</DialogTitle>
            <DialogDescription>Remove <strong>{removingMember?.memberName}</strong> from this pipeline.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setRemovingMember(null)}>Cancel</Button>
            <Button variant="destructive" disabled={busy} onClick={() => removingMember && removeMember(removingMember.id)}>
              {busy ? "Removing…" : "Remove"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/* ── Components ── */

function InfoCell({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="bg-surface px-4 py-2.5">
      <p className="text-[9px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className={cn("mt-0.5 text-xs", mono && "font-mono")}>{value}</p>
    </div>
  );
}

function GeneralEditDialog({ open, onOpenChange, ws, busy, onSave }: {
  open: boolean; onOpenChange: (v: boolean) => void; ws: CrmWorkspace; busy: boolean;
  onSave: (d: Record<string, unknown>) => void;
}) {
  const [name, setName] = useState(ws.name);
  const [desc, setDesc] = useState(ws.description);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit pipeline</DialogTitle>
          <DialogDescription>Update &quot;{ws.name}&quot;.</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); onSave({ name: name.trim(), description: desc.trim() }); }}>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="g-n">Name</Label>
            <Input id="g-n" value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="g-d">Description</Label>
            <Textarea id="g-d" value={desc} onChange={(e) => setDesc(e.target.value)} rows={3} placeholder="What this pipeline is for" />
          </div>
          <p className="text-[11px] text-muted-foreground">Slug: <code className="font-mono">{ws.slug}</code> (auto-generated)</p>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy || !name.trim()}>{busy ? "Saving…" : "Save"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ArchiveDialog({ open, onOpenChange, crmName, isDefault, leadCount, dealCount, busy, onConfirm }: {
  open: boolean; onOpenChange: (v: boolean) => void; crmName: string; isDefault: boolean;
  leadCount: number; dealCount: number; busy: boolean; onConfirm: () => void;
}) {
  const [typed, setTyped] = useState("");
  const ok = typed.trim().toLowerCase() === crmName.trim().toLowerCase();
  return (
    <Dialog open={open} onOpenChange={(v) => { setTyped(""); onOpenChange(v); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle className="text-danger">Archive CRM</DialogTitle>
          <DialogDescription>Archive <strong>&quot;{crmName}&quot;</strong> and hide from navigation.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="rounded-lg border border-warning/30 bg-warning/10 px-3 py-2.5 text-xs">
            <ul className="list-inside list-disc space-y-0.5 text-muted-foreground">
              <li><strong>{leadCount}</strong> lead{leadCount !== 1 && "s"}, <strong>{dealCount}</strong> deal{dealCount !== 1 && "s"} hidden</li>
              <li>Data preserved, can be restored</li>
              <li>Customers not affected</li>
            </ul>
          </div>
          <div>
            <Label htmlFor="ac" className="text-xs">Type <strong className="text-danger">{crmName}</strong> to confirm</Label>
            <Input id="ac" className="mt-1" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={crmName} autoComplete="off" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={() => { setTyped(""); onOpenChange(false); }}>Cancel</Button>
          <Button variant="destructive" disabled={busy || !ok || isDefault} onClick={onConfirm}>
            {busy ? "Archiving…" : "Archive this pipeline"}
          </Button>
        </DialogFooter>
        {isDefault && <p className="text-xs text-warning">Default CRM cannot be archived.</p>}
      </DialogContent>
    </Dialog>
  );
}

function AddMemberDialog({ open, onOpenChange, available, loading, busy, onAdd }: {
  open: boolean; onOpenChange: (v: boolean) => void; available: Person[]; loading: boolean;
  busy: boolean; onAdd: (userId: string, role: string) => void;
}) {
  const [sel, setSel] = useState("");
  const [role, setRole] = useState("member");
  const [search, setSearch] = useState("");
  const words = search.trim().toLowerCase();
  const shown = (words ? available.filter((t) => t.name.toLowerCase().includes(words)) : available).slice(0, 50);
  function close(v: boolean) { setSel(""); setRole("member"); setSearch(""); onOpenChange(v); }
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add member</DialogTitle>
          <DialogDescription>Give a person access to this pipeline.</DialogDescription>
        </DialogHeader>
        {loading ? (
          <div className="h-40 animate-pulse border border-border bg-surface-2" />
        ) : available.length === 0 ? (
          <p className="py-4 text-sm text-muted-foreground">Everyone in the company is already in this pipeline.</p>
        ) : (
          <div className="space-y-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="member-search">Person</Label>
              <Input id="member-search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by name" autoComplete="off" />
              <div role="listbox" aria-label="People" className="max-h-56 overflow-y-auto border border-border">
                {shown.length === 0 ? (
                  <p className="px-3 py-2 text-xs text-muted-foreground">No one by that name.</p>
                ) : shown.map((t) => (
                  <button key={t.user_id} type="button" role="option" aria-selected={sel === String(t.user_id)}
                    onClick={() => setSel(String(t.user_id))}
                    className={cn("block w-full px-3 py-2 text-left text-sm hover:bg-surface-2",
                      sel === String(t.user_id) && "bg-accent/10 font-medium text-accent")}>
                    {t.name}
                  </button>
                ))}
              </div>
              {!words && available.length > shown.length && (
                <p className="text-[11px] text-muted-foreground">Showing {shown.length} of {available.length}. Search to find others.</p>
              )}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label>Role in this pipeline</Label>
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="member">Member</SelectItem>
                  <SelectItem value="manager">Manager</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
        )}
        <DialogFooter>
          <Button variant="secondary" onClick={() => close(false)}>Cancel</Button>
          <Button disabled={busy || !sel} onClick={() => onAdd(sel, role)}>{busy ? "Adding…" : "Add"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Who gets a new lead from a source: the source's owner, or the next person in turn. */
function LeadAssignmentSection({
  workspace,
  busy,
  canManage,
  onSave,
}: {
  workspace: CrmWorkspace;
  busy: boolean;
  canManage: boolean;
  onSave: (body: Record<string, unknown>) => Promise<boolean>;
}) {
  const people = useApi<{ user_id: string; name: string }[]>("/members/directory");
  const [mode, setMode] = useState<"source_owner" | "round_robin">(workspace.assignmentMode ?? "source_owner");
  const [chosen, setChosen] = useState<string[]>(workspace.assignmentMembers ?? []);
  const changed =
    mode !== (workspace.assignmentMode ?? "source_owner") ||
    chosen.join(",") !== (workspace.assignmentMembers ?? []).join(",");

  function toggle(userId: string) {
    setChosen((list) => (list.includes(userId) ? list.filter((x) => x !== userId) : [...list, userId]));
  }

  return (
    <section className="rounded-lg border border-border bg-surface">
      <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
        <h2 className="text-xs font-semibold">Lead assignment</h2>
        {canManage && (
          <Button
            size="sm"
            className="h-7 text-xs"
            disabled={busy || !changed || (mode === "round_robin" && chosen.length === 0)}
            onClick={() => void onSave({ assignmentMode: mode, assignmentMembers: chosen })}
          >
            Save
          </Button>
        )}
      </div>
      <div className="space-y-3 p-4 text-xs">
        <p className="text-muted-foreground">
          Leads typed in by hand stay with the person who adds them. This decides who gets leads that arrive from
          sources (website, IndiaMART, WhatsApp, calls).
        </p>
        <div className="flex flex-wrap gap-2">
          {([
            ["source_owner", "The source's owner"],
            ["round_robin", "Round-robin, in turn"],
          ] as const).map(([value, text]) => (
            <button
              key={value}
              type="button"
              disabled={!canManage}
              onClick={() => setMode(value)}
              className={cn(
                "border px-3 py-1.5 font-medium",
                mode === value ? "border-primary bg-primary text-primary-foreground" : "border-border bg-surface-2 text-muted-foreground",
              )}
            >
              {text}
            </button>
          ))}
        </div>
        {mode === "round_robin" && (
          <div>
            <p className="mb-1.5 font-medium">Who takes turns</p>
            <div className="flex flex-wrap gap-1.5">
              {(people.data ?? []).map((person) => {
                const on = chosen.includes(String(person.user_id));
                return (
                  <button
                    key={person.user_id}
                    type="button"
                    disabled={!canManage}
                    onClick={() => toggle(String(person.user_id))}
                    aria-pressed={on}
                    className={cn("border px-2.5 py-1", on ? "border-accent bg-accent/10 text-accent" : "border-border text-muted-foreground")}
                  >
                    {person.name}
                  </button>
                );
              })}
            </div>
            {chosen.length === 0 && <p className="mt-1.5 text-warning">Choose at least one person.</p>}
          </div>
        )}
      </div>
    </section>
  );
}
