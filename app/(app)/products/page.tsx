"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  Package, Plus, Pencil, Archive, RotateCcw, RefreshCw, Loader2, Boxes,
  LayoutGrid, List, Tag, Hash, MoreHorizontal, Eye, ChevronLeft, ChevronRight, ArrowLeft,
} from "lucide-react";
import { toast } from "sonner";
import { api, apiPage, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { StatTile, FilterChips, workspaceHref } from "@/components/shared/stat-tile";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { CrmProduct } from "@/lib/api/types";
import { CHECK_RATES, GST_RATES, toPaise } from "@/lib/api/quotes-types";
import { formatMoney, formatNumber } from "@/lib/format";
import { PageHeader } from "@/components/shared/page-header";
import { SearchInput } from "@/components/shared/search-input";
import { EmptyState } from "@/components/shared/empty-state";
import { formatCurrencyINR, cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

const UNITS = ["unit", "piece", "hour", "day", "month", "year", "kg", "litre", "metre", "sqft", "lot"];
const CATEGORIES = ["all", "in-house", "external", "service"] as const;
type ProductCategory = (typeof CATEGORIES)[number];
type ViewMode = "table" | "grid";

/** A catalogue price exactly, to the paisa: ₹185.50, ₹1,20,000. */
const price = (value: string | number) => formatMoney(value);

/** The price with GST, worked in paise and rounded to the paisa, as the quote does (crm/gst.py). */
function withTax(unitPrice: string, taxPct: string): number {
  return Math.round(toPaise(unitPrice) * (1 + (Number(taxPct) || 0) / 100)) / 100;
}

/** A GST rate as people write it: 18%, 0.25%. */
const rate = (taxPct: string) => `${formatNumber(Number(taxPct), { maximumFractionDigits: 2 })}%`;

function inferCategory(p: CrmProduct): "in-house" | "external" | "service" {
  const d = `${p.name} ${p.description}`.toLowerCase();
  if (["hour", "day", "month", "year"].includes(p.unit)) return "service";
  if (d.includes("[external]") || d.includes("third-party") || d.includes("reseller")) return "external";
  return "in-house";
}

function categoryBadge(cat: "in-house" | "external" | "service") {
  if (cat === "in-house") return <Badge variant="accent" className="text-[10px]">In-house</Badge>;
  if (cat === "external") return <Badge variant="warning" className="text-[10px]">External</Badge>;
  return <Badge variant="info" className="text-[10px]">Service</Badge>;
}

function useLocalView(): [ViewMode, (v: ViewMode) => void] {
  const [view, setView] = useState<ViewMode>(() => {
    try { return (localStorage.getItem("janus:products:view") as ViewMode) || "table"; } catch { return "table"; }
  });
  return [view, (v: ViewMode) => { setView(v); try { localStorage.setItem("janus:products:view", v); } catch {} }];
}

const PAGE_SIZE = 50;
type StatusFilter = "active" | "inactive" | "all";

interface ProductSummary {
  total: number;
  active: number;
  inactive: number;
  missingSku: number;
  missingHsn: number;
  averagePrice: string;
}

/** One page of the catalogue from the server, with how many match in all. */
function useProductPage(path: string) {
  const [state, setState] = useState<{ path: string; rows?: CrmProduct[]; total?: number | null; error?: string } | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);
  useEffect(() => {
    const controller = new AbortController();
    apiPage<CrmProduct>(path, { signal: controller.signal })
      .then(({ rows, total }) => { if (!controller.signal.aborted) setState({ path, rows, total }); })
      .catch((error) => { if (!controller.signal.aborted) setState((prev) => ({ path, rows: prev?.rows, total: prev?.total, error: message(error) })); });
    return () => controller.abort();
  }, [path, version]);
  return { rows: state?.rows, total: state?.total ?? null, error: state?.path === path ? state.error : undefined, loading: state?.path !== path, reload };
}

export default function ProductsPage() {
  return (
    <Suspense fallback={<div className="flex h-64 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>}>
      <Products />
    </Suspense>
  );
}

function Products() {
  const session = useSession();
  // The same rule as the server: people who run settings or approve discounts set the catalogue.
  const canWrite = can(session, "settings:manage") || can(session, "quotes:approve");
  const [status, setStatus] = useState<StatusFilter>("active");
  // Opened from an AI answer's "Based on", the page starts filtered to that product.
  const initialQuery = useSearchParams().get("q") ?? "";
  const [query, setQuery] = useState(initialQuery);
  const [search, setSearch] = useState(initialQuery.trim());
  const [page, setPage] = useState(0);
  const [editing, setEditing] = useState<Partial<CrmProduct> | null>(null);
  const [preview, setPreview] = useState<CrmProduct | null>(null);
  const [busy, setBusy] = useState(false);
  const [view, setView] = useLocalView();
  const [categoryFilter, setCategoryFilter] = useState<ProductCategory>("all");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  // Search waits for a pause in typing, then asks the server.
  useEffect(() => {
    const next = query.trim();
    if (next === search) return;
    const timer = setTimeout(() => { setSearch(next); setPage(0); setSelectedIds(new Set()); }, 300);
    return () => clearTimeout(timer);
  }, [query, search]);

  const params = new URLSearchParams({ status, limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) });
  if (search) params.set("q", search);
  if (categoryFilter !== "all") params.set("kind", categoryFilter);
  const products = useProductPage(`/products?${params.toString()}`);
  const summary = useApi<ProductSummary>("/products/summary");
  const reloadAll = () => { products.reload(); summary.reload(); };

  const filtered = products.rows ?? [];
  const total = products.total;
  const first = filtered.length ? page * PAGE_SIZE + 1 : 0;
  const last = page * PAGE_SIZE + filtered.length;
  const hasMore = total !== null ? last < total : filtered.length === PAGE_SIZE;
  const s = summary.data;

  // A new filter or search starts from the first page, with nothing selected.
  function refilter(apply: () => void) { apply(); setPage(0); setSelectedIds(new Set()); }
  function goTo(next: number) { setPage(next); setSelectedIds(new Set()); }

  const toggleSelect = (id: string) => setSelectedIds((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const allSelected = filtered.length > 0 && filtered.every((p) => selectedIds.has(p.id));

  async function save() {
    if (!editing) return;
    if (!editing.name?.trim()) { toast.error("Enter a product name"); return; }
    setBusy(true);
    try {
      if (editing.id) {
        await api(`/products/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify({ name: editing.name, sku: editing.sku || null, description: editing.description ?? "", unitPrice: editing.unitPrice ?? "0", taxPct: String(Number(editing.taxPct ?? 18)), hsn: editing.hsn?.trim() || null, unit: editing.unit ?? "unit" }),
        });
        toast.success("Product updated");
      } else {
        await api("/products", {
          method: "POST",
          body: JSON.stringify({ name: editing.name, sku: editing.sku || null, description: editing.description ?? "", unitPrice: editing.unitPrice ?? "0", taxPct: String(Number(editing.taxPct ?? 18)), hsn: editing.hsn?.trim() || null, unit: editing.unit ?? "unit" }),
        });
        toast.success("Product created");
      }
      setEditing(null);
      reloadAll();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggleActive(product: CrmProduct) {
    try {
      await api(`/products/${product.id}`, { method: "PATCH", body: JSON.stringify({ active: !product.active }) });
      toast.success(product.active ? "Product deactivated" : "Product reactivated");
      reloadAll();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function bulkToggle(active: boolean) {
    const ids = [...selectedIds];
    if (!ids.length) return;
    setBusy(true);
    try {
      // One request for the whole selection: all switch, or none do.
      const { updated } = await api<{ updated: number }>("/products/bulk-active", { method: "POST", body: JSON.stringify({ ids, active }) });
      const unchanged = ids.length - updated;
      toast.success(`${updated} product${updated !== 1 ? "s" : ""} ${active ? "activated" : "deactivated"}${unchanged > 0 ? ` (${unchanged} already ${active ? "active" : "inactive"})` : ""}`);
      setSelectedIds(new Set());
      reloadAll();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full flex-col">
      {/* The catalogue lives under Quote Settings → Products & prices. */}
      <div className="px-4 pt-4 sm:px-6"><Link href="/quotes/settings?workspace=crm-sales" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="size-3.5" /> Quote settings</Link></div>
      <PageHeader
        title="Products & Services"
        description="What you sell and quote: name, price, GST rate and HSN/SAC, picked on deals and quotes."
        actions={
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={reloadAll} aria-label="Refresh"><RefreshCw className="size-3.5" /></Button>
            {canWrite && (
              <Button size="sm" onClick={() => setEditing({ name: "", unit: "unit", unitPrice: "0", taxPct: "18", hsn: "", description: "" })}>
                <Plus className="size-3.5" /> Add Product
              </Button>
            )}
          </div>
        }
      />

      {/* Where stock lives: a plain word on the split between selling and stocking. */}
      <div className="mx-4 mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 border border-border bg-surface-2 px-3 py-2 text-xs text-muted-foreground md:mx-6">
        <Boxes className="size-3.5 shrink-0" aria-hidden />
        <span className="min-w-0 flex-1">
          This is your sales catalogue. Stock levels, warehouses, purchase orders and dispatches are kept in Operations.
          {!canWrite && " Only managers who approve discounts, or who run settings, change products and prices."}
        </span>
        <Link href={workspaceHref("operations-inventory", "products")} className="font-medium text-foreground underline-offset-2 hover:underline">
          Open Products &amp; Stock
        </Link>
      </div>

      {/* Summary: the whole catalogue, not just this page */}
      {s && s.total > 0 && (
        <div className="grid grid-cols-2 gap-2 px-4 pb-3 md:px-6 lg:grid-cols-4">
          <StatTile label="Products" value={String(s.total)} detail="In your catalogue" />
          <StatTile label="Active" value={String(s.active)} detail={`${s.inactive} inactive`} onSelect={() => refilter(() => setStatus("active"))} active={status === "active"} />
          <StatTile label="Average price" value={formatCurrencyINR(Number(s.averagePrice))} detail="Before GST, per unit" />
          <StatTile label="No HSN/SAC" value={String(s.missingHsn)} detail={s.missingHsn > 0 ? "Needed on a GST invoice" : "Every product has one"} tone={s.missingHsn > 0 ? "warning" : undefined} />
        </div>
      )}

      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 pb-3 md:px-6">
        <SearchInput value={query} onChange={setQuery} placeholder="Search name, SKU, HSN…" className="w-full sm:w-60" />
        <FilterChips<StatusFilter>
          label="Status"
          value={status}
          onChange={(v) => refilter(() => setStatus(v))}
          options={[
            { value: "active", label: "Active", count: s?.active },
            { value: "inactive", label: "Inactive", count: s?.inactive },
            { value: "all", label: "All", count: s?.total },
          ]}
        />
        <Select value={categoryFilter} onValueChange={(v) => refilter(() => setCategoryFilter(v as ProductCategory))}>
          <SelectTrigger className="h-8 w-36 text-xs"><SelectValue placeholder="All types" /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All types</SelectItem>
            <SelectItem value="in-house">In-house</SelectItem>
            <SelectItem value="external">External</SelectItem>
            <SelectItem value="service">Service</SelectItem>
          </SelectContent>
        </Select>
        <div className="flex rounded-lg border border-border bg-surface-2 p-0.5">
          <button type="button" onClick={() => setView("table")} className={cn("flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors", view === "table" ? "bg-surface shadow-sm text-foreground" : "text-muted-foreground hover:text-foreground")}><List className="size-3.5" /> Table</button>
          <button type="button" onClick={() => setView("grid")} className={cn("flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors", view === "grid" ? "bg-surface shadow-sm text-foreground" : "text-muted-foreground hover:text-foreground")}><LayoutGrid className="size-3.5" /> Grid</button>
        </div>
        {canWrite && selectedIds.size > 0 && (
          <div className="ml-auto flex items-center gap-2">
            <span className="text-xs font-medium">{selectedIds.size} selected</span>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => bulkToggle(true)}>Activate</Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => bulkToggle(false)}>Deactivate</Button>
          </div>
        )}
      </div>

      {products.error && <p role="alert" className="mx-6 mt-3 rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">{products.error}</p>}

      <div className="flex-1 overflow-auto px-4 py-4 md:px-6">
        {products.loading && !products.rows ? (
          <div className="flex h-40 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
        ) : filtered.length === 0 ? (
          <EmptyState
            icon={Package}
            title={search || categoryFilter !== "all" || status !== "active" ? "No products match your filters" : "No products yet"}
            description={search || categoryFilter !== "all" || status !== "active" ? "Try a different search, status or type." : "Add your products and services to use in deals and quotes. Products can be in-house manufactured, externally sourced or services billed by time."}
            action={
              canWrite && !query ? (
                <Button size="sm" onClick={() => setEditing({ name: "", unit: "unit", unitPrice: "0", taxPct: "18", hsn: "", description: "" })}>
                  <Plus className="size-3.5 mr-1" /> Add Product
                </Button>
              ) : undefined
            }
          />
        ) : view === "table" ? (
          <div className="rounded-xl border border-border bg-surface shadow-sm overflow-hidden">
            <Table>
              <TableHeader>
                <TableRow className="bg-surface-2">
                  {canWrite && <TableHead className="w-10"><Checkbox checked={allSelected} onCheckedChange={(c) => setSelectedIds(c ? new Set(filtered.map((p) => p.id)) : new Set())} /></TableHead>}
                  <TableHead>Product</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead>SKU</TableHead>
                  <TableHead className="text-right">Unit Price</TableHead>
                  <TableHead className="text-right">Tax %</TableHead>
                  <TableHead className="text-right">Price + Tax</TableHead>
                  <TableHead>Unit</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="w-14" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((p) => {
                  const cat = inferCategory(p);
                  const priceWithTax = withTax(p.unitPrice, p.taxPct);
                  return (
                    <TableRow key={p.id} className={cn("group", !p.active && "opacity-50", selectedIds.has(p.id) && "bg-accent-muted/30")}>
                      {canWrite && <TableCell><Checkbox checked={selectedIds.has(p.id)} onCheckedChange={() => toggleSelect(p.id)} /></TableCell>}
                      <TableCell>
                        <div>
                          <span className="font-medium">{p.name}</span>
                          {p.description && <p className="text-xs text-muted-foreground line-clamp-1 mt-0.5">{p.description}</p>}
                        </div>
                      </TableCell>
                      <TableCell>{categoryBadge(cat)}</TableCell>
                      <TableCell>
                        {p.sku ? <span className="text-xs font-mono bg-surface-2 rounded px-1.5 py-0.5">{p.sku}</span> : <span className="text-xs text-muted-foreground/50">—</span>}
                      </TableCell>
                      <TableCell className="text-right font-semibold tabular-nums">{price(p.unitPrice)}</TableCell>
                      <TableCell className="text-right tabular-nums text-muted-foreground">{rate(p.taxPct)}</TableCell>
                      <TableCell className="text-right tabular-nums text-xs text-muted-foreground">{price(priceWithTax)}</TableCell>
                      <TableCell><span className="capitalize text-xs text-muted-foreground">{p.unit}</span></TableCell>
                      <TableCell><Badge variant={p.active ? "success" : "neutral"}>{p.active ? "Active" : "Inactive"}</Badge></TableCell>
                      <TableCell>
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild><Button variant="ghost" size="sm" className="size-7 p-0 opacity-0 group-hover:opacity-100"><MoreHorizontal className="size-3.5" /></Button></DropdownMenuTrigger>
                          <DropdownMenuContent align="end">
                            <DropdownMenuItem onClick={() => setPreview(p)}><Eye className="size-3.5 mr-2" /> View</DropdownMenuItem>
                            {canWrite && <DropdownMenuItem onClick={() => setEditing(p)}><Pencil className="size-3.5 mr-2" /> Edit</DropdownMenuItem>}
                            {canWrite && <DropdownMenuItem onClick={() => toggleActive(p)}>{p.active ? <><Archive className="size-3.5 mr-2" /> Deactivate</> : <><RotateCcw className="size-3.5 mr-2" /> Reactivate</>}</DropdownMenuItem>}
                          </DropdownMenuContent>
                        </DropdownMenu>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {filtered.map((p) => {
              const cat = inferCategory(p);
              const priceWithTax = withTax(p.unitPrice, p.taxPct);
              return (
                <article key={p.id} className={cn("group flex flex-col rounded-xl border border-border bg-surface p-4 transition-all hover:shadow-md hover:border-border-strong", !p.active && "opacity-50")} onClick={() => setPreview(p)}>
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <h3 className="text-sm font-semibold leading-tight line-clamp-2">{p.name}</h3>
                      {p.description && <p className="text-xs text-muted-foreground line-clamp-2 mt-1">{p.description}</p>}
                    </div>
                    <div className="flex flex-col items-end gap-1 shrink-0">
                      {categoryBadge(cat)}
                      <Badge variant={p.active ? "success" : "neutral"} className="text-[9px]">{p.active ? "Active" : "Inactive"}</Badge>
                    </div>
                  </div>
                  <div className="mt-3 pt-3 border-t border-border/50">
                    <div className="flex items-baseline gap-1">
                      <span className="text-lg font-bold tabular-nums">{price(p.unitPrice)}</span>
                      <span className="text-[10px] text-muted-foreground">/{p.unit}</span>
                    </div>
                    <div className="flex items-center gap-3 mt-1.5 text-[11px] text-muted-foreground">
                      {Number(p.taxPct) > 0 && <span className="flex items-center gap-0.5"><Tag className="size-2.5" /> {rate(p.taxPct)} tax → {price(priceWithTax)}</span>}
                      {p.sku && <span className="flex items-center gap-0.5"><Hash className="size-2.5" /> {p.sku}</span>}
                    </div>
                  </div>
                  {canWrite && (
                    <div className="flex gap-1 mt-3 pt-2 border-t border-border/50">
                      <Button variant="ghost" size="sm" className="h-7 text-xs flex-1" onClick={(e) => { e.stopPropagation(); setEditing(p); }}><Pencil className="size-3" /> Edit</Button>
                      <Button variant="ghost" size="sm" className="h-7 text-xs flex-1" onClick={(e) => { e.stopPropagation(); toggleActive(p); }}>{p.active ? <><Archive className="size-3" /> Deactivate</> : <><RotateCcw className="size-3" /> Activate</>}</Button>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
        {(page > 0 || hasMore) && filtered.length > 0 && (
          <nav aria-label="Pages" className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <span className="tabular-nums">
              {total !== null ? `${first}–${last} of ${total}` : `${first}–${last}`}
            </span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={page === 0 || products.loading} onClick={() => goTo(page - 1)}><ChevronLeft className="size-3.5" /> Previous</Button>
              <Button size="sm" variant="outline" disabled={!hasMore || products.loading} onClick={() => goTo(page + 1)}>Next <ChevronRight className="size-3.5" /></Button>
            </div>
          </nav>
        )}
      </div>

      {/* Product Detail Dialog */}
      <Dialog open={preview !== null} onOpenChange={(v) => { if (!v) setPreview(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{preview?.name}</DialogTitle>
            <DialogDescription>Product details</DialogDescription>
          </DialogHeader>
          {preview && (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2">
                {categoryBadge(inferCategory(preview))}
                <Badge variant={preview.active ? "success" : "neutral"}>{preview.active ? "Active" : "Inactive"}</Badge>
                {preview.sku && <Badge variant="outline" className="font-mono">{preview.sku}</Badge>}
              </div>
              {preview.description && <p className="text-sm text-muted-foreground">{preview.description}</p>}
              <div className="grid grid-cols-2 gap-3">
                <div className="rounded-lg border border-border bg-surface-2 p-3">
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Unit Price</span>
                  <span className="mt-1 block text-lg font-bold tabular-nums">{price(preview.unitPrice)}</span>
                  <span className="text-xs text-muted-foreground">per {preview.unit}</span>
                </div>
                <div className="rounded-lg border border-border bg-surface-2 p-3">
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">With Tax</span>
                  <span className="mt-1 block text-lg font-bold tabular-nums">{price(withTax(preview.unitPrice, preview.taxPct))}</span>
                  <span className="text-xs text-muted-foreground">{rate(preview.taxPct)} GST</span>
                </div>
              </div>
            </div>
          )}
          <DialogFooter>
            {canWrite && preview && <Button variant="outline" onClick={() => { setEditing(preview); setPreview(null); }}>Edit</Button>}
            <Button variant="outline" onClick={() => setPreview(null)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Edit/Create Dialog */}
      <Dialog open={editing !== null} onOpenChange={(v) => { if (!v) setEditing(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{editing?.id ? "Edit Product" : "New Product"}</DialogTitle>
            <DialogDescription>{editing?.id ? "Update product details and pricing." : "Add a new product or service to your catalog."}</DialogDescription>
          </DialogHeader>
          {editing && (
            <div className="space-y-3">
              <div>
                <Label>Name *</Label>
                <Input value={editing.name ?? ""} onChange={(e) => setEditing({ ...editing, name: e.target.value })} placeholder="e.g. Cloud Hosting Plan" />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label>SKU</Label>
                  <Input value={editing.sku ?? ""} onChange={(e) => setEditing({ ...editing, sku: e.target.value })} placeholder="e.g. SKU-001" />
                </div>
                <div>
                  <Label>Unit</Label>
                  <Select value={editing.unit ?? "unit"} onValueChange={(v) => setEditing({ ...editing, unit: v })}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {UNITS.map((u) => <SelectItem key={u} value={u} className="capitalize">{u}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label>Unit Price (₹)</Label>
                  <Input type="number" value={editing.unitPrice ?? "0"} onChange={(e) => setEditing({ ...editing, unitPrice: e.target.value })} />
                </div>
                <div>
                  <Label htmlFor="product-gst">GST rate</Label>
                  <select
                    id="product-gst"
                    value={String(Number(editing.taxPct ?? 18))}
                    onChange={(e) => setEditing({ ...editing, taxPct: e.target.value })}
                    className="h-8 w-full border border-input bg-surface-2 px-2 text-sm"
                  >
                    {GST_RATES.map((r) => <option key={r} value={r}>{r}%{CHECK_RATES.has(r) ? " (check the current rate)" : ""}</option>)}
                  </select>
                  <p className="mt-1 text-[11px] text-muted-foreground">
                    {CHECK_RATES.has(String(Number(editing.taxPct ?? 18)))
                      ? "Most items moved off this rate on 22 Sep 2025. Check it still applies."
                      : "Since 22 Sep 2025 most goods and services are 5%, 18% or 40%."}
                  </p>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="product-hsn">HSN / SAC code</Label>
                  <Input
                    id="product-hsn"
                    inputMode="numeric"
                    placeholder="9403 (goods) or 998314 (services)"
                    value={editing.hsn ?? ""}
                    onChange={(e) => setEditing({ ...editing, hsn: e.target.value.replace(/\D/g, "").slice(0, 8) })}
                  />
                </div>
              </div>
              {editing.unitPrice && Number(editing.unitPrice) > 0 && Number(editing.taxPct) > 0 && (
                <div className="rounded-md bg-surface-2 px-3 py-2 text-xs text-muted-foreground">
                  Price with tax: <span className="font-semibold text-foreground">{price(withTax(String(editing.unitPrice), String(editing.taxPct ?? 0)))}</span>
                </div>
              )}
              <div>
                <Label>Description</Label>
                <Textarea value={editing.description ?? ""} onChange={(e) => setEditing({ ...editing, description: e.target.value })} rows={2} placeholder="Product details, specifications..." />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditing(null)}>Cancel</Button>
            <Button onClick={save} disabled={busy}>{busy ? "Saving..." : "Save"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
