"use client";

import { useEffect, useMemo, useState } from "react";
import { can } from "@/lib/permissions";
import {
  ArrowUpDown,
  BarChart3,
  Building2,
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  FileSpreadsheet,
  Flame,
  GripVertical,
  Inbox,
  LayoutGrid,
  List,
  Loader2,
  Plus,
  RotateCcw,
  RotateCw,
  Search,
  SlidersHorizontal,
  Settings2,
  Trash2,
  UserPlus,
  Workflow,
  X,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { Lead, LeadGrade } from "@/lib/api/types";
import { GRADE_LABELS } from "@/components/crm/leads/lead-score-badge";
import { FieldLock } from "@/components/crm/field-lock";
import { useFieldAccess, type FieldKey } from "@/lib/crm/field-access";
import { useSession } from "@/components/auth/session-provider";
import { AddLeadDialog } from "@/components/crm/leads/add-lead-dialog";
import { AddToSequenceDialog } from "@/components/crm/sequences/add-to-sequence-dialog";
import { PageHeader } from "@/components/shared/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { LEAD_STAGES as stages, stageLabel as label, stageBadgeVariant } from "@/lib/crm/lead-stages";
import { sourceMeta } from "@/lib/crm/lead-sources";
import { SourceBadge } from "@/components/shared/source-badge";
import { isDue, isOverdue } from "@/components/crm/follow-up";
import { useApi } from "@/lib/api/use-api";
import { LostReasonFields } from "@/components/crm/lost-reason-fields";
import type { LostCategory } from "@/lib/crm/lost-reasons";
import { LeadDetailDrawer } from "@/components/crm/lead-detail";
import { GuidedImport } from "@/components/crm/imports/guided-import";
import { LeadsBoard } from "@/components/crm/leads-board";
import { DealForm } from "@/components/crm/deals/deal-form";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { apiPage } from "@/lib/api/client";
import { apiQuery, useUrlFilters } from "@/lib/hooks/use-url-filters";
import { ExportMenu, ListPager, useCursorPages } from "@/components/crm/list-paging";
import { useCrmLabel } from "@/components/crm/crm-picker";
import { SavedViews } from "@/components/crm/saved-views";
import { usePersistedState } from "@/lib/hooks/use-persisted-state";

import type { Row, EditForm, OptionalColumn, SortKey } from "@/components/crm/leads/types";
import { optionalColumns } from "@/components/crm/leads/types";
import { blankEditForm, leadBody } from "@/components/crm/leads/lead-helpers";
import { LeadQualityBar, LeadQualityAnalysis, type LeadSummary } from "@/components/crm/leads/leads-quality";
import { LeadsTable } from "@/components/crm/leads/leads-table";
import { formatNumber } from "@/lib/format";

const LEAD_FILTERS = {
  q: "",
  stage: "all",
  source: "all",
  owner: "all",
  followUp: "all",
  tag: "",
  notContacted: "",
  // Open leads with no call, message or move for 3 days (the Business Overview's "Needs you" line).
  quiet: "",
  grade: "all",
  sort: "newest",
  new: "",
  // Go to… opens this page with ?add=lead or ?add=import, from here or any other page.
  add: "",
};

export default function LeadsPage() {
  const session = useSession();
  const { crms, multiCrm, selectedId: crmId } = useCrmContext();
  const crmLabel = useCrmLabel();
  const crmParam = multiCrm && crmId ? `&crm_id=${crmId}` : "";
  const canWrite = can(session, "leads:write");
  // Every filter lives in the page link, so a filtered list can be shared and Back restores it.
  const { filters, setFilters, clear: clearFilters, active: filtersActive } = useUrlFilters(LEAD_FILTERS);
  const stageFilter = filters.stage;
  const sourceFilter = filters.source;
  // "mine", "none" (nobody's), a person's id (a manager looking at one person), or "all".
  const ownerFilter = filters.owner === "me" ? "mine" : filters.owner;
  const followUpFilter = filters.followUp as "all" | "has" | "overdue" | "none" | "due";
  const sortBy = filters.sort as SortKey;
  const setStageFilter = (stage: string) => setFilters({ stage });
  const setSourceFilter = (source: string) => setFilters({ source });
  const setOwnerFilter = (owner: string) => setFilters({ owner: owner === "mine" ? "me" : owner });
  const setFollowUpFilter = (followUp: string) => setFilters({ followUp });
  const setSortBy = (sort: SortKey) => setFilters({ sort });
  const [version, setVersion] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [perPage, setPerPage] = useState<25 | 50 | 100>(() => {
    try { const v = Number(localStorage.getItem("janus:leads:perPage")); return v === 50 || v === 100 ? v : 25; } catch { return 25; }
  });
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const [drawerLead, setDrawerLead] = useState<Lead | null>(null);
  const [convertingLead, setConvertingLead] = useState<Lead | null>(null);
  const [view, setViewRaw] = useState<"table" | "board" | "quality">(() => {
    try { return (localStorage.getItem("janus:leads:view") as "table" | "board" | "quality") || "table"; } catch { return "table"; }
  });
  const setView = (v: "table" | "board" | "quality") => { setViewRaw(v); try { localStorage.setItem("janus:leads:view", v); } catch {} };
  const [query, setQuery] = useState(filters.q);
  const [editing, setEditing] = useState<Row | null>(null);
  const [deleting, setDeleting] = useState<Row | null>(null);
  const [editForm, setEditForm] = useState<EditForm | null>(null);
  const [saving, setSaving] = useState(false);
  const [deletingLead, setDeletingLead] = useState(false);
  const [bulkUpdating, setBulkUpdating] = useState(false);
  const [bulkLost, setBulkLost] = useState<{ category: LostCategory | ""; note: string } | null>(null);
  const [actionError, setActionError] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [sequencing, setSequencing] = useState(false);
  const [deletingSelected, setDeletingSelected] = useState<Row[] | null>(null);
  const [visibleColumns, setVisibleColumnsRaw] = useState<Record<OptionalColumn, boolean>>(() => {
    try {
      const saved = localStorage.getItem("janus:leads:columns");
      if (saved) { const parsed = JSON.parse(saved); return { ...parsed, crm: multiCrm }; }
    } catch {}
    return { crm: multiCrm, followUp: true, email: false, company: false, source: false, owner: true, score: false, created: false };
  });
  const setVisibleColumns = (cols: Record<OptionalColumn, boolean>) => {
    setVisibleColumnsRaw(cols);
    try { localStorage.setItem("janus:leads:columns", JSON.stringify(cols)); } catch {}
  };
  // The column order is kept per person in this browser, like which columns show.
  const [columnOrder, setColumnOrder] = usePersistedState<OptionalColumn[]>("janus:leads:columnOrder", optionalColumns.map(({ key }) => key));
  const [draggingColumn, setDraggingColumn] = useState<OptionalColumn | null>(null);
  // Fields this person's role hides are not shown or sent; read-only ones are locked.
  const fieldAccess = useFieldAccess();
  // A hidden lead score is no filter either: the server ignores a grade, so none is offered or sent.
  const gradeFilter = fieldAccess.hidden("score") ? "all" : filters.grade;
  const apiFilters = apiQuery({
    q: filters.q.trim(),
    stage: stageFilter !== "all" ? stageFilter : null,
    source: sourceFilter !== "all" ? sourceFilter : null,
    owner: filters.owner !== "all" ? filters.owner : null,
    follow_up: followUpFilter !== "all" ? followUpFilter : null,
    not_contacted: filters.notContacted === "1",
    quiet: filters.quiet === "1",
    tag_id: filters.tag || null,
    crm_id: multiCrm && crmId ? crmId : null,
    grade: gradeFilter !== "all" ? gradeFilter : null,
  });
  const listKey = `${apiFilters}|${sortBy}|${perPage}`;
  const pages = useCursorPages(listKey);
  const after = pages.after;
  const [result, setResult] = useState<{
    key: string;
    rows: Row[];
    total: number | null;
    error?: string;
  } | null>(null);

  // Typing searches after a pause, and replaces the link rather than adding to Back.
  useEffect(() => {
    if (query.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => setFilters({ q: query.trim() }, { replace: true }), 300);
    return () => clearTimeout(timer);
  }, [query, filters.q, setFilters]);
  // The link changed (Back, a shared link, Clear): the search box shows its search.
  const [linkQuery, setLinkQuery] = useState(filters.q);
  if (linkQuery !== filters.q) { setLinkQuery(filters.q); setQuery(filters.q); }

  useEffect(() => {
    const controller = new AbortController();
    const key = `${listKey}|${after}|${version}`;
    const sort = sortBy !== "newest" ? `&sort=${sortBy}` : "";
    apiPage<Lead>(`/leads?limit=${perPage}&after_id=${after}${apiFilters ? `&${apiFilters}` : ""}${sort}`, { signal: controller.signal })
      .then(({ rows, total }) => {
        if (controller.signal.aborted) return;
        setResult({ key, rows: rows.map((lead) => ({ lead })), total });
        setRefreshing(false);
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setResult({ key, rows: [], total: null, error: message(error) });
        setRefreshing(false);
      });
    return () => controller.abort();
  }, [listKey, after, version, apiFilters, sortBy, perPage]);

  // A link with ?new=1 (from a CRM Workspace) or ?add=lead (Go to…) opens Add lead; ?add=import
  // opens the import for people who manage sources, as the Import button.
  const canImport = can(session, "sources:manage");
  const addOpen = adding || ((filters.new === "1" || filters.add === "lead") && canWrite);
  const setAddOpen = (open: boolean) => {
    setAdding(open);
    if (!open && (filters.new || filters.add)) setFilters({ new: null, add: null }, { replace: true });
  };
  const importOpen = importing || (filters.add === "import" && canImport);
  const setImportOpen = (open: boolean) => {
    setImporting(open);
    if (!open && filters.add) setFilters({ add: null }, { replace: true });
  };
  // A link to the import for someone who can't import says who can, instead of doing nothing.
  useEffect(() => {
    if (filters.add !== "import" || canImport) return;
    toast.error("Importing leads is for people who manage lead sources, such as the owner or an admin. Add leads one at a time, or ask them to import the file.", { id: "leads-import-refused" });
    setFilters({ add: null }, { replace: true });
  }, [filters.add, canImport, setFilters]);

  useEffect(() => {
    const onAdd = () => setAdding(true);
    const onImport = () => setImporting(true);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "n" && !e.metaKey && !e.ctrlKey && !e.altKey) {
        const el = document.activeElement;
        if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || (el as HTMLElement).isContentEditable)) return;
        if (canWrite) { e.preventDefault(); setAdding(true); }
      }
    };
    window.addEventListener("janus:add-lead", onAdd);
    window.addEventListener("janus:import-leads", onImport);
    document.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("janus:add-lead", onAdd); window.removeEventListener("janus:import-leads", onImport); document.removeEventListener("keydown", onKey); };
  }, [canWrite]);

  // After a change on this page the rows on screen stay until the refreshed page arrives.
  const loaded = result && result.key.startsWith(`${listKey}|${after}|`) ? result : null;
  const canEditRows = canWrite;
  const canAssign = session.permissions.includes("*") || can(session, "leads:assign");
  const mayChange = (key: "phone" | "email" | "owner") => !fieldAccess.hidden(key) && !fieldAccess.readOnly(key);
  const columnField: Partial<Record<string, FieldKey>> = { email: "email", owner: "owner", score: "score" };
  const members = useApi<{ user_id: string | number; name: string; status: string }[]>(canAssign ? "/crm/people" : null);
  const people = (members.data ?? []).filter((item) => item.status === "active").map((item) => ({ id: String(item.user_id), label: item.name }));
  const [assigning, setAssigning] = useState(false);
  const [assignTo, setAssignTo] = useState("none");
  const leadSummary = useApi<LeadSummary>(`/leads/summary?_=1${crmParam}&v=${version}`);
  // The strip above the list counts what the list shows; the whole pipeline's counts stay above.
  const shownSummary = useApi<LeadSummary>(filtersActive ? `/leads/summary?${apiFilters}&v=${version}` : null);
  const stripSummary = filtersActive ? shownSummary.data : leadSummary.data;
  const filterOpts = useApi<{ stages: string[]; sources: string[]; stageCounts: Record<string, number>; sourceCounts: Record<string, number>; owners: { id: string; name: string; count: number }[] }>(`/leads/filter-options?_=1${crmParam}&v=${version}`);
  // The other people whose leads this person sees (a manager's team): one can be picked to filter by.
  const otherOwners = (filterOpts.data?.owners ?? []).filter((item) => item.id !== String(session.user.id));
  const tags = useApi<{ id: string; name: string }[]>("/tags");
  const sources = filterOpts.data?.sources ?? [];
  // Counted on the server over every lead this person may see, not the page on screen.
  const sourceCounts = filterOpts.data?.sourceCounts ?? {};
  // The server already filtered and sorted the whole list; the page shows what it sent.
  const rows = useMemo(() => loaded?.rows ?? [], [loaded]);
  const allVisibleSelected = rows.length > 0 && rows.every(({ lead }) => selectedIds.includes(lead.id));
  const orderedOptionalColumns = columnOrder
    .map((key) => optionalColumns.find((column) => column.key === key))
    .filter((column): column is { key: OptionalColumn; label: string } => Boolean(column))
    .filter((column) => { const key = columnField[column.key]; return !key || !fieldAccess.hidden(key); });
  const resetColumns = () => {
    setVisibleColumns({ crm: multiCrm, followUp: true, email: false, company: false, source: false, owner: true, score: false, created: false });
    setColumnOrder(optionalColumns.map(({ key }) => key));
  };

  const moveColumn = (source: OptionalColumn, target: OptionalColumn) => {
    if (source === target) return;
    setColumnOrder((current) => {
      const next = [...current];
      const sourceIndex = next.indexOf(source);
      const targetIndex = next.indexOf(target);
      if (sourceIndex === -1 || targetIndex === -1) return current;
      next.splice(sourceIndex, 1);
      next.splice(targetIndex, 0, source);
      return next;
    });
  };

  function openEdit(row: Row) {
    setActionError("");
    setEditForm(blankEditForm(row));
    setEditing(row);
  }

  async function saveEdit() {
    if (!editing || !editForm) return;
    setSaving(true);
    setActionError("");
    try {
      await api<Lead>(`/leads/${editing.lead.id}`, {
        method: "PATCH",
        body: JSON.stringify(Object.fromEntries(Object.entries(leadBody(editForm)).filter(([key]) => (key !== "phone" && key !== "email") || mayChange(key)))),
      });
      const owner = editForm.ownerId && editForm.ownerId !== "none" ? editForm.ownerId : null;
      if (canAssign && mayChange("owner") && owner !== (editing.lead.ownerId ?? null)) {
        await api("/leads/assign", { method: "POST", body: JSON.stringify({ leadIds: [editing.lead.id], ownerId: owner }) });
      }
      setEditing(null);
      setEditForm(null);
      setVersion((value) => value + 1);
    } catch (error) {
      setActionError(message(error));
    } finally {
      setSaving(false);
    }
  }

  async function deleteLead() {
    if (!deleting) return;
    setDeletingLead(true);
    setActionError("");
    try {
      await api<void>(`/leads/${deleting.lead.id}`, { method: "DELETE" });
      setDeleting(null);
      setVersion((value) => value + 1);
    } catch (error) {
      setActionError(message(error));
    } finally {
      setDeletingLead(false);
    }
  }

  async function assignSelected() {
    if (!selectedIds.length) return;
    setBulkUpdating(true);
    try {
      const done = await api<{ assigned: number; ownerName: string | null }>("/leads/assign", { method: "POST", body: JSON.stringify({ leadIds: selectedIds, ownerId: assignTo === "none" ? null : assignTo }) });
      toast.success(done.ownerName ? `${done.assigned} lead${done.assigned === 1 ? "" : "s"} assigned to ${done.ownerName}` : `${done.assigned} lead${done.assigned === 1 ? "" : "s"} left without an owner`);
      setAssigning(false);
      setSelectedIds([]);
      setVersion((value) => value + 1);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBulkUpdating(false);
    }
  }

  async function quickStageChange(row: Row, newStage: string) {
    try {
      await api<Lead>(`/leads/${row.lead.id}`, { method: "PATCH", body: JSON.stringify(leadBody({ ...blankEditForm(row), stage: newStage })) });
      toast.success(`Stage updated to ${label(newStage)}`);
      setVersion((v) => v + 1);
    } catch (error) {
      toast.error(message(error));
    }
  }

  async function claimLead(lead: Lead) {
    try {
      await api<Lead>(`/leads/${lead.id}/claim`, { method: "POST" });
      toast.success(`${lead.contactName || "Lead"} is yours now`);
      setVersion((value) => value + 1);
    } catch (error) {
      toast.error(message(error));
    }
  }

  async function bulkUpdateStage(stage: string, lost?: { category: LostCategory; note: string }) {
    const ids = selectedIds;
    if (!ids.length) return;
    // Losing needs a reason: ask once for all of them, then send one request.
    if (stage === "lost" && !lost) {
      setBulkLost({ category: "", note: "" });
      return;
    }
    setBulkUpdating(true);
    try {
      const result = await api<{ affected: number }>("/leads/bulk-stage", {
        method: "POST",
        body: JSON.stringify({ leadIds: ids, stage, lostCategory: lost?.category ?? null, lostReason: lost?.note ?? "" }),
      });
      const skipped = ids.length - result.affected;
      toast.success(`${result.affected} lead${result.affected === 1 ? "" : "s"} moved to ${label(stage)}`, {
        description: skipped > 0 ? `${skipped} skipped: converted leads move with their deal.` : undefined,
      });
      setBulkLost(null);
      setSelectedIds([]);
      setVersion((value) => value + 1);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBulkUpdating(false);
    }
  }

  async function deleteSelectedLeads() {
    if (!deletingSelected?.length) return;
    setDeletingLead(true);
    setActionError("");
    try {
      const result = await api<{ affected: number }>("/leads/bulk-delete", {
        method: "POST",
        body: JSON.stringify({ leadIds: deletingSelected.map((row) => row.lead.id) }),
      });
      const skipped = deletingSelected.length - result.affected;
      toast.success(`${result.affected} lead${result.affected === 1 ? "" : "s"} deleted`, {
        description: skipped > 0 ? `${skipped} kept: they have a deal or are not yours to delete.` : undefined,
      });
      setDeletingSelected(null);
      setSelectedIds([]);
      setVersion((value) => value + 1);
    } catch (error) {
      setActionError(message(error));
    } finally {
      setDeletingLead(false);
    }
  }

  const resetFilters = () => { setQuery(""); clearFilters(); };
  // Counted on the server over every lead in view, not just this page.
  // Each count is what its filter lists, over every lead in view (the server's summary, not the page).
  const overdueCount = leadSummary.data?.overdue ?? 0;
  const dueCount = overdueCount + (leadSummary.data?.dueToday ?? 0);

  return (
    <div className={cn("mx-auto flex flex-col", view === "board" ? "board-shell h-full" : "max-w-[1500px]")}>
      <PageHeader
        title="Leads"
        description={crmLabel ? `Every enquiry in ${crmLabel}, in one searchable pipeline.` : "Every enquiry in one searchable pipeline."}
        actions={
          <>
            <ExportMenu kind="leads" query={`${apiFilters}${sortBy !== "newest" ? `${apiFilters ? "&" : ""}sort=${sortBy}` : ""}`} total={loaded?.total} />
            <Button size="sm" variant="ghost" disabled={refreshing} onClick={() => { setRefreshing(true); setVersion((value) => value + 1); }} className="gap-1.5 text-muted-foreground hover:text-foreground">
              {refreshing ? <Loader2 className="size-3.5 animate-spin" /> : <RotateCw className="size-3.5" />}
              {refreshing ? "Refreshing…" : "Refresh"}
            </Button>
            {can(session, "leads:write") && (
              <>
                <Button size="sm" onClick={() => setAdding(true)}>
                  <Plus className="size-3.5" />
                  Add lead
                </Button>
                {/* Importing creates many leads at once: a job for people who manage sources. */}
                {canImport && (
                  <Button size="sm" variant="secondary" onClick={() => setImporting(true)}>
                    <FileSpreadsheet className="size-3.5" />
                    Import
                  </Button>
                )}
              </>
            )}
          </>
        }
      />
      {loaded?.error && <p role="alert" className="mx-6 rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">Your leads could not be read: {loaded.error} Refresh to try again; nothing is lost.</p>}

      {/* ── Toolbar ── */}
      <div className="flex flex-wrap items-center gap-x-1 gap-y-2 border-b border-border px-6 pb-2.5">
        <div className="relative mr-2 w-full sm:w-52">
          <Search className="pointer-events-none absolute left-0 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search leads..." className="h-7 w-full border-0 bg-transparent pl-5 pr-6 text-[13px] text-foreground placeholder:text-muted-foreground/60 outline-none" />
          {query && <button type="button" onClick={() => setQuery("")} className="absolute right-0 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"><X className="size-3" /></button>}
        </div>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", stageFilter !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              <SlidersHorizontal className="size-3" />{stageFilter === "all" ? "Stage" : label(stageFilter)}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setStageFilter("all")} className={stageFilter === "all" ? "font-semibold" : ""}>All stages</DropdownMenuItem>
            {stages.map((s) => <DropdownMenuItem key={s} onSelect={() => setStageFilter(s)} className={stageFilter === s ? "font-semibold" : ""}>{label(s)}</DropdownMenuItem>)}
          </DropdownMenuContent>
        </DropdownMenu>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", sourceFilter !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              {sourceFilter !== "all" ? <SourceBadge source={sourceFilter} /> : "Source"}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setSourceFilter("all")} className={sourceFilter === "all" ? "font-semibold" : ""}>All sources</DropdownMenuItem>
            {sources.map((s) => {
              const m = sourceMeta(s);
              const Icon = m.icon;
              return <DropdownMenuItem key={s} onSelect={() => setSourceFilter(s)} className={sourceFilter === s ? "font-semibold" : ""}><Icon className={cn("size-3", m.color)} />{m.label}{sourceCounts[s] ? <span className="ml-auto text-[10px] text-muted-foreground">{sourceCounts[s]}</span> : null}</DropdownMenuItem>;
            })}
          </DropdownMenuContent>
        </DropdownMenu>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", ownerFilter !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              {ownerFilter === "all" ? "Assignment" : ownerFilter === "mine" ? "My leads" : ownerFilter === "none" ? "Unassigned" : (otherOwners.find((item) => item.id === ownerFilter)?.name ?? "One person's leads")}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setOwnerFilter("all")} className={ownerFilter === "all" ? "font-semibold" : ""}>Everyone&apos;s</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setOwnerFilter("mine")} className={ownerFilter === "mine" ? "font-semibold" : ""}>My leads</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setOwnerFilter("none")} className={ownerFilter === "none" ? "font-semibold" : ""}>Unassigned</DropdownMenuItem>
            {otherOwners.length > 0 && <DropdownMenuSeparator />}
            {otherOwners.map((item) => (
              <DropdownMenuItem key={item.id} onSelect={() => setOwnerFilter(item.id)} className={ownerFilter === item.id ? "font-semibold" : ""}>
                {item.name}<span className="ml-auto pl-3 text-muted-foreground tabular-nums">{item.count}</span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", followUpFilter !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
              <CalendarClock className="size-3" />{followUpFilter === "all" ? "Follow-up" : followUpFilter === "has" ? "Has follow-up" : followUpFilter === "overdue" ? "Overdue" : followUpFilter === "due" ? "Due by today" : "No follow-up"}
              {followUpFilter === "all" && dueCount > 0 && <span className="ml-0.5 tabular-nums text-warning">({dueCount})</span>}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={() => setFollowUpFilter("all")} className={followUpFilter === "all" ? "font-semibold" : ""}>All</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFollowUpFilter("has")} className={followUpFilter === "has" ? "font-semibold" : ""}>Has follow-up</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFollowUpFilter("overdue")} className={cn(followUpFilter === "overdue" ? "font-semibold" : "", "text-warning")}>Overdue{overdueCount > 0 && <span className="ml-auto text-[10px] tabular-nums">{overdueCount}</span>}</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFollowUpFilter("due")} className={followUpFilter === "due" ? "font-semibold" : ""}>Due today or overdue{dueCount > 0 && <span className="ml-auto text-[10px] tabular-nums">{dueCount}</span>}</DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setFollowUpFilter("none")} className={followUpFilter === "none" ? "font-semibold" : ""}>No follow-up</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        {(tags.data?.length ?? 0) > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.tag ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
                {filters.tag ? tags.data?.find((t) => t.id === filters.tag)?.name ?? "Tag" : "Tag"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onSelect={() => setFilters({ tag: null })} className={!filters.tag ? "font-semibold" : ""}>Any tag</DropdownMenuItem>
              {tags.data?.map((t) => <DropdownMenuItem key={t.id} onSelect={() => setFilters({ tag: t.id })} className={filters.tag === t.id ? "font-semibold" : ""}>{t.name}</DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        {fieldAccess.hidden("score") ? filters.grade !== "all" && (
          <button type="button" onClick={() => setFilters({ grade: null })} className="inline-flex items-center gap-1 px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
            Grade not applied · score hidden for your role <X className="size-3" />
          </button>
        ) : (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className={cn("inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors", filters.grade !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground")}>
                <Flame className="size-3" />{filters.grade === "all" ? "Grade" : GRADE_LABELS[filters.grade as LeadGrade] ?? "Grade"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onSelect={() => setFilters({ grade: "all" })} className={filters.grade === "all" ? "font-semibold" : ""}>Any grade</DropdownMenuItem>
              {(["hot", "warm", "cold"] as const).map((g) => <DropdownMenuItem key={g} onSelect={() => setFilters({ grade: g })} className={filters.grade === g ? "font-semibold" : ""}>{GRADE_LABELS[g]}</DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        {filters.notContacted === "1" && (
          <button type="button" onClick={() => setFilters({ notContacted: null })} className="inline-flex items-center gap-1 px-2 py-1 text-xs font-semibold text-foreground">
            Nobody has contacted <X className="size-3" />
          </button>
        )}
        {filters.quiet === "1" && (
          <button type="button" onClick={() => setFilters({ quiet: null })} className="inline-flex items-center gap-1 px-2 py-1 text-xs font-semibold text-foreground">
            No call or message for 3 days <X className="size-3" />
          </button>
        )}
        <SavedViews list="leads" />
        {filtersActive && (
          <button type="button" onClick={resetFilters} className="px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
            <X className="size-3 inline" /> Clear
          </button>
        )}

        <div className="ml-auto flex items-center gap-1">
          {loaded && !loaded.error && loaded.total !== null && <span className="hidden text-[11px] tabular-nums text-muted-foreground sm:inline">{formatNumber(loaded.total)} lead{loaded.total === 1 ? "" : "s"}</span>}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className="inline-flex items-center gap-1 px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                {/* A score the role hides is not a sort either: the server lists newest first instead. */}
                <ArrowUpDown className="size-3" />{sortBy === "newest" ? "Newest" : sortBy === "oldest" ? "Oldest" : sortBy === "last_activity" ? "Activity" : sortBy === "name" ? "Name" : sortBy === "score" ? (fieldAccess.hidden("score") ? "Newest · score hidden for your role" : "Score") : "Follow-up"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {([["newest", "Newest first"], ["oldest", "Oldest first"], ["last_activity", "Last activity"], ["follow_up", "Next follow-up"], ["name", "Name A–Z"], ["score", "Highest score"]] as const).filter(([k]) => k !== "score" || !fieldAccess.hidden("score")).map(([k, l]) => (
                <DropdownMenuItem key={k} onSelect={() => setSortBy(k)} className={sortBy === k ? "font-semibold" : ""}>{l}</DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          <div className="hidden h-4 w-px bg-border sm:block" />
          {([["table", List, "Table"], ["board", LayoutGrid, "Board"], ["quality", BarChart3, "Quality"]] as const).map(([v, Icon, name]) => (
            <button key={v} type="button" aria-label={`${name} view`} title={`${name} view`} aria-pressed={view === v} onClick={() => setView(v)} className={cn("p-1 transition-colors", view === v ? "text-foreground" : "text-muted-foreground/50 hover:text-muted-foreground")}><Icon className="size-3.5" /></button>
          ))}
          <Popover>
            <PopoverTrigger asChild>
              <button type="button" className="p-1 text-muted-foreground/50 hover:text-muted-foreground" title="Columns">
                <Settings2 className="size-3.5" />
              </button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-72 bg-surface p-0 shadow-2xl">
              <div className="border-b border-border px-3 py-2">
                <p className="text-xs font-semibold">Visible columns</p>
              </div>
              <div className="space-y-0.5 p-1.5">
                {orderedOptionalColumns.map(({ key, label: columnLabel }) => (
                  <div
                    key={key}
                    draggable
                    onDragStart={() => setDraggingColumn(key)}
                    onDragOver={(event) => event.preventDefault()}
                    onDrop={() => { if (draggingColumn) moveColumn(draggingColumn, key); setDraggingColumn(null); }}
                    onDragEnd={() => setDraggingColumn(null)}
                    className={cn("flex cursor-grab items-center gap-2 rounded px-2 py-1 text-xs transition-colors hover:bg-surface-2 active:cursor-grabbing", draggingColumn === key && "bg-accent/5 opacity-60")}
                  >
                    <GripVertical className="size-3 shrink-0 text-muted-foreground/50" />
                    <Checkbox checked={visibleColumns[key]} aria-label={`Show ${columnLabel}`} onCheckedChange={(checked) => setVisibleColumns({ ...visibleColumns, [key]: !!checked })} />
                    <span>{columnLabel}</span>
                  </div>
                ))}
                <button type="button" onClick={resetColumns} className="mt-1 flex w-full items-center gap-1.5 rounded px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                  <RotateCcw className="size-3" /> Reset
                </button>
              </div>
            </PopoverContent>
          </Popover>
        </div>
      </div>

      {/* ── Stats strip ── */}
      {loaded && !loaded.error && rows.length > 0 && view !== "quality" && stripSummary && <LeadQualityBar summary={stripSummary} />}

      {!loaded ? (
        <div role="status" className="space-y-px px-6 pt-2">
          {Array.from({ length: 10 }).map((_, i) => (
            <div key={i} className="flex items-center gap-4 py-2.5">
              <div className="h-3.5 w-3.5 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 w-28 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 w-24 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 w-16 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 flex-1 animate-pulse rounded bg-surface-2" />
            </div>
          ))}
        </div>
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center justify-center gap-2 py-20 text-center">
          <Inbox className="size-8 text-muted-foreground/40" />
          <p className="text-sm font-medium">{filtersActive ? "No leads match" : pages.page === 1 ? "No leads yet" : "End of list"}</p>
          <p className="text-xs text-muted-foreground">{filtersActive ? "Adjust filters or clear them." : canImport ? "Add one above, or connect a lead source." : canWrite ? "Add one above. Lead sources are connected by the owner or an admin." : "Leads show here as they come in."}</p>
          {filtersActive && (
            <button type="button" onClick={resetFilters} className="mt-1 text-xs font-medium text-accent hover:underline">Clear filters</button>
          )}
        </div>
      ) : view === "quality" ? (
        <LeadQualityAnalysis summary={leadSummary.data} stageCounts={filterOpts.data?.stageCounts} sourceCounts={filterOpts.data?.sourceCounts} />
      ) : view === "board" ? (
        <LeadsBoard leads={rows.map(({ lead }) => lead)} stageCounts={filtersActive ? undefined : filterOpts.data?.stageCounts} onStageChanged={() => { setVersion((v) => v + 1); }} onLeadClick={(lead) => setDrawerLead(lead)} />
      ) : (
        <LeadsTable
          rows={rows}
          selectedIds={selectedIds}
          setSelectedIds={setSelectedIds}
          allVisibleSelected={allVisibleSelected}
          canEditRows={canEditRows}
          userId={session.user.id}
          userName={session.user.name}
          // Sorted by score, the score is shown so the order explains itself.
          visibleColumns={sortBy === "score" ? { ...visibleColumns, score: true } : visibleColumns}
          orderedOptionalColumns={orderedOptionalColumns}
          sortBy={sortBy}
          setSortBy={setSortBy}
          crms={crms}
          openEdit={openEdit}
          quickStageChange={quickStageChange}
          setDrawerLead={setDrawerLead}
          setConvertingLead={setConvertingLead}
          setDeleting={canAssign ? setDeleting : undefined}
          setActionError={setActionError}
          claim={canWrite && mayChange("owner") ? (lead) => void claimLead(lead) : undefined}
        />
      )}

      <ListPager
        page={pages.page}
        perPage={perPage}
        shown={rows.length}
        total={loaded?.total ?? null}
        noun={["lead", "leads"]}
        onPrev={pages.prev}
        onNext={() => { const last = loaded?.rows.at(-1); if (last) pages.next(last.lead.id); }}
        nextDisabled={!loaded}
      >
        <span className="text-[11px] text-muted-foreground">Per page</span>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className="inline-flex items-center gap-1 border border-border px-2 py-0.5 text-[11px] font-medium text-foreground hover:bg-surface-2">
              {perPage}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="min-w-0">
            {([25, 50, 100] as const).map((n) => (
              <DropdownMenuItem key={n} onSelect={() => { setPerPage(n); try { localStorage.setItem("janus:leads:perPage", String(n)); } catch {} }} className={cn("text-xs", perPage === n && "font-semibold")}>{n}</DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </ListPager>

      <AddLeadDialog open={addOpen} onOpenChange={setAddOpen} onAdded={() => { pages.first(); setVersion((value) => value + 1); }} />
      <GuidedImport open={importOpen} onOpenChange={setImportOpen} object="leads" crmId={multiCrm && crmId ? crmId : null} onDone={() => { pages.first(); setVersion((value) => value + 1); }} />
      <LeadDetailDrawer lead={drawerLead} open={Boolean(drawerLead)} onOpenChange={(open) => { if (!open) setDrawerLead(null); }} onUpdated={() => setVersion((value) => value + 1)} />

      <Dialog open={Boolean(editing)} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>Edit lead</DialogTitle><DialogDescription>Update contact details, requirement or pipeline stage.</DialogDescription></DialogHeader>
          {editForm && <form className="flex flex-col gap-3" onSubmit={(event) => { event.preventDefault(); void saveEdit(); }}>
            <div className="grid grid-cols-2 gap-3"><div className="flex flex-col gap-1.5"><Label htmlFor="lead-edit-name">Name</Label><Input id="lead-edit-name" value={editForm.name} onChange={(event) => setEditForm({ ...editForm, name: event.target.value })} /></div>{!fieldAccess.hidden("phone") && <div className="flex flex-col gap-1.5"><Label htmlFor="lead-edit-phone" className="flex items-center gap-1">Mobile{fieldAccess.readOnly("phone") && <FieldLock label="Phone number" />}</Label><Input id="lead-edit-phone" placeholder="+91 99999 99999" value={editForm.phone} disabled={fieldAccess.readOnly("phone")} onChange={(event) => setEditForm({ ...editForm, phone: event.target.value })} /></div>}</div>
            <div className="grid grid-cols-2 gap-3">{!fieldAccess.hidden("email") && <div className="flex flex-col gap-1.5"><Label htmlFor="lead-edit-email" className="flex items-center gap-1">Email{fieldAccess.readOnly("email") && <FieldLock label="Email address" />}</Label><Input id="lead-edit-email" type="email" value={editForm.email} disabled={fieldAccess.readOnly("email")} onChange={(event) => setEditForm({ ...editForm, email: event.target.value })} /></div>}<div className="flex flex-col gap-1.5"><Label htmlFor="lead-edit-company">Company</Label><Input id="lead-edit-company" value={editForm.company} onChange={(event) => setEditForm({ ...editForm, company: event.target.value })} /></div></div>
            <div className="flex flex-col gap-1.5"><Label>Stage</Label>{editForm.stage === "converted" ? <p className="flex items-center gap-2 rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-muted-foreground">Converted to deal — stage is locked</p> : <Select value={editForm.stage} onValueChange={(stage) => setEditForm({ ...editForm, stage })}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent>{stages.filter((s) => s !== "converted").map((stage) => <SelectItem key={stage} value={stage}>{label(stage)}</SelectItem>)}</SelectContent></Select>}</div>
            {editForm.stage === "lost" && <LostReasonFields id="lead-lost" category={editForm.lostCategory} note={editForm.lostReason} onChange={(lostCategory, lostReason) => setEditForm({ ...editForm, lostCategory, lostReason })} />}
            {canAssign && mayChange("owner") && people.length > 0 && <div className="flex flex-col gap-1.5"><Label>Assigned to</Label><Select value={editForm.ownerId || "none"} onValueChange={(ownerId) => setEditForm({ ...editForm, ownerId })}><SelectTrigger aria-label="Assigned to"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">Nobody yet</SelectItem>{people.map((item) => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectContent></Select></div>}
            <div className="flex flex-col gap-1.5"><Label htmlFor="lead-edit-requirement">Requirement</Label><Textarea id="lead-edit-requirement" value={editForm.requirement} onChange={(event) => setEditForm({ ...editForm, requirement: event.target.value })} /></div>
            {actionError && <p role="alert" className="text-xs text-danger">{actionError}</p>}
            <DialogFooter><Button type="button" variant="secondary" onClick={() => setEditing(null)}>Cancel</Button><Button type="submit" disabled={saving}>{saving ? "Saving…" : "Save changes"}</Button></DialogFooter>
          </form>}
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(deleting)} onOpenChange={(open) => !open && setDeleting(null)}>
        <DialogContent><DialogHeader><DialogTitle>Delete this lead?</DialogTitle><DialogDescription>This removes the lead from the pipeline. The contact record stays available for future enquiries.</DialogDescription></DialogHeader>{actionError && <p role="alert" className="text-xs text-danger">{actionError}</p>}<DialogFooter><Button variant="secondary" onClick={() => setDeleting(null)}>Cancel</Button><Button variant="destructive" onClick={() => void deleteLead()} disabled={deletingLead}>{deletingLead ? "Deleting…" : "Delete lead"}</Button></DialogFooter></DialogContent>
      </Dialog>

      <Dialog open={assigning} onOpenChange={(open) => !open && setAssigning(false)}>
        <DialogContent><DialogHeader><DialogTitle>Assign {selectedIds.length} lead{selectedIds.length === 1 ? "" : "s"}</DialogTitle><DialogDescription>The person you choose owns these leads: they see them in My leads and are answerable for following them up.</DialogDescription></DialogHeader>
          <Select value={assignTo} onValueChange={setAssignTo}><SelectTrigger aria-label="Assign to"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">Nobody yet</SelectItem>{people.map((item) => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectContent></Select>
          <DialogFooter><Button type="button" variant="secondary" onClick={() => setAssigning(false)}>Cancel</Button><Button type="button" disabled={bulkUpdating} onClick={() => void assignSelected()}>{bulkUpdating ? "Assigning…" : "Assign"}</Button></DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={bulkLost !== null} onOpenChange={(open) => !open && setBulkLost(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader><DialogTitle>Mark {selectedIds.length} lead{selectedIds.length === 1 ? "" : "s"} as lost</DialogTitle></DialogHeader>
          {bulkLost && (
            <LostReasonFields
              id="bulk-lost"
              category={bulkLost.category}
              note={bulkLost.note}
              onChange={(category, note) => setBulkLost({ category, note })}
            />
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setBulkLost(null)}>Cancel</Button>
            <Button
              type="button"
              disabled={bulkUpdating || !bulkLost?.category || (bulkLost.category === "other" && !bulkLost.note.trim())}
              onClick={() => bulkLost?.category && void bulkUpdateStage("lost", { category: bulkLost.category, note: bulkLost.note.trim() })}
            >
              {bulkUpdating ? "Saving…" : "Mark as lost"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={Boolean(deletingSelected)} onOpenChange={(open) => !open && setDeletingSelected(null)}>
        <DialogContent><DialogHeader><DialogTitle>Delete selected leads?</DialogTitle><DialogDescription>{deletingSelected?.length || 0} selected leads will be removed from the pipeline. Their contact records stay available.</DialogDescription></DialogHeader>{actionError && <p role="alert" className="text-xs text-danger">{actionError}</p>}<DialogFooter><Button variant="secondary" onClick={() => setDeletingSelected(null)}>Cancel</Button><Button variant="destructive" onClick={() => void deleteSelectedLeads()} disabled={deletingLead}>{deletingLead ? "Deleting…" : "Delete selected"}</Button></DialogFooter></DialogContent>
      </Dialog>

      <Dialog open={Boolean(convertingLead)} onOpenChange={(open) => { if (!open) setConvertingLead(null); }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Convert to deal</DialogTitle>
            <DialogDescription>Create a pipeline deal for {convertingLead?.contactName || "this lead"}. Track it through stages until won or lost.</DialogDescription>
          </DialogHeader>
          {convertingLead && (
            <DealForm
              leadId={convertingLead.id}
              customerName={convertingLead.contactName || convertingLead.company || ""}
              onSaved={() => { setConvertingLead(null); toast.success("Deal created"); setVersion((v) => v + 1); }}
            />
          )}
        </DialogContent>
      </Dialog>

      {canEditRows && selectedIds.length > 0 && (
        <div className="fixed inset-x-0 bottom-4 z-50 mx-auto flex w-fit items-center gap-1 rounded-lg border border-border bg-surface px-3 py-1.5 shadow-xl">
          <span className="flex items-center gap-1.5 pr-2 text-xs"><span className="inline-flex size-5 items-center justify-center rounded bg-accent text-[10px] font-bold text-accent-foreground">{selectedIds.length}</span><span className="text-muted-foreground">selected</span></span>
          <div className="h-5 w-px bg-border" />
          {canAssign && <button type="button" disabled={bulkUpdating} onClick={() => setAssigning(true)} className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><UserPlus className="size-3" />Assign</button>}
          <button type="button" disabled={bulkUpdating} onClick={() => setSequencing(true)} className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><Workflow className="size-3" />Add to sequence</button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" disabled={bulkUpdating} className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50"><ArrowUpDown className="size-3" />Move stage</button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="center">
              {stages.filter((s) => s !== "converted").map((s) => (
                <DropdownMenuItem key={s} onSelect={() => void bulkUpdateStage(s)} className="gap-2"><Badge variant={stageBadgeVariant(s)} className="text-[10px]">{label(s)}</Badge></DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
{canAssign &&           <button type="button" disabled={bulkUpdating} onClick={() => setDeletingSelected(rows.filter(({ lead }) => selectedIds.includes(lead.id)))} className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-xs font-medium text-danger transition-colors hover:bg-danger/10 disabled:opacity-50"><Trash2 className="size-3" />Delete</button>}
          <div className="h-5 w-px bg-border" />
          <button type="button" onClick={() => setSelectedIds([])} className="inline-flex size-6 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"><X className="size-3.5" /></button>
        </div>
      )}
      <AddToSequenceDialog open={sequencing} onOpenChange={setSequencing} leadIds={selectedIds} />
    </div>
  );
}
