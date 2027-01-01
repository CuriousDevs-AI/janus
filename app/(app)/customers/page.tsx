"use client";

import { useMemo, useState, useCallback, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import {
  Archive,
  ArrowUpDown,
  BookOpen,
  FileSpreadsheet,
  ArrowUp,
  ArrowDown,
  AlertTriangle,
  GripVertical,
  Loader2,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Tag,
  MessageCircle,
  User,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { AddCustomerDialog } from "@/components/crm/add-customer-dialog";
import { GuidedImport } from "@/components/crm/imports/guided-import";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { useFieldAccess } from "@/lib/crm/field-access";
import { PageHeader } from "@/components/shared/page-header";
import { CustomerViewSwitch } from "@/components/crm/customer-view-switch";
import { CustomerAvatar } from "@/components/shared/customer-avatar";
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
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { formatCurrencyINR, formatRelativeTime, formatDate, cn } from "@/lib/utils";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { apiPage, type APIError } from "@/lib/api/client";
import { apiQuery, useUrlFilters } from "@/lib/hooks/use-url-filters";
import { ExportMenu, ListPager, useCursorPages } from "@/components/crm/list-paging";
import { useCrmLabel } from "@/components/crm/crm-picker";
import { SavedViews } from "@/components/crm/saved-views";
import { CustomerDetailPanel } from "@/components/crm/customer-detail";
import type { PriceBook } from "@/lib/api/quotes-types";
import { formatNumber } from "@/lib/format";
import { SourceBadge } from "@/components/shared/source-badge";
import { formatPhone } from "@/lib/phone";

type Filter = "all" | "active" | "won" | "needs_attention";
type TypeFilter = "all" | "leads_only" | "has_deals";
type SortKey = "name" | "stage" | "lastActivity" | "value" | "followUp" | "owner";

const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "active", label: "Active" },
  { key: "won", label: "Won" },
  { key: "needs_attention", label: "Needs attention" },
];


function ownerInitials(name: string | null): string {
  if (!name) return "—";
  return name
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0])
    .join("")
    .toUpperCase();
}

interface CrmTag {
  id: string;
  name: string;
  color: string;
}

/** /customers/summary: header counts over every customer in view. */
interface CustomerSummary {
  total: number;
  active: number;
  overdueFollowUps: number;
  dueToday: number;
  openDeals: number;
  /** Left out when the person's role hides Deal value. */
  openDealValue?: string;
  needsAttention: number;
  unassigned: number;
  /** Open deals in the unassigned pool the pipeline figures leave out (a rep's own view). */
  unassignedDeals?: number;
  unassignedDealValue?: string;
}

interface CustomerRow {
  contactId: string;
  name: string;
  phone: string | null;
  email: string | null;
  company: string;
  leadCount: number;
  dealCount: number;
  dealValue: string;
  dealStage: string | null;
  stage: string;
  ownerId: string | null;
  ownerName: string | null;
  lastActivityAt: string | null;
  nextFollowUpOn: string | null;
  source: string | null;
  tags: CrmTag[];
  /** The customer's own price book, if a manager gave them one. */
  priceBookName?: string | null;
}

function displayName(row: CustomerRow) {
  return row.name || formatPhone(row.phone) || row.email || `Customer #${row.contactId}`;
}

function followUpStatus(dateStr: string | null): { label: string; cls: string } {
  if (!dateStr) return { label: "—", cls: "text-muted-foreground/40" };
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const d = new Date(dateStr + "T00:00:00");
  const diff = Math.floor((d.getTime() - today.getTime()) / 86400000);
  if (diff < 0) return { label: formatDate(dateStr), cls: "text-danger font-medium" };
  if (diff <= 2) return { label: diff === 0 ? "Today" : diff === 1 ? "Tomorrow" : formatDate(dateStr), cls: "text-warning font-medium" };
  return { label: formatDate(dateStr), cls: "text-muted-foreground" };
}

// Every filter is in the page link: shareable, and Back returns to the filters before.
const CUSTOMER_FILTERS = { q: "", filter: "all", deals: "all", tag: "all", book: "all", owner: "all", archived: "", sort: "recent" };
const SERVER_SORT: Partial<Record<SortKey, string>> = { name: "name", value: "value", followUp: "follow_up", lastActivity: "recent" };

export default function CustomersPage() {
  const router = useRouter();
  const session = useSession();
  // Columns this person's role hides are not drawn (the server sends no values for them).
  const fieldAccess = useFieldAccess();
  const valueHidden = fieldAccess.hidden("amount");
  const ownerHidden = fieldAccess.hidden("owner");
  const canWrite = can(session, "leads:write");
  const { multiCrm, selectedId: crmId } = useCrmContext();
  const crmLabel = useCrmLabel();
  const canAssign = can(session, "leads:assign");
  const { filters, setFilters, clear: clearUrlFilters, active: filtersActive } = useUrlFilters(CUSTOMER_FILTERS);
  const filter = filters.filter as Filter;
  const typeFilter = filters.deals as TypeFilter;
  const tagFilter = filters.tag;
  const myOnly = filters.owner === "me";
  const showArchived = filters.archived === "1";
  const sortKey = (Object.entries(SERVER_SORT).find(([, v]) => v === filters.sort)?.[0] ?? "lastActivity") as SortKey;
  const setTypeFilterUrl = (deals: TypeFilter) => setFilters({ deals });
  const setTagFilterUrl = (tag: string) => setFilters({ tag });
  const bookFilter = filters.book;
  const [query, setQuery] = useState(filters.q);
  const [linkQuery, setLinkQuery] = useState(filters.q);
  if (linkQuery !== filters.q) { setLinkQuery(filters.q); setQuery(filters.q); }
  const [refreshing, setRefreshing] = useState(false);
  const [selectedContactId, setSelectedContactId] = useState<string | null>(
    null,
  );
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const [bulkUpdating, setBulkUpdating] = useState(false);

  const DRAWER_MIN = 420;
  const DRAWER_MAX = 1200;
  const [drawerWidth, setDrawerWidth] = useState(() => {
    try {
      const v = Number(localStorage.getItem("janus:customers:drawerW"));
      return v >= DRAWER_MIN && v <= DRAWER_MAX ? v : 672;
    } catch {
      return 672;
    }
  });
  const dragging = useRef(false);
  const startDrawerDrag = useCallback(
    (e: React.PointerEvent) => {
      e.preventDefault();
      dragging.current = true;
      const startX = e.clientX;
      const startW = drawerWidth;
      const onMove = (ev: PointerEvent) => {
        const delta = startX - ev.clientX;
        const next = Math.min(DRAWER_MAX, Math.max(DRAWER_MIN, startW + delta));
        setDrawerWidth(next);
      };
      const onUp = () => {
        dragging.current = false;
        document.removeEventListener("pointermove", onMove);
        document.removeEventListener("pointerup", onUp);
        setDrawerWidth((w) => {
          try { localStorage.setItem("janus:customers:drawerW", String(w)); } catch {}
          return w;
        });
      };
      document.addEventListener("pointermove", onMove);
      document.addEventListener("pointerup", onUp);
    },
    [drawerWidth],
  );

  const tags = useApi<CrmTag[]>("/tags");
  const tagList = useMemo(() => tags.data ?? [], [tags.data]);
  // Price books, to filter customers by the book they buy from (Quotes → Price books).
  const priceBooks = useApi<PriceBook[]>("/price-books");
  const bookList = priceBooks.data ?? [];

  const [perPage, setPerPage] = useState<10 | 25 | 50 | 100>(() => {
    try {
      const v = Number(localStorage.getItem("janus:customers:perPage"));
      return v === 10 || v === 50 || v === 100 ? v : 25;
    } catch {
      return 25;
    }
  });

  useEffect(() => {
    if (query.trim() === filters.q.trim()) return;
    const timer = setTimeout(() => setFilters({ q: query.trim() }, { replace: true }), 300);
    return () => clearTimeout(timer);
  }, [query, filters.q, setFilters]);

  const changeFilter = useCallback((v: Filter) => setFilters({ filter: v }), [setFilters]);
  const apiFilters = apiQuery({
    q: filters.q.trim(),
    filter: filter !== "all" ? filter : null,
    has_deals: typeFilter === "has_deals" ? "true" : typeFilter === "leads_only" ? "false" : null,
    tag_id: tagFilter !== "all" ? tagFilter : null,
    price_book_id: bookFilter !== "all" ? bookFilter : null,
    owner: filters.owner !== "all" ? filters.owner : null,
    include_archived: showArchived,
    crm_id: multiCrm && crmId ? crmId : null,
  });
  const sortParam = filters.sort !== "recent" ? `&sort=${filters.sort}` : "";
  const listKey = `${apiFilters}|${sortParam}|${perPage}`;
  const pages = useCursorPages(listKey);
  const [version, setVersion] = useState(0);
  const [page, setPage] = useState<{ key: string; rows: CustomerRow[]; total: number | null; error?: string } | null>(null);
  const pageKey = `${listKey}|${pages.after}|${version}`;
  useEffect(() => {
    const controller = new AbortController();
    apiPage<CustomerRow>(`/customers?limit=${perPage}&after_id=${pages.after}${apiFilters ? `&${apiFilters}` : ""}${sortParam}`, { signal: controller.signal })
      .then(({ rows, total }) => { if (!controller.signal.aborted) setPage({ key: pageKey, rows, total }); })
      .catch((e) => { if (!controller.signal.aborted) setPage({ key: pageKey, rows: [], total: null, error: message(e) }); });
    return () => controller.abort();
  }, [pageKey, perPage, pages.after, apiFilters, sortParam]);
  const loadedPage = page && page.key.startsWith(`${listKey}|${pages.after}|`) ? page : null;
  const customers = { data: loadedPage && !loadedPage.error ? loadedPage.rows : undefined, error: loadedPage?.error, reload: () => setVersion((v) => v + 1) };
  const crmParam = multiCrm && crmId ? `&crm_id=${crmId}` : "";

  const serverRows = useMemo(() => loadedPage?.rows ?? [], [loadedPage]);
  // Header figures come from the server over every customer in view, not from this page of rows.
  const summary = useApi<CustomerSummary>(`/customers/summary?_=1${crmParam}`);
  const loading = !loadedPage;
  const loadError = customers.error;

  const reload = useCallback(() => {
    setRefreshing(true);
    setVersion((v) => v + 1);
    summary.reload();
    setTimeout(() => setRefreshing(false), 600);
  }, [summary]);

  // The server sorts the whole list; a column without a server order is not sortable.
  function toggleSort(key: SortKey) {
    const order = SERVER_SORT[key];
    if (order) setFilters({ sort: order });
  }

  const sortIcon = (col: SortKey) => {
    if (!SERVER_SORT[col]) return null;
    if (sortKey !== col) return <ArrowUpDown className="size-3 text-muted-foreground/50" />;
    return col === "lastActivity" || col === "value" ? <ArrowDown className="size-3" /> : <ArrowUp className="size-3" />;
  };

  // The server already filtered and sorted every customer; the page shows what it sent.
  const sorted = serverRows;

  const stats = useMemo(() => {
    const s = summary.data;
    return {
      total: s?.total ?? 0,
      activeCount: s?.active ?? 0,
      overdueFollowUps: s?.overdueFollowUps ?? 0,
      todayFollowUps: s?.dueToday ?? 0,
      totalRev: Number(s?.openDealValue ?? 0),
      totalDeals: s?.openDeals ?? 0,
      unassigned: s?.unassigned ?? 0,
      leftOutDeals: s?.unassignedDeals ?? 0,
      leftOutValue: s?.unassignedDealValue === undefined ? null : Number(s.unassignedDealValue),
      needsAttCount: s?.needsAttention ?? 0,
    };
  }, [summary.data]);

  const toggleSelect = (id: string) =>
    setSelectedIds((prev) => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  const allSelected =
    sorted.length > 0 && sorted.every((r) => selectedIds.has(r.contactId));

  const clearFilters = () => { setQuery(""); clearUrlFilters(); };

  const [bulkAction, setBulkAction] = useState<null | "assign" | "tag" | "archive">(null);
  const [bulkValue, setBulkValue] = useState("");
  const members = useApi<{ user_id: string | number; name: string; status: string }[]>(canAssign ? "/crm/people" : null);

  async function applyBulk() {
    if (!selectedIds.size || !bulkAction) return;
    setBulkUpdating(true);
    const ids = [...selectedIds];
    try {
      if (bulkAction === "assign") {
        const done = await api<{ affected: number }>("/contacts/bulk-assign", { method: "POST", body: JSON.stringify({ contactIds: ids, ownerId: bulkValue === "none" ? null : bulkValue }) });
        toast.success(`${done.affected} lead${done.affected === 1 ? "" : "s"} of ${ids.length} customer${ids.length === 1 ? "" : "s"} handed over`);
      } else if (bulkAction === "tag") {
        const done = await api<{ affected: number }>("/contacts/bulk-tag", { method: "POST", body: JSON.stringify({ contactIds: ids, tagId: bulkValue }) });
        toast.success(`${done.affected} customer${done.affected === 1 ? "" : "s"} tagged ${tagList.find((t) => t.id === bulkValue)?.name ?? ""}`);
      } else {
        // Archiving hides a customer from lists without losing their history; it can be undone.
        const failures: string[] = [];
        let done = 0;
        for (const id of ids) {
          try { await api(`/contacts/${encodeURIComponent(id)}/archive`, { method: "POST" }); done += 1; }
          catch (e) { failures.push((e as APIError).message); }
        }
        if (failures.length) toast.warning(`${done} archived; ${failures.length} not archived`, { description: [...new Set(failures)].slice(0, 2).join(" ") });
        else toast.success(`${done} customer${done === 1 ? "" : "s"} archived`);
      }
      setBulkAction(null);
      setBulkValue("");
      setSelectedIds(new Set());
      reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBulkUpdating(false);
    }
  }

  async function openChat(contactId: string) {
    try {
      const conversation = await api<{ id: string }>("/whatsapp/conversations", { method: "POST", body: JSON.stringify({ contactId }) });
      router.push(`/inbox?c=${conversation.id}&workspace=crm-sales`);
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <div className="mx-auto flex max-w-[1500px] flex-col">
      <PageHeader
        title="Customers"
        description={crmLabel ? `Every customer in ${crmLabel}.` : "Every customer across your pipeline."}
        actions={
          <>
          {canWrite && (
            <Button size="sm" onClick={() => setAdding(true)}>
              <UserPlus className="size-3.5" />
              Add customer
            </Button>
          )}
          {/* The one importer: a spreadsheet of customers, checked first and undoable. */}
          {canWrite && can(session, "sources:manage") && (
            <Button size="sm" variant="secondary" onClick={() => setImporting(true)}>
              <FileSpreadsheet className="size-3.5" />
              Import
            </Button>
          )}
          {valueHidden && filters.sort === "value" && <span className="text-[11px] text-muted-foreground">Sorted by recent activity: deal value is hidden for your role.</span>}
          <ExportMenu kind="customers" query={`${apiFilters}${sortParam}`} total={loadedPage?.total} />
          <Button
            size="sm"
            variant="secondary"
            onClick={reload}
            disabled={refreshing}
            aria-label="Refresh"
          >
            {refreshing ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <RefreshCw className="size-3.5" />
            )}
          </Button>
          </>
        }
      />
      <CustomerViewSwitch />

      {loadError && (
        <p
          role="alert"
          className="mx-4 rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger sm:mx-6"
        >
          Your customers could not be loaded: {loadError} Refresh to try again;
          nothing is lost.
        </p>
      )}

      {/* ── Stat cards ── */}
      {customers.data && serverRows.length > 0 && (
        <section className="grid grid-cols-2 gap-2 px-4 pb-3 sm:gap-3 sm:px-6 lg:grid-cols-4">
          <div className="rounded-lg border border-border bg-surface px-3 py-2.5 sm:p-4">
            <p className="text-[10px] uppercase tracking-wide text-muted-foreground sm:text-[11px]">Overdue follow-ups</p>
            <p className={cn("mt-0.5 text-xl font-semibold sm:mt-1 sm:text-2xl", stats.overdueFollowUps > 0 ? "text-danger" : "")}>
              {stats.overdueFollowUps}
            </p>
            <p className="mt-0.5 text-[10px] text-muted-foreground sm:text-xs">
              {stats.todayFollowUps > 0
                ? `${stats.todayFollowUps} due today`
                : "None due today"}
            </p>
          </div>
          <div className="rounded-lg border border-border bg-surface px-3 py-2.5 sm:p-4">
            <p className="text-[10px] uppercase tracking-wide text-muted-foreground sm:text-[11px]">Pipeline value</p>
            {valueHidden ? <p className="mt-1 text-sm text-muted-foreground sm:mt-2">Hidden for your role</p> : <p className="mt-0.5 text-xl font-semibold sm:mt-1 sm:text-2xl">{formatCurrencyINR(stats.totalRev)}</p>}
            <p className="mt-0.5 text-[10px] text-muted-foreground sm:text-xs">
              {stats.totalDeals} deal{stats.totalDeals !== 1 ? "s" : ""} open
              {stats.leftOutDeals > 0 && <> · leaves out {formatNumber(stats.leftOutDeals)} unassigned {stats.leftOutDeals === 1 ? "deal" : "deals"}{valueHidden || stats.leftOutValue === null ? "" : ` (${formatCurrencyINR(stats.leftOutValue)})`}</>}
            </p>
          </div>
          <div className="rounded-lg border border-border bg-surface px-3 py-2.5 sm:p-4">
            <p className="text-[10px] uppercase tracking-wide text-muted-foreground sm:text-[11px]">Active customers</p>
            <p className="mt-0.5 text-xl font-semibold sm:mt-1 sm:text-2xl">{stats.activeCount}</p>
            <p className="mt-0.5 text-[10px] text-muted-foreground sm:text-xs">
              {stats.total} total
            </p>
          </div>
          <div className="rounded-lg border border-border bg-surface px-3 py-2.5 sm:p-4">
            <p className="text-[10px] uppercase tracking-wide text-muted-foreground sm:text-[11px]">Needs action</p>
            <div className="mt-0.5 flex items-baseline gap-2 sm:mt-1">
              <p className={cn("text-xl font-semibold sm:text-2xl", stats.needsAttCount > 0 ? "text-warning" : "")}>
                {stats.needsAttCount}
              </p>
              {stats.unassigned > 0 && (
                <span className="text-[10px] font-medium text-danger sm:text-xs">
                  {stats.unassigned} unassigned
                </span>
              )}
            </div>
            <p className="mt-0.5 text-[10px] text-muted-foreground sm:text-xs">
              No activity 3+ days
            </p>
          </div>
        </section>
      )}

      {/* ── Toolbar ── */}
      <div className="flex flex-wrap items-center gap-x-1 gap-y-2 border-b border-border px-4 pb-2.5 sm:px-6">
        <div className="relative mr-2 w-full sm:w-52">
          <Search className="pointer-events-none absolute left-0 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search customers..."
            className="h-7 w-full border-0 bg-transparent pl-5 pr-6 text-[13px] text-foreground placeholder:text-muted-foreground/60 outline-none"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery("")}
              className="absolute right-0 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            >
              <X className="size-3" />
            </button>
          )}
        </div>

        {/* My customers toggle */}
        <button
          type="button"
          aria-pressed={myOnly}
          onClick={() => setFilters({ owner: myOnly ? null : "me" })}
          className={cn(
            "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
            myOnly ? "font-semibold text-accent" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <User className="size-3" />
          My customers
        </button>

        {/* Status filter */}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className={cn(
                "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
                filter !== "all"
                  ? "font-semibold text-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <SlidersHorizontal className="size-3" />
              {filter === "all"
                ? "Status"
                : FILTERS.find((f) => f.key === filter)?.label}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {FILTERS.map((f) => (
              <DropdownMenuItem
                key={f.key}
                onSelect={() => changeFilter(f.key)}
                className={filter === f.key ? "font-semibold" : ""}
              >
                {f.label}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        {/* Type filter: Lead / Deal */}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className={cn(
                "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
                typeFilter !== "all"
                  ? "font-semibold text-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {typeFilter === "all"
                ? "Type"
                : typeFilter === "has_deals"
                  ? "Deals"
                  : "Leads"}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem
              onSelect={() => setTypeFilterUrl("all")}
              className={typeFilter === "all" ? "font-semibold" : ""}
            >
              All types
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => setTypeFilterUrl("leads_only")}
              className={typeFilter === "leads_only" ? "font-semibold" : ""}
            >
              Leads
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => setTypeFilterUrl("has_deals")}
              className={typeFilter === "has_deals" ? "font-semibold" : ""}
            >
              Deals
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        {/* Tag filter */}
        {tagList.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className={cn(
                  "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
                  tagFilter !== "all"
                    ? "font-semibold text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                <Tag className="size-3" />
                {tagFilter === "all"
                  ? "Tag"
                  : tagList.find((t) => t.id === tagFilter)?.name ?? "Tag"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem
                onSelect={() => setTagFilterUrl("all")}
                className={tagFilter === "all" ? "font-semibold" : ""}
              >
                All tags
              </DropdownMenuItem>
              {tagList.map((t) => (
                <DropdownMenuItem
                  key={t.id}
                  onSelect={() => setTagFilterUrl(t.id)}
                  className={cn(
                    "gap-2",
                    tagFilter === t.id && "font-semibold",
                  )}
                >
                  <span
                    className="inline-block size-2 shrink-0"
                    style={{ background: t.color }}
                  />
                  {t.name}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}

        {/* Price book filter */}
        {bookList.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className={cn(
                  "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
                  bookFilter !== "all" ? "font-semibold text-foreground" : "text-muted-foreground hover:text-foreground",
                )}
              >
                <BookOpen className="size-3" />
                {bookFilter === "all" ? "Price book" : bookList.find((b) => b.id === bookFilter)?.name ?? "Price book"}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onSelect={() => setFilters({ book: "all" })} className={bookFilter === "all" ? "font-semibold" : ""}>
                All customers
              </DropdownMenuItem>
              {bookList.map((b) => (
                <DropdownMenuItem key={b.id} onSelect={() => setFilters({ book: b.id })} className={bookFilter === b.id ? "font-semibold" : ""}>
                  {b.name}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}

        {/* At risk shortcut */}
        <button
          type="button"
          aria-pressed={filter === "needs_attention"}
          onClick={() =>
            changeFilter(
              filter === "needs_attention" ? "all" : "needs_attention",
            )
          }
          className={cn(
            "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
            filter === "needs_attention"
              ? "font-semibold text-warning"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <AlertTriangle className="size-3" />
          At risk
          {stats.needsAttCount > 0 && (
            <span className="ml-0.5 tabular-nums text-warning">
              ({stats.needsAttCount})
            </span>
          )}
        </button>

        <button
          type="button"
          aria-pressed={showArchived}
          onClick={() => setFilters({ archived: showArchived ? null : "1" })}
          className={cn(
            "inline-flex items-center gap-1 px-2 py-1 text-xs transition-colors",
            showArchived ? "font-semibold text-amber-600 dark:text-amber-400" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Archive className="size-3" />
          Archived
        </button>

        <SavedViews list="customers" />
        {filtersActive && (
          <button
            type="button"
            onClick={clearFilters}
            className="px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
          >
            <X className="size-3 inline" /> Clear
          </button>
        )}

        <div className="ml-auto flex items-center gap-1">
          {customers.data && (
            <span className="hidden text-[11px] tabular-nums text-muted-foreground sm:inline">
              {formatNumber(loadedPage?.total ?? sorted.length)} customer{(loadedPage?.total ?? sorted.length) === 1 ? "" : "s"}
            </span>
          )}
        </div>
      </div>

      {/* ── Loading ── */}
      {loading && (
        <div role="status" className="space-y-px px-4 pt-2 sm:px-6">
          {Array.from({ length: 10 }).map((_, i) => (
            <div key={i} className="flex items-center gap-4 py-2.5">
              <div className="h-3.5 w-3.5 animate-pulse rounded bg-surface-2" />
              <div className="size-7 animate-pulse rounded-full bg-surface-2" />
              <div className="h-3.5 w-28 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 w-20 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 w-24 animate-pulse rounded bg-surface-2" />
              <div className="h-3.5 flex-1 animate-pulse rounded bg-surface-2" />
            </div>
          ))}
        </div>
      )}

      {/* ── Empty ── */}
      {!loading && !loadError && sorted.length === 0 && (
        <div className="flex flex-col items-center justify-center gap-2 py-20 text-center">
          <Users className="size-8 text-muted-foreground/40" />
          <p className="text-sm font-medium">
            {filtersActive
              ? "No customers match"
              : pages.page === 1
                ? "No customers yet"
                : "End of list"}
          </p>
          <p className="text-xs text-muted-foreground">
            {filtersActive
              ? "Adjust filters or clear them."
              : "Customers are created when leads are captured."}
          </p>
          {filtersActive && (
            <button
              type="button"
              onClick={clearFilters}
              className="mt-1 text-xs font-medium text-accent hover:underline"
            >
              Clear filters
            </button>
          )}
        </div>
      )}

      {/* ── Table ── */}
      {!loading && !loadError && sorted.length > 0 && (
        <div className="flex-1 overflow-x-auto px-4 py-3 sm:px-6">
          {/* On a phone, one card per customer: who, stage, value, owner and follow-up. */}
          <ul className="divide-y divide-border/40 sm:hidden" aria-label="Customers">
            {sorted.map((row) => {
              const name = displayName(row);
              const fu = followUpStatus(row.nextFollowUpOn);
              const hasDeals = (row.dealCount ?? 0) > 0;
              const val = Number(row.dealValue);
              return <li key={row.contactId}>
                <button type="button" onClick={() => setSelectedContactId(row.contactId)} className="flex w-full items-start justify-between gap-3 py-3 text-left">
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-medium">{name}</span>
                    <span className="block truncate text-xs text-muted-foreground">{[row.company, formatPhone(row.phone) || row.email, row.priceBookName ? `${row.priceBookName} prices` : null].filter(Boolean).join(" · ") || "—"}</span>
                    <span className="mt-1 block truncate text-[11px] text-muted-foreground">{(hasDeals && row.dealStage ? row.dealStage : row.stage).replaceAll("_", " ")}{ownerHidden ? "" : ` · ${row.ownerName || "Unassigned"}`}{row.nextFollowUpOn ? <> · <span className={fu.cls}>{fu.label}</span></> : null}</span>
                  </span>
                  {val > 0 && <span className="shrink-0 text-sm tabular-nums">{formatCurrencyINR(val)}</span>}
                </button>
              </li>;
            })}
          </ul>
          <table className="hidden w-full min-w-[500px] text-left text-sm sm:table">
            <thead>
              <tr className="border-b border-border/50 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                <th className="w-8 pb-2 pr-2">
                  <Checkbox
                    aria-label="Select all"
                    checked={allSelected}
                    onCheckedChange={(c) =>
                      setSelectedIds(
                        c
                          ? new Set(sorted.map((r) => r.contactId))
                          : new Set(),
                      )
                    }
                  />
                </th>
                <th
                  className="cursor-pointer select-none pb-2 pr-3"
                  onClick={() => toggleSort("name")}
                >
                  <span className="inline-flex items-center gap-1">
                    Customer {sortIcon("name")}
                  </span>
                </th>
                <th
                  className="select-none pb-2 pr-3"
                >
                  <span className="inline-flex items-center gap-1">
                    Stage {sortIcon("stage")}
                  </span>
                </th>
                {!valueHidden && <th
                  className="hidden cursor-pointer select-none pb-2 pr-3 text-right sm:table-cell"
                  onClick={() => toggleSort("value")}
                >
                  <span className="inline-flex items-center gap-1">
                    Value {sortIcon("value")}
                  </span>
                </th>}
                {!ownerHidden && <th
                  className="hidden select-none pb-2 pr-3 md:table-cell"
                >
                  <span className="inline-flex items-center gap-1">
                    Owner {sortIcon("owner")}
                  </span>
                </th>}
                <th
                  className="hidden cursor-pointer select-none pb-2 pr-3 lg:table-cell"
                  onClick={() => toggleSort("followUp")}
                >
                  <span className="inline-flex items-center gap-1">
                    Follow-up {sortIcon("followUp")}
                  </span>
                </th>
                <th
                  className="cursor-pointer select-none pb-2 pr-3"
                  onClick={() => toggleSort("lastActivity")}
                >
                  <span className="inline-flex items-center gap-1">
                    Activity {sortIcon("lastActivity")}
                  </span>
                </th>
                <th className="w-20 pb-2 sm:w-24" />
              </tr>
            </thead>
            <tbody>
              {sorted.map((row) => {
                const name = displayName(row);
                const selected = selectedIds.has(row.contactId);
                const fu = followUpStatus(row.nextFollowUpOn);
                const val = Number(row.dealValue);
                const hasDeals = (row.dealCount ?? 0) > 0;
                return (
                  <tr
                    key={row.contactId}
                    className={cn(
                      "group border-b border-border/30 transition-colors hover:bg-surface-2/40 cursor-pointer",
                      selected && "bg-accent/5",
                    )}
                    onClick={() => setSelectedContactId(row.contactId)}
                  >
                    <td
                      className="py-2.5 pr-2"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Checkbox
                        checked={selected}
                        aria-label={`Select ${name}`}
                        onCheckedChange={() => toggleSelect(row.contactId)}
                      />
                    </td>
                    {/* Customer: name, company, source badge, tag dots */}
                    <td className="py-2.5 pr-3">
                      <div className="flex items-center gap-2.5">
                        <CustomerAvatar
                          name={name}
                          color="#4169e1"
                          size="sm"
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            {/* The row opens on a click; the name is its button for the keyboard and screen readers. */}
                            <button
                              type="button"
                              onClick={(e) => { e.stopPropagation(); setSelectedContactId(row.contactId); }}
                              className="truncate text-left text-xs font-medium text-foreground outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
                            >
                              {name}
                            </button>
                            {row.source && <SourceBadge source={row.source} className="hidden shrink-0 sm:inline-flex" />}
                            {row.tags?.length > 0 && (
                              <span className="hidden shrink-0 items-center gap-0.5 sm:inline-flex">
                                {row.tags.slice(0, 3).map((t) => (
                                  <span
                                    key={t.id}
                                    className="inline-block size-1.5 rounded-full"
                                    style={{ background: t.color }}
                                    title={t.name}
                                  />
                                ))}
                              </span>
                            )}
                          </div>
                          <p className="truncate text-[10px] text-muted-foreground">
                            {[row.company, formatPhone(row.phone) || row.email, row.priceBookName ? `${row.priceBookName} prices` : null].filter(Boolean).join(" · ") || "—"}
                          </p>
                        </div>
                      </div>
                    </td>
                    {/* Stage + deal badge */}
                    <td className="py-2.5 pr-3">
                      <div className="flex flex-col gap-0.5">
                        <span className="text-xs capitalize text-muted-foreground">
                          {hasDeals && row.dealStage
                            ? row.dealStage.replaceAll("_", " ")
                            : row.stage.replaceAll("_", " ")}
                        </span>
                        {hasDeals && (
                          <span className="text-[10px] font-medium text-accent">
                            {row.dealCount} deal{row.dealCount > 1 ? "s" : ""}
                          </span>
                        )}
                      </div>
                    </td>
                    {/* Value */}
                    {!valueHidden && <td className="hidden py-2.5 pr-3 text-right sm:table-cell">
                      {val > 0 ? (
                        <span className="text-xs font-medium tabular-nums text-foreground">
                          {formatCurrencyINR(val)}
                        </span>
                      ) : (
                        <span className="text-xs text-muted-foreground/40">—</span>
                      )}
                    </td>}
                    {/* Owner */}
                    {!ownerHidden && <td className="hidden py-2.5 pr-3 md:table-cell">
                      {row.ownerName ? (
                        <span
                          className="inline-flex size-6 items-center justify-center rounded-full bg-surface-2 text-[10px] font-semibold text-muted-foreground"
                          title={row.ownerName}
                        >
                          {ownerInitials(row.ownerName)}
                        </span>
                      ) : (
                        <span className="text-[10px] text-danger/60">Unassigned</span>
                      )}
                    </td>}
                    {/* Follow-up */}
                    <td className="hidden py-2.5 pr-3 lg:table-cell">
                      <span className={cn("text-xs", fu.cls)}>
                        {fu.label}
                      </span>
                    </td>
                    {/* Last activity */}
                    <td className="py-2.5 pr-3 text-xs text-muted-foreground">
                      {row.lastActivityAt
                        ? formatRelativeTime(row.lastActivityAt)
                        : "—"}
                    </td>
                    {/* Quick actions */}
                    <td
                      className="py-2.5"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="flex items-center gap-1 sm:opacity-0 sm:transition-opacity sm:group-hover:opacity-100 sm:focus-within:opacity-100">
                        <button
                          type="button"
                          className="inline-flex size-7 items-center justify-center text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"
                          title="Chat"
                          aria-label={`Chat with ${name}`}
                          onClick={() => void openChat(row.contactId)}
                        >
                          <MessageCircle className="size-3.5" />
                        </button>
                        {canWrite && !showArchived && (
                          <button
                            className="inline-flex size-7 items-center justify-center text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"
                            type="button"
                            title="Archive"
                            aria-label={`Archive ${name}`}
                            onClick={() => { setSelectedIds(new Set([row.contactId])); setBulkAction("archive"); }}
                          >
                            <Archive className="size-3.5" />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* ── Floating bulk bar (leads-style) ── */}
      {canWrite && selectedIds.size > 0 && (
        <div className="fixed inset-x-0 bottom-4 z-50 mx-auto flex w-fit items-center gap-1 rounded-lg border border-border bg-surface px-3 py-1.5 shadow-xl">
          <span className="flex items-center gap-1.5 pr-2 text-xs">
            <span className="inline-flex size-5 items-center justify-center rounded bg-accent text-[10px] font-bold text-accent-foreground">
              {selectedIds.size}
            </span>
            <span className="text-muted-foreground">selected</span>
          </span>
          <div className="h-5 w-px bg-border" />
          {canAssign && (
            <button type="button" disabled={bulkUpdating} onClick={() => { setBulkAction("assign"); setBulkValue(""); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50">
              <User className="size-3" />Assign
            </button>
          )}
          {tagList.length > 0 && (
            <button type="button" disabled={bulkUpdating} onClick={() => { setBulkAction("tag"); setBulkValue(""); }} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50">
              <Tag className="size-3" />Tag
            </button>
          )}
          {!showArchived && (
            <button type="button" disabled={bulkUpdating} onClick={() => setBulkAction("archive")} className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-50">
              <Archive className="size-3" />Archive
            </button>
          )}
          <div className="h-5 w-px bg-border" />
          <button
            type="button"
            onClick={() => setSelectedIds(new Set())}
            className="inline-flex size-6 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"
          >
            <X className="size-3.5" />
          </button>
        </div>
      )}

      {/* ── Pagination ── */}
      {loadedPage && (
        <ListPager
          page={pages.page}
          perPage={perPage}
          shown={serverRows.length}
          total={loadedPage.total}
          noun={["customer", "customers"]}
          onPrev={pages.prev}
          onNext={() => { const last = serverRows.at(-1); if (last) pages.next(last.contactId); }}
        >
          <span className="text-[11px] text-muted-foreground">Per page</span>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className="inline-flex items-center gap-1 border border-border px-2 py-0.5 text-[11px] font-medium text-foreground hover:bg-surface-2">{perPage}</button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="min-w-0">
              {([10, 25, 50, 100] as const).map((n) => (
                <DropdownMenuItem key={n} onSelect={() => { setPerPage(n); try { localStorage.setItem("janus:customers:perPage", String(n)); } catch {} }} className={cn("text-xs", perPage === n && "font-semibold")}>{n}</DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </ListPager>
      )}

      <Dialog open={bulkAction !== null} onOpenChange={(open) => { if (!open) setBulkAction(null); }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {bulkAction === "assign" ? `Give ${selectedIds.size} customer${selectedIds.size === 1 ? "" : "s"} to` : bulkAction === "tag" ? `Tag ${selectedIds.size} customer${selectedIds.size === 1 ? "" : "s"}` : `Archive ${selectedIds.size} customer${selectedIds.size === 1 ? "" : "s"}?`}
            </DialogTitle>
            <DialogDescription>
              {bulkAction === "assign"
                ? "Their open leads, deals and follow-ups move to the person you choose."
                : bulkAction === "tag"
                  ? "The tag is added; tags they already have stay."
                  : "Archived customers leave the lists but keep all their leads, deals and history. Show Archived to bring one back."}
            </DialogDescription>
          </DialogHeader>
          {bulkAction === "assign" && (
            <Select value={bulkValue} onValueChange={setBulkValue}>
              <SelectTrigger aria-label="New owner"><SelectValue placeholder="Choose a person" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">Nobody yet</SelectItem>
                {(members.data ?? []).filter((m) => m.status === "active").map((m) => <SelectItem key={m.user_id} value={String(m.user_id)}>{m.name}</SelectItem>)}
              </SelectContent>
            </Select>
          )}
          {bulkAction === "tag" && (
            <Select value={bulkValue} onValueChange={setBulkValue}>
              <SelectTrigger aria-label="Tag"><SelectValue placeholder="Choose a tag" /></SelectTrigger>
              <SelectContent>{tagList.map((t) => <SelectItem key={t.id} value={t.id}>{t.name}</SelectItem>)}</SelectContent>
            </Select>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setBulkAction(null)}>Cancel</Button>
            <Button type="button" disabled={bulkUpdating || (bulkAction !== "archive" && !bulkValue)} onClick={() => void applyBulk()}>
              {bulkUpdating ? "Saving…" : bulkAction === "archive" ? "Archive" : "Apply"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {canWrite && (
        <AddCustomerDialog
          open={adding}
          onOpenChange={setAdding}
          onAdded={(id) => { pages.first(); reload(); setSelectedContactId(id); }}
          onOpenExisting={(id) => setSelectedContactId(id)}
        />
      )}
      <GuidedImport open={importing} onOpenChange={setImporting} object="customers" crmId={multiCrm && crmId ? crmId : null} onDone={() => { pages.first(); reload(); }} />

      {/* ── Detail drawer (resizable) ── */}
      <Sheet open={!!selectedContactId} onOpenChange={(open) => !open && setSelectedContactId(null)}>
        <SheetContent
          side="right"
          className="overflow-y-auto p-0"
          style={{ width: `min(${drawerWidth}px, 100vw)`, maxWidth: "100vw" }}
        >
          <div
            onPointerDown={startDrawerDrag}
            className="absolute inset-y-0 left-0 z-10 flex w-3 cursor-col-resize items-center justify-center hover:bg-accent/10 active:bg-accent/20 transition-colors"
            title="Drag to resize"
          >
            <GripVertical className="size-3.5 text-muted-foreground/50" />
          </div>
          {selectedContactId && (
            <CustomerDetailPanel
              contactId={selectedContactId}
              onBack={() => setSelectedContactId(null)}
              variant="drawer"
            />
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}
