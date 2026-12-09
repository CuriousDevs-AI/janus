"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, ArrowDown, ArrowUp, Download, Plus, Search } from "lucide-react";
import { toast } from "sonner";
import { useApi } from "@/lib/api/use-api";
import { apiFetch } from "@/lib/api/client";
import { PageHeader } from "@/components/shared/page-header";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ListPager } from "@/components/crm/list-paging";
import { CoIcon } from "@/components/crm/custom-objects/co-icon";
import { RecordFormDialog } from "@/components/crm/custom-objects/record-form";
import { inSentence, linkHref, shownValue, type CoField, type CoRecordPage, type CustomObject } from "@/lib/custom-objects";
import { formatDate, formatNumber } from "@/lib/format";

const PER_PAGE = 25;
const selectClass = "h-8 border border-input bg-surface px-2 text-xs text-foreground";

/** One custom object's records: search, filters, sorting, pages and a CSV or Excel file of what is shown. */
export function RecordsList({ objectKey }: { objectKey: string }) {
  const router = useRouter();
  const object = useApi<CustomObject>(`/custom-objects/${objectKey}`);
  const obj = object.data;
  const [q, setQ] = React.useState("");
  const [search, setSearch] = React.useState("");
  const [filters, setFilters] = React.useState<Record<string, string>>({});
  const [sort, setSort] = React.useState<{ by: string; dir: "asc" | "desc" }>({ by: "updated", dir: "desc" });
  const [page, setPage] = React.useState(1);
  const [adding, setAdding] = React.useState(false);
  const [exporting, setExporting] = React.useState(false);

  React.useEffect(() => {
    const timer = window.setTimeout(() => { setSearch(q.trim()); setPage(1); }, 300);
    return () => window.clearTimeout(timer);
  }, [q]);

  const query = React.useMemo(() => {
    const params = new URLSearchParams({ sort: sort.by, dir: sort.dir });
    if (search) params.set("q", search);
    for (const [key, value] of Object.entries(filters)) if (value) params.set(`f_${key}`, value);
    return params.toString();
  }, [search, filters, sort]);
  const records = useApi<CoRecordPage>(obj ? `/custom-objects/${objectKey}/records?${query}&page=${page}&size=${PER_PAGE}` : null);

  if (object.error) {
    return <div className="p-6"><p role="alert" className="text-sm text-danger">{object.error}</p></div>;
  }
  if (!obj) return <div className="p-6 text-sm text-muted-foreground">Loading…</div>;

  const primary = obj.fields.find((f) => f.key === obj.primaryField);
  const columns: CoField[] = obj.fields.filter((f) => f.key !== obj.primaryField && f.type !== "longtext").slice(0, 5);
  const filterable = obj.fields.filter((f) => f.type === "select" || f.type === "checkbox" || f.type === "multiselect").slice(0, 3);
  const canCreate = obj.access.includes("create");

  function sortBy(by: string) {
    setSort((s) => ({ by, dir: s.by === by && s.dir === "asc" ? "desc" : "asc" }));
    setPage(1);
  }
  function header(label: string, by: string) {
    const on = sort.by === by;
    return (
      <button type="button" onClick={() => sortBy(by)} className="inline-flex items-center gap-1 hover:text-foreground" aria-label={`Sort by ${label}`}>
        {label}{on && (sort.dir === "asc" ? <ArrowUp className="size-3" /> : <ArrowDown className="size-3" />)}
      </button>
    );
  }

  async function download(format: "csv" | "xlsx") {
    setExporting(true);
    try {
      const response = await apiFetch(`/custom-objects/${objectKey}/records/export?${query}&format=${format}`);
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.error?.message || "The export could not be made. Please try again.");
      }
      const blob = await response.blob();
      const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "")?.[1] || `janus-${objectKey}.${format}`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      URL.revokeObjectURL(url);
      const rows = response.headers.get("x-export-rows");
      const cut = response.headers.get("x-export-truncated");
      if (cut) toast.warning(`Exported the first ${formatNumber(Number(cut))} rows. Narrow the filters to export the rest.`);
      else toast.success(`Exported ${formatNumber(Number(rows ?? 0))} ${inSentence(obj!.plural)}`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "The export could not be made.");
    } finally {
      setExporting(false);
    }
  }

  const items = records.data?.items ?? [];
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title={<span className="inline-flex items-center gap-2"><CoIcon name={obj.icon} className="size-5 text-accent" />{obj.plural}</span>}
        description={obj.description || `Your company's own ${inSentence(obj.plural)}, kept in the CRM and linked to leads, deals and customers.`}
        actions={<>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="sm" variant="ghost" disabled={exporting} className="gap-1.5 text-muted-foreground hover:text-foreground">
                <Download className="size-3.5" />{exporting ? "Exporting…" : "Export"}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <p className="px-2 py-1.5 text-[11px] text-muted-foreground">Every matching {inSentence(obj.name)}, with these filters (up to 20,000)</p>
              <DropdownMenuItem onSelect={() => void download("csv")}>CSV (.csv)</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => void download("xlsx")}>Excel (.xlsx)</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {canCreate && <Button size="sm" onClick={() => setAdding(true)}><Plus className="size-3.5" />New {inSentence(obj.name)}</Button>}
        </>}
      />
      <div className="flex flex-wrap items-center gap-2 px-4 pb-3 sm:px-6">
        <div className="relative min-w-0 flex-1 basis-56">
          <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${inSentence(obj.plural)}`} className="h-8 pl-7" aria-label={`Search ${obj.plural}`} />
        </div>
        {filterable.map((field) => (
          <select key={field.key} className={selectClass} aria-label={`Filter by ${field.label}`} value={filters[field.key] ?? ""}
            onChange={(e) => { setFilters((f) => ({ ...f, [field.key]: e.target.value })); setPage(1); }}>
            <option value="">{field.label}: any</option>
            {field.type === "checkbox"
              ? <><option value="true">{field.label}: yes</option><option value="false">{field.label}: no</option></>
              : (field.options ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-4 sm:px-6">
        {records.error && <p role="alert" className="py-4 text-sm text-danger">{records.error}</p>}
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{header(primary?.label ?? "Name", "title")}</TableHead>
              {columns.map((f) => <TableHead key={f.key} className="hidden md:table-cell">{f.type === "lookup" ? f.label : header(f.label, f.key)}</TableHead>)}
              <TableHead className="text-right">{header("Updated", "updated")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((r) => (
              <TableRow key={r.id} className="cursor-pointer" onClick={() => router.push(`/records/${objectKey}/${r.id}?workspace=crm-sales`)}>
                <TableCell className="font-medium">
                  <Link href={`/records/${objectKey}/${r.id}?workspace=crm-sales`} className="hover:underline" onClick={(e) => e.stopPropagation()}>{r.title || `${obj.name} ${r.id}`}</Link>
                  {r.attention && <span title={r.attention} className="ml-1.5 inline-flex items-center gap-1 align-middle text-[11px] font-normal text-warning"><AlertTriangle className="size-3" aria-hidden />Needs attention</span>}
                </TableCell>
                {columns.map((f) => {
                  const link = r.links[f.key];
                  const href = link ? linkHref(link) : null;
                  const text = shownValue(f, r.values[f.key], link) || "—";
                  return (
                    <TableCell key={f.key} className="hidden max-w-[220px] truncate text-xs md:table-cell">
                      {href ? <Link href={href} className="text-accent hover:underline" onClick={(e) => e.stopPropagation()}>{text}</Link> : text}
                    </TableCell>
                  );
                })}
                <TableCell className="text-right text-xs text-muted-foreground">{formatDate(r.updatedAt)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        {!records.loading && items.length === 0 && (
          <p className="py-10 text-center text-sm text-muted-foreground">
            {search || Object.values(filters).some(Boolean) ? `No ${inSentence(obj.plural)} match.` : `No ${inSentence(obj.plural)} yet.`}
          </p>
        )}
      </div>
      <ListPager page={page} perPage={PER_PAGE} shown={items.length} total={records.data?.total ?? null}
        noun={[inSentence(obj.name), inSentence(obj.plural)]}
        onPrev={() => setPage((p) => Math.max(1, p - 1))} onNext={() => setPage((p) => p + 1)} />
      {adding && (
        <RecordFormDialog obj={obj} open onOpenChange={setAdding}
          onSaved={(rec) => { records.reload(); router.push(`/records/${objectKey}/${rec.id}?workspace=crm-sales`); }} />
      )}
    </div>
  );
}
