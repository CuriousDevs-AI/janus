"use client";

import { useMemo, useState } from "react";
import {
  FileText, Plus, Pencil, Trash2, Eye, Copy, Archive, RotateCcw,
  Mail, MessageSquare, Camera, AlertTriangle, Search, RefreshCw,
  Send, Clock, XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { MessageTemplate, TemplateSummary, TemplateChannel } from "@/lib/api/types";
import { PageHeader } from "@/components/shared/page-header";
import { SearchInput } from "@/components/shared/search-input";
import { EmptyState } from "@/components/shared/empty-state";
import { formatRelativeTime } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { MetricCard } from "@/components/shared/metric-card";
import { STATUS_CONFIG } from "@/components/templates/constants";
import { WhatsAppPreview } from "@/components/templates/whatsapp-preview";
import { EmailPreview } from "@/components/templates/email-preview";
import { TemplateTrackingStats } from "@/components/crm/email-tracking";
import { TemplateEditorDialog } from "@/components/templates/template-editor-dialog";
import { useTemplateChannels } from "@/components/templates/use-channels";

const CHANNEL_ICONS: Record<TemplateChannel, typeof Mail> = {
  email: Mail,
  whatsapp: MessageSquare,
  instagram: Camera,
};

function ChannelIcon({ channel }: { channel: TemplateChannel }) {
  const Icon = CHANNEL_ICONS[channel];
  return <Icon className="size-3.5" />;
}

export default function TemplatesPage() {
  const session = useSession();
  const canWrite = can(session, "templates:manage");
  const templates = useApi<MessageTemplate[]>("/templates?include_archived=true");
  const stats = useApi<TemplateSummary>("/templates/summary");
  const [query, setQuery] = useState("");
  const [channelTab, setChannelTab] = useState<"all" | TemplateChannel>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [preview, setPreview] = useState<MessageTemplate | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingTemplate, setEditingTemplate] = useState<MessageTemplate | undefined>();
  const [confirmDelete, setConfirmDelete] = useState<MessageTemplate | null>(null);
  const [busy, setBusy] = useState(false);

  const allTemplates = templates.data ?? [];
  const summary = stats.data;

  const filtered = useMemo(() => {
    let list = allTemplates;
    if (channelTab !== "all") list = list.filter((t) => t.channel === channelTab);
    if (statusFilter !== "all") list = list.filter((t) => t.status === statusFilter);
    if (query) {
      const q = query.toLowerCase();
      list = list.filter(
        (t) =>
          t.name.toLowerCase().includes(q) ||
          t.description.toLowerCase().includes(q) ||
          t.subject.toLowerCase().includes(q) ||
          (t.category ?? "").toLowerCase().includes(q),
      );
    }
    return list;
  }, [allTemplates, channelTab, statusFilter, query]);

  // Instagram's tab shows once its plugin can be connected (or when Instagram templates exist).
  const channels = useTemplateChannels([...new Set(allTemplates.map((t) => t.channel))]);
  const channelWords = channels.map((c) => c.label).join(", ").replace(/, ([^,]*)$/, " and $1");

  const channelCounts = useMemo(() => {
    const counts: Record<string, number> = { all: allTemplates.length };
    for (const t of allTemplates) counts[t.channel] = (counts[t.channel] ?? 0) + 1;
    return counts;
  }, [allTemplates]);

  function reload() {
    templates.reload();
    stats.reload();
  }

  function openCreate() {
    setEditingTemplate(undefined);
    setEditorOpen(true);
  }

  function openEdit(t: MessageTemplate) {
    setEditingTemplate(t);
    setEditorOpen(true);
  }

  async function duplicate(t: MessageTemplate) {
    setBusy(true);
    try {
      await api(`/templates/${t.id}/duplicate`, { method: "POST" });
      toast.success(`Duplicated "${t.name}"`);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function archive(t: MessageTemplate) {
    setBusy(true);
    try {
      await api(`/templates/${t.id}/archive`, { method: "POST" });
      toast.success(`Archived "${t.name}"`);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function restore(t: MessageTemplate) {
    setBusy(true);
    try {
      await api(`/templates/${t.id}/restore`, { method: "POST" });
      toast.success(`Restored "${t.name}"`);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!confirmDelete) return;
    setBusy(true);
    try {
      await api(`/templates/${confirmDelete.id}`, { method: "DELETE" });
      toast.success(`Deleted "${confirmDelete.name}"`);
      setConfirmDelete(null);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function submitToMeta(t: MessageTemplate) {
    setBusy(true);
    try {
      await api(`/channels/templates/${t.id}/submit`, { method: "POST" });
      toast.success(`"${t.name}" submitted to Meta for approval`);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function syncFromMeta() {
    setBusy(true);
    try {
      const result = await api("/channels/templates/sync", { method: "POST" });
      toast.success(`Synced templates from Meta (${(result as { updated: number }).updated} updated)`);
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Templates"
        description={`Message templates for ${channelWords}`}
        actions={
          canWrite ? (
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={syncFromMeta} disabled={busy}>
                <RefreshCw className="size-3.5" /> Sync from Meta
              </Button>
              <Button size="sm" onClick={openCreate}>
                <Plus className="size-3.5" /> Create Template
              </Button>
            </div>
          ) : undefined
        }
      />

      {/* Stats bar */}
      {summary && (
        <div className="grid grid-cols-2 gap-3 px-6 pb-4 sm:grid-cols-3 lg:grid-cols-6">
          <MetricCard label="Total" value={String(summary.total)} />
          <MetricCard label="Active" value={String(summary.active)} />
          <MetricCard label="Draft" value={String(summary.draft)} />
          <MetricCard label="Pending Approval" value={String(summary.pendingApproval)} />
          <MetricCard label="Rejected" value={String(summary.rejected)} />
          <MetricCard label="Archived" value={String(summary.archived)} />
        </div>
      )}

      {/* Channel tabs + filters */}
      <div className="flex flex-wrap items-center gap-3 px-6 pb-4">
        <div className="flex gap-1 rounded-lg border border-border bg-surface p-0.5">
          {[
            { key: "all" as const, label: "All", icon: FileText },
            ...channels.map((c) => ({ key: c.value as TemplateChannel, label: c.label, icon: CHANNEL_ICONS[c.value] })),
          ].map(({ key, label, icon: Icon }) => (
            <button
              key={key}
              onClick={() => setChannelTab(key)}
              className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                channelTab === key
                  ? "bg-accent text-white"
                  : "text-muted-foreground hover:bg-surface-2 hover:text-foreground"
              }`}
            >
              <Icon className="size-3" />
              {label}
              <span className={`text-[10px] tabular-nums ${channelTab === key ? "text-white/70" : "text-muted-foreground"}`}>
                {channelCounts[key] ?? 0}
              </span>
            </button>
          ))}
        </div>

        <SearchInput value={query} onChange={setQuery} placeholder="Search templates..." className="max-w-xs" />

        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="h-8 rounded-md border border-border bg-surface px-2 text-xs"
        >
          <option value="all">All statuses</option>
          <option value="draft">Draft</option>
          <option value="active">Active</option>
          <option value="approved">Approved</option>
          <option value="pending_review">Pending Review</option>
          <option value="rejected">Rejected</option>
          <option value="archived">Archived</option>
        </select>
      </div>

      {/* Template table */}
      <div className="flex-1 overflow-auto px-6 pb-6">
        {filtered.length === 0 ? (
          <EmptyState
            icon={FileText}
            title={allTemplates.length === 0 ? "No templates yet" : "No templates match your filters"}
            description={
              allTemplates.length === 0
                ? `Create message templates for ${channelWords}`
                : "Try adjusting your search or filters"
            }
            action={
              allTemplates.length === 0 && canWrite ? (
                <Button size="sm" onClick={openCreate}>
                  <Plus className="size-3.5 mr-1" /> Create Template
                </Button>
              ) : undefined
            }
          />
        ) : (
          <>
          {/* On a phone, one card per template: channel, name, status and category. */}
          <ul className="divide-y divide-border sm:hidden" aria-label="Templates">
            {filtered.map((t) => {
              const sc = STATUS_CONFIG[t.status] ?? STATUS_CONFIG.draft;
              return <li key={t.id}>
                <button type="button" onClick={() => setPreview(t)} className="flex w-full items-start gap-3 py-3 text-left">
                  <span className="mt-0.5 shrink-0"><ChannelIcon channel={t.channel} /></span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{t.name}</span>
                    {t.description && <span className="block truncate text-xs text-muted-foreground">{t.description}</span>}
                    <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
                      <span className="inline-flex items-center gap-1"><span className={`size-1.5 rounded-full ${sc.color}`} />{sc.label}</span>
                      {t.category && <span>{t.category}</span>}
                      <span>{t.language}</span>
                      <span>{formatRelativeTime(t.updatedAt)}</span>
                    </span>
                  </span>
                </button>
              </li>;
            })}
          </ul>
          <Table className="hidden sm:table">
            <TableHeader>
              <TableRow>
                <TableHead className="w-10">Channel</TableHead>
                <TableHead>Name</TableHead>
                <TableHead>Category</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Language</TableHead>
                <TableHead>Uses</TableHead>
                <TableHead>Modified</TableHead>
                {canWrite && <TableHead className="w-10" />}
              </TableRow>
            </TableHeader>
            <TableBody>
              {filtered.map((t) => {
                const sc = STATUS_CONFIG[t.status] ?? STATUS_CONFIG.draft;
                return (
                  <TableRow key={t.id} className="cursor-pointer" onClick={() => setPreview(t)}>
                    <TableCell>
                      <div className="flex items-center justify-center">
                        <ChannelIcon channel={t.channel} />
                      </div>
                    </TableCell>
                    <TableCell>
                      <div>
                        <p className="font-medium text-sm">{t.name}</p>
                        {t.description && (
                          <p className="text-xs text-muted-foreground truncate max-w-[300px]">{t.description}</p>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      {t.category && <Badge variant="neutral">{t.category}</Badge>}
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1.5">
                        <span className={`size-1.5 rounded-full ${sc.color}`} />
                        <span className="text-xs">{sc.label}</span>
                      </div>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">{t.language}</TableCell>
                    <TableCell className="text-xs tabular-nums text-muted-foreground">{t.usageCount}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">{formatRelativeTime(t.updatedAt)}</TableCell>
                    {canWrite && (
                      <TableCell onClick={(e) => e.stopPropagation()}>
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <Button variant="ghost" size="sm" className="size-7 p-0">
                              <span className="text-sm">...</span>
                            </Button>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="end">
                            <DropdownMenuItem onClick={() => setPreview(t)}>
                              <Eye className="mr-2 size-3.5" /> Preview
                            </DropdownMenuItem>
                            <DropdownMenuItem onClick={() => openEdit(t)}>
                              <Pencil className="mr-2 size-3.5" /> Edit
                            </DropdownMenuItem>
                            <DropdownMenuItem onClick={() => duplicate(t)}>
                              <Copy className="mr-2 size-3.5" /> Duplicate
                            </DropdownMenuItem>
                            {t.channel === "whatsapp" && (t.status === "draft" || t.status === "rejected") && (
                              <DropdownMenuItem onClick={() => submitToMeta(t)}>
                                <Send className="mr-2 size-3.5" /> Submit to Meta
                              </DropdownMenuItem>
                            )}
                            <DropdownMenuSeparator />
                            {t.status === "archived" ? (
                              <DropdownMenuItem onClick={() => restore(t)}>
                                <RotateCcw className="mr-2 size-3.5" /> Restore
                              </DropdownMenuItem>
                            ) : (
                              <DropdownMenuItem onClick={() => archive(t)}>
                                <Archive className="mr-2 size-3.5" /> Archive
                              </DropdownMenuItem>
                            )}
                            <DropdownMenuItem className="text-danger" onClick={() => setConfirmDelete(t)}>
                              <Trash2 className="mr-2 size-3.5" /> Delete
                            </DropdownMenuItem>
                          </DropdownMenuContent>
                        </DropdownMenu>
                      </TableCell>
                    )}
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
          </>
        )}
      </div>

      {/* Preview dialog */}
      <Dialog open={preview !== null} onOpenChange={(v) => { if (!v) setPreview(null); }}>
        <DialogContent className="sm:max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {preview && <ChannelIcon channel={preview.channel} />}
              {preview?.name}
            </DialogTitle>
            <DialogDescription>
              {preview && (
                <span className="flex items-center gap-2 text-xs">
                  <Badge variant="neutral">{preview.channel}</Badge>
                  {preview.category && <Badge variant="neutral">{preview.category}</Badge>}
                  <span className={`flex items-center gap-1`}>
                    <span className={`size-1.5 rounded-full ${STATUS_CONFIG[preview.status]?.color ?? "bg-muted-foreground"}`} />
                    {STATUS_CONFIG[preview.status]?.label ?? preview.status}
                  </span>
                  <span>v{preview.version}</span>
                  <span>Used {preview.usageCount} times</span>
                  {preview.channel === "email" && <TemplateTrackingStats templateId={preview.id} />}
                </span>
              )}
            </DialogDescription>
          </DialogHeader>
          {preview && (
            <div className="space-y-4">
              {preview.description && (
                <p className="text-sm text-muted-foreground">{preview.description}</p>
              )}

              {/* WhatsApp preview */}
              {preview.channel === "whatsapp" && preview.components && (
                <div>
                  <WhatsAppPreview components={preview.components} />
                  {/* Approval status */}
                  <div className="mt-4 rounded-lg border border-border bg-surface-2 p-3 space-y-2">
                    <p className="text-xs font-medium">WhatsApp Approval Status</p>
                    {preview.providerTemplateId ? (
                      <>
                        <p className="text-xs text-muted-foreground">
                          Meta Template ID: <span className="font-mono">{preview.providerTemplateId}</span>
                        </p>
                        <div className="flex items-center gap-2">
                          <span className="text-xs text-muted-foreground">Provider Status:</span>
                          <Badge variant={
                            preview.providerStatus === "APPROVED" ? "success" :
                            preview.providerStatus === "REJECTED" ? "danger" :
                            preview.providerStatus === "PAUSED" ? "warning" :
                            "neutral"
                          }>
                            {preview.providerStatus ?? "Unknown"}
                          </Badge>
                        </div>
                        {preview.qualityRating && (
                          <p className="text-xs text-muted-foreground">
                            Quality: <Badge variant="neutral">{preview.qualityRating}</Badge>
                          </p>
                        )}
                        {preview.rejectionReason && (
                          <div className="flex items-start gap-1.5 mt-1 rounded-md bg-danger/10 p-2">
                            <XCircle className="size-3 text-danger mt-0.5 shrink-0" />
                            <p className="text-xs text-danger">{preview.rejectionReason}</p>
                          </div>
                        )}
                        {preview.status === "approved" && (
                          <p className="text-xs text-muted-foreground">
                            <Clock className="inline size-3 mr-1" />
                            Edit allowance: 1 edit per 24 hours, 10 per 30 days
                          </p>
                        )}
                      </>
                    ) : (
                      <div className="space-y-2">
                        <p className="text-xs text-muted-foreground">
                          This template has not been submitted to Meta yet.
                        </p>
                        {canWrite && (preview.status === "draft" || preview.status === "rejected") && (
                          <Button size="sm" variant="outline" onClick={() => { setPreview(null); submitToMeta(preview); }}>
                            <Send className="size-3 mr-1" /> Submit to Meta
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Email preview */}
              {preview.channel === "email" && (
                <EmailPreview
                  subject={preview.subject}
                  preheader={preview.preheader}
                  bodyHtml={preview.bodyHtml}
                  senderName={preview.senderName}
                  senderEmail={preview.senderEmail}
                />
              )}

              {/* Instagram preview */}
              {preview.channel === "instagram" && (
                <div className="mx-auto w-[320px] rounded-lg border border-border bg-white dark:bg-surface overflow-hidden">
                  <div className="border-b border-border px-3 py-2 flex items-center gap-2">
                    <div className="size-7 rounded-full bg-gradient-to-br from-purple-500 via-pink-500 to-orange-400" />
                    <span className="text-xs font-medium">your_business</span>
                  </div>
                  <div className="p-3">
                    <div className="ml-0 mr-12 rounded-2xl bg-surface-2 px-3 py-2">
                      <p className="whitespace-pre-wrap text-[13px] leading-5 text-foreground">
                        {preview.bodyHtml || "No content"}
                      </p>
                    </div>
                    <p className="mt-1 text-[10px] text-muted-foreground">Just now</p>
                  </div>
                </div>
              )}

              {/* Tags */}
              {preview.tags.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {preview.tags.map((tag) => (
                    <Badge key={tag} variant="neutral">{tag}</Badge>
                  ))}
                </div>
              )}
            </div>
          )}
          <DialogFooter>
            {canWrite && preview && (
              <Button variant="outline" size="sm" onClick={() => { setPreview(null); openEdit(preview); }}>
                <Pencil className="mr-1 size-3" /> Edit
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => setPreview(null)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete confirmation */}
      <Dialog open={confirmDelete !== null} onOpenChange={(v) => { if (!v) setConfirmDelete(null); }}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Delete Template</DialogTitle>
            <DialogDescription>
              Are you sure you want to delete &quot;{confirmDelete?.name}&quot;? This action cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setConfirmDelete(null)}>Cancel</Button>
            <Button variant="destructive" size="sm" onClick={remove} disabled={busy}>
              {busy ? "Deleting..." : "Delete"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Template editor */}
      <TemplateEditorDialog
        key={`${editingTemplate?.id ?? "new"}-${editorOpen}`}
        open={editorOpen}
        template={editingTemplate}
        channels={channels}
        onClose={() => { setEditorOpen(false); setEditingTemplate(undefined); }}
        onSaved={reload}
      />
    </div>
  );
}
