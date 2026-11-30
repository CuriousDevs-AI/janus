"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Eye, FileCheck2, RefreshCw, Settings2, SlidersHorizontal } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can as allowed } from "@/lib/permissions";
import type { Quote, QuotePage, QuoteStatus, QuoteSummary } from "@/lib/api/quotes-types";
import { DELIVERY_LABEL, QUOTE_STATUS, formatDay, istToday, rupees } from "@/lib/api/quotes-types";
import { PageHeader } from "@/components/shared/page-header";
import { SearchInput } from "@/components/shared/search-input";
import { EmptyState } from "@/components/shared/empty-state";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useUrlFilters } from "@/lib/hooks/use-url-filters";
import { ExportMenu } from "@/components/crm/list-paging";

type Filter = "all" | QuoteStatus | "approval" | "viewed" | "expiring";
const FILTERS: [Filter, string][] = [
  ["all", "All"],
  ["draft", "Draft"],
  ["sent", "Sent"],
  ["accepted", "Accepted"],
  ["rejected", "Declined"],
  ["expired", "Expired"],
  ["cancelled", "Cancelled"],
  ["viewed", "Viewed, not answered"],
  ["expiring", "Expiring in 7 days"],
  ["approval", "Waiting for my approval"],
];

function query(filter: Filter, q: string, mine: boolean, cursor: string | null) {
  const p = new URLSearchParams({ limit: "50" });
  if (q.trim()) p.set("q", q.trim());
  if (mine) p.set("owner", "me");
  if (filter === "approval") p.set("awaiting", "my_approval");
  else if (filter === "viewed") p.set("viewed", "true");
  else if (filter === "expiring") p.set("expiring_days", "7");
  else if (filter !== "all") p.set("status", filter);
  if (cursor) p.set("cursor", cursor);
  return `/quotes?${p.toString()}`;
}

function StatusBits({ q }: { q: Quote }) {
  const meta = QUOTE_STATUS[q.status];
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <Badge variant={meta.tone}>{meta.label}</Badge>
      {q.approval.state === "pending" && <Badge variant="warning">Needs approval</Badge>}
      {q.status === "sent" && q.viewCount > 0 && <Badge variant="info"><Eye className="mr-1 size-3" />Viewed {q.viewCount}×</Badge>}
      {q.status === "sent" && q.delivery && q.viewCount === 0 && <span className="text-[11px] text-muted-foreground">{DELIVERY_LABEL[q.delivery] ?? q.delivery}</span>}
    </span>
  );
}

function validity(q: Quote, today: string) {
  if (!q.validUntil) return "No expiry";
  if ((q.status === "sent" || q.status === "draft") && q.validUntil < today) return `Past validity (${formatDay(q.validUntil)})`;
  return `Valid until ${formatDay(q.validUntil)}`;
}

// The filter, search and "only mine" are in the page link: shareable, and Back restores them.
const QUOTE_FILTERS = { show: "all", q: "", mine: "" };

export default function QuotesPage() {
  const session = useSession();
  const { filters, setFilters } = useUrlFilters(QUOTE_FILTERS);
  const filter = (FILTERS.some(([f]) => f === filters.show) ? filters.show : "all") as Filter;
  const setFilter = (show: Filter) => setFilters({ show });
  const mine = filters.mine === "1";
  const setMine = (on: boolean) => setFilters({ mine: on ? "1" : null });
  const term = filters.q;
  const [search, setSearch] = useState(filters.q);
  const [linkTerm, setLinkTerm] = useState(filters.q);
  if (linkTerm !== filters.q) { setLinkTerm(filters.q); setSearch(filters.q); }
  const [more, setMore] = useState<Quote[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const today = istToday();

  // Search on the server, a moment after typing stops.
  useEffect(() => {
    if (search.trim() === filters.q.trim()) return;
    const t = setTimeout(() => setFilters({ q: search.trim() }, { replace: true }), 300);
    return () => clearTimeout(t);
  }, [search, filters.q, setFilters]);
  const path = query(filter, term, mine, null);
  const page = useApi<QuotePage>(path);
  const summary = useApi<QuoteSummary>("/quotes/summary");
  const [seen, setSeen] = useState(path);
  if (seen !== path) {
    setSeen(path);
    setMore([]);
    setCursor(null);
  }
  const rows = [...(page.data?.items ?? []), ...more];
  const next = more.length ? cursor : page.data?.nextCursor ?? null;
  const filtered = filter !== "all" || term.trim() !== "" || mine;
  const canApprove = allowed(session, "quotes:approve");
  const canConfigure = allowed(session, "settings:manage");
  const exportStatus = filter !== "all" && filter !== "approval" && filter !== "viewed" && filter !== "expiring" ? `&status=${filter}` : "";
  const exportQuery = `${term.trim() ? `q=${encodeURIComponent(term.trim())}` : ""}${mine ? "&owner=me" : ""}${exportStatus}`.replace(/^&/, "");

  async function loadMore() {
    if (!next) return;
    setLoadingMore(true);
    setMoreError(null);
    try {
      const data = await api<QuotePage>(query(filter, term, mine, next));
      setMore((m) => [...m, ...data.items]);
      setCursor(data.nextCursor);
    } catch (e) {
      setMoreError(message(e));
    } finally {
      setLoadingMore(false);
    }
  }

  const s = summary.data;
  const stats: [string, string, string][] = s
    ? [
        ["Open offers", rupees(s.openValue), `${s.openCount} sent, awaiting an answer`],
        ["Accepted this month", rupees(s.acceptedThisMonthValue), `${s.acceptedThisMonthCount} quote${s.acceptedThisMonthCount === 1 ? "" : "s"}`],
        ["Win rate", s.winRatePct === null ? "—" : `${s.winRatePct}%`, "Answered in the last 90 days"],
        ["Days to accept", s.avgDaysToAccept === null ? "—" : String(s.avgDaysToAccept), s.expiringSoon ? `${s.expiringSoon} expiring this week` : "From sending to yes"],
      ]
    : [];

  const filterChips = (
    <div className="flex flex-wrap gap-1.5">
      {FILTERS.filter(([f]) => f !== "approval" || canApprove).map(([f, label]) => (
        <button
          key={f}
          type="button"
          onClick={() => { setFilter(f); setFiltersOpen(false); }}
          className={cn(
            "border px-2.5 py-1 text-xs font-medium transition-colors",
            filter === f ? "border-accent bg-accent-muted text-accent" : "border-border bg-surface text-muted-foreground hover:text-foreground",
          )}
        >
          {label}
          {f === "approval" && s?.awaitingMyApproval ? ` (${s.awaitingMyApproval})` : ""}
        </button>
      ))}
      <button
        type="button"
        onClick={() => setMine(!mine)}
        className={cn("border px-2.5 py-1 text-xs font-medium", mine ? "border-accent bg-accent-muted text-accent" : "border-border bg-surface text-muted-foreground")}
        aria-pressed={mine}
      >
        Only mine
      </button>
    </div>
  );

  return (
    <div className="flex h-full min-w-0 flex-col">
      <PageHeader
        title="Quotes"
        description="Priced offers with GST, made from deals, sent from Janus and accepted online."
        actions={
          <>
            <ExportMenu kind="quotes" query={exportQuery} />
            <Button size="sm" variant="secondary" asChild><Link href="/deals?workspace=crm-sales">Open deals</Link></Button>
            {canConfigure && <Button size="sm" variant="secondary" asChild><Link href="/quotes/settings?workspace=crm-sales" aria-label="Quote settings"><Settings2 className="size-3.5" /></Link></Button>}
            <Button size="sm" variant="secondary" onClick={() => { page.reload(); summary.reload(); }} aria-label="Refresh"><RefreshCw className="size-3.5" /></Button>
          </>
        }
      />

      {stats.length > 0 && (
        <div className="flex gap-2 overflow-x-auto px-4 pb-3 sm:grid sm:grid-cols-4 sm:px-6">
          {stats.map(([title, value, detail]) => (
            <div key={title} className="min-w-[170px] shrink-0 border border-border bg-surface p-3">
              <p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</p>
              <p className="mt-1 truncate text-lg font-bold tabular-nums">{value}</p>
              <p className="truncate text-[11px] text-muted-foreground">{detail}</p>
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 pb-3 sm:px-6">
        <SearchInput value={search} onChange={setSearch} placeholder="Number, customer, deal or owner" className="w-full sm:w-72" />
        <div className="hidden lg:block">{filterChips}</div>
        <Button size="sm" variant="secondary" className="gap-1.5 lg:hidden" onClick={() => setFiltersOpen(true)}>
          <SlidersHorizontal className="size-3.5" /> {filter === "all" && !mine ? "Filters" : FILTERS.find(([f]) => f === filter)?.[1] ?? "Filters"}
        </Button>
      </div>
      <Dialog open={filtersOpen} onOpenChange={setFiltersOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Show quotes</DialogTitle></DialogHeader>
          {filterChips}
        </DialogContent>
      </Dialog>

      <div className="flex-1 overflow-auto px-4 py-4 sm:px-6">
        {page.error && !page.data ? (
          <EmptyState icon={FileCheck2} title="Couldn't load quotes" description={page.error} action={<Button size="sm" onClick={page.reload}>Retry</Button>} />
        ) : !page.data ? (
          <p className="text-sm text-muted-foreground" role="status">Loading quotes…</p>
        ) : rows.length === 0 ? (
          filtered ? (
            <EmptyState icon={FileCheck2} title="No quotes match" description="Try another search or filter." action={<Button size="sm" variant="secondary" onClick={() => { setSearch(""); setFilters({ show: null, q: null, mine: null }); }}>Clear filters</Button>} />
          ) : (
            <EmptyState icon={FileCheck2} title="Quotes are made from a deal" description="Add what you are selling on a deal's Pricing tab, then make a quote from its Quotes tab." action={<Button size="sm" asChild><Link href="/deals?workspace=crm-sales">Open deals</Link></Button>} />
          )
        ) : (
          <>
            <p className="mb-2 text-xs text-muted-foreground">{page.data.total} quote{page.data.total === 1 ? "" : "s"}</p>
            {/* Phone: cards. */}
            <ul className="space-y-2 md:hidden">
              {rows.map((q) => (
                <li key={q.id}>
                  <Link href={`/quotes/${q.id}?workspace=crm-sales`} className="block border border-border bg-surface p-3 active:bg-surface-2">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-semibold">{q.number}{q.version > 1 && <span className="ml-1 text-xs font-normal text-muted-foreground">Rev {q.version}</span>}</p>
                        <p className="truncate text-xs text-muted-foreground">{q.customerCompany || q.customerName || "Customer"}{q.dealName ? ` · ${q.dealName}` : ""}</p>
                      </div>
                      <p className="shrink-0 text-sm font-semibold tabular-nums">{rupees(q.total)}</p>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                      <StatusBits q={q} />
                      <span className="text-[11px] text-muted-foreground">{validity(q, today)}</span>
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
            {/* Wider screens: a table. */}
            <div className="hidden overflow-x-auto border border-border bg-surface md:block">
              <Table>
                <TableHeader>
                  <TableRow className="bg-surface-2">
                    <TableHead>Quote</TableHead>
                    <TableHead>Customer · deal</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Validity</TableHead>
                    <TableHead>Owner</TableHead>
                    <TableHead className="text-right">Taxable</TableHead>
                    <TableHead className="text-right">Total</TableHead>
                    <TableHead>Invoice</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map((q) => (
                    <TableRow key={q.id} className="cursor-pointer hover:bg-surface-2">
                      <TableCell className="font-medium">
                        <Link href={`/quotes/${q.id}?workspace=crm-sales`} className="hover:underline">{q.number}</Link>
                        {q.version > 1 && <span className="ml-1 text-xs text-muted-foreground">Rev {q.version}</span>}
                      </TableCell>
                      <TableCell className="max-w-[260px]">
                        <p className="truncate">{q.customerCompany || q.customerName || "—"}</p>
                        {q.dealName && <Link href={`/deals/${q.dealId}?workspace=crm-sales`} className="block truncate text-xs text-muted-foreground hover:underline">{q.dealName}</Link>}
                      </TableCell>
                      <TableCell><StatusBits q={q} /></TableCell>
                      <TableCell className="text-xs text-muted-foreground">{validity(q, today)}</TableCell>
                      <TableCell className="text-xs">{q.ownerName ?? "—"}</TableCell>
                      <TableCell className="text-right tabular-nums">{rupees(q.taxable)}</TableCell>
                      <TableCell className="text-right font-medium tabular-nums">{rupees(q.total)}</TableCell>
                      <TableCell className="text-xs">
                        {q.invoiceNumber ? <Link href={`/workspace/finance-accounting?view=receivables&workspace=finance-accounting&q=${encodeURIComponent(q.invoiceNumber)}`} className="text-success hover:underline" title="Open this invoice in Finance">{q.invoiceNumber}</Link> : q.allowedActions.includes("invoice") ? <Link href={`/quotes/${q.id}?workspace=crm-sales`} className="text-accent hover:underline">Raise invoice</Link> : "—"}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
            {next && (
              <div className="mt-3 flex flex-col items-center gap-1">
                <Button size="sm" variant="secondary" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? "Loading…" : "Show more"}</Button>
                {moreError && <p role="alert" className="text-xs text-danger">{moreError}</p>}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
