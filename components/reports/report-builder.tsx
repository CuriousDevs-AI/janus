"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { CalendarClock, Copy, Download, FileSpreadsheet, FileText, Folder, Lock, Pin, PinOff, Plus, Printer, Save, Search, Share2, Trash2, Users, X } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";
import { ReportView } from "@/components/ai/report-view";
import { PageHeader } from "@/components/shared/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  ATTACH_LABELS, blankSpec, chartProblem, CHART_LABELS, FREQUENCY_LABELS, SUMMARY_LABELS, VISIBILITY_LABELS,
  type Attach, type BuilderChart, type Catalog, type FieldInfo, type FilterOp, type Frequency, type Preset, type ReportFilter,
  type ReportSource, type ReportSpec, type ReportSummary, type RunOut, type SavedReport, type SummaryFn, type Visibility,
} from "@/lib/api/report-builder-types";

const BASE = "/crm/report-builder";
const NONE = "__none";
const SOURCES: ReportSource[] = ["leads", "deals", "customers", "activities", "quotes", "calls"];
const CHARTS: BuilderChart[] = ["table", "bar", "line", "pie", "funnel"];
const PRINT_STYLE = `@media print{body *{visibility:hidden!important}#report-print,#report-print *{visibility:visible!important}#report-print{position:absolute;left:0;top:0;width:100%}}`;

interface Meta { id: string | null; name: string; description: string; folder: string; visibility: Visibility }
const NEW_META: Meta = { id: null, name: "", description: "", folder: "", visibility: "private" };

function summaryKey(s: ReportSummary) {
  return s.fn === "count" ? "count" : `${s.fn}_${s.field}`;
}

/** The report builder: choose, see it live, save, share, schedule, pin, download and print. */
export function ReportBuilder() {
  const session = useSession();
  const router = useRouter();
  const params = useSearchParams();
  const catalog = useApi<Catalog>(`${BASE}/catalog`);
  const saved = useApi<SavedReport[]>(`${BASE}/reports`);
  const [spec, setSpec] = React.useState<ReportSpec>(() => blankSpec("deals"));
  const [meta, setMeta] = React.useState<Meta>(NEW_META);
  const [preview, setPreview] = React.useState<{ out?: RunOut; error?: string; loading: boolean }>({ loading: false });
  const [dialog, setDialog] = React.useState<"save" | "schedule" | null>(null);
  const [search, setSearch] = React.useState("");
  const loaded = React.useRef<string | null>(null);
  const cat = catalog.data;
  const current = saved.data?.find((r) => r.id === meta.id) ?? null;

  // A saved report (?report=), or a chat report opened here (?chat=), once the catalog is in.
  React.useEffect(() => {
    if (!cat) return;
    const reportId = params.get("report");
    const chat = params.get("chat");
    const key = reportId ? `r${reportId}` : chat ? `c${chat}${params.get("start") ?? ""}` : "new";
    if (loaded.current === key) return;
    if (reportId) {
      if (!saved.data) return;
      const found = saved.data.find((r) => r.id === reportId);
      loaded.current = key;
      if (!found) { toast.error("That report is not there any more, or it is not shared with you."); return; }
      // Applied after this render, as the URL is the source of which report is open.
      queueMicrotask(() => {
        setSpec({ ...blankSpec(found.spec.source, cat), ...found.spec });
        setMeta({ id: found.id, name: found.name, description: found.description, folder: found.folder, visibility: found.visibility });
      });
      return;
    }
    loaded.current = key;
    if (chat) {
      const start = params.get("start"), end = params.get("end");
      api<{ spec: ReportSpec }>(`${BASE}/from-chat`, { method: "POST", body: JSON.stringify({ kind: chat, period: start && end ? { label: params.get("label") ?? "", start, end } : null }) })
        .then(({ spec: found }) => { setSpec({ ...blankSpec(found.source, cat), ...found }); setMeta(NEW_META); toast.success("The chat's report is open here. Change it, then save it."); })
        .catch((err) => toast.error(message(err)));
      return;
    }
    queueMicrotask(() => setSpec((current) => (current.columns.length ? current : blankSpec(current.source, cat))));
  }, [cat, params, saved.data]);

  // The live preview, worked out on the server a moment after each change.
  const problem = chartProblem(spec);
  const body = React.useMemo(() => JSON.stringify({ spec, title: meta.name }), [spec, meta.name]);
  React.useEffect(() => {
    if (!cat || problem) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setPreview((p) => ({ ...p, loading: true }));
      api<RunOut>(`${BASE}/run`, { method: "POST", body, signal: controller.signal })
        .then((out) => setPreview({ out, loading: false }))
        .catch((err) => { if (!controller.signal.aborted) setPreview({ error: message(err), loading: false }); });
    }, 350);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [body, cat, problem]);

  const update = (patch: Partial<ReportSpec>) => setSpec((s) => ({ ...s, ...patch }));
  const open = (id: string | null) => router.replace(id ? `/reports?report=${id}` : "/reports");
  const startNew = () => { loaded.current = null; setMeta(NEW_META); open(null); if (cat) setSpec(blankSpec(spec.source, cat)); };

  async function save(next: Meta, asCopy: boolean) {
    const payload = JSON.stringify({ name: next.name, description: next.description, folder: next.folder, visibility: next.visibility, spec });
    try {
      const out = next.id && !asCopy
        ? await api<SavedReport>(`${BASE}/reports/${next.id}`, { method: "PUT", body: payload })
        : await api<SavedReport>(`${BASE}/reports`, { method: "POST", body: payload });
      toast.success(next.id && !asCopy ? "Report saved" : "Report saved to your list");
      setMeta({ id: out.id, name: out.name, description: out.description, folder: out.folder, visibility: out.visibility });
      loaded.current = `r${out.id}`;
      saved.reload();
      open(out.id);
      setDialog(null);
    } catch (err) {
      toast.error(message(err));
    }
  }

  async function duplicate(report: SavedReport) {
    try {
      const out = await api<SavedReport>(`${BASE}/reports/${report.id}/duplicate`, { method: "POST" });
      toast.success(`Copied as “${out.name}”, only for you`);
      saved.reload();
      loaded.current = null;
      open(out.id);
    } catch (err) { toast.error(message(err)); }
  }

  async function remove(report: SavedReport) {
    if (!window.confirm(`Delete “${report.name}”? ${report.visibility === "private" ? "" : "People it is shared with lose it too. "}Its emails stop.`)) return;
    try {
      await api(`${BASE}/reports/${report.id}`, { method: "DELETE" });
      toast.success("Report deleted");
      saved.reload();
      startNew();
    } catch (err) { toast.error(message(err)); }
  }

  // The file is made on the server from the report as this person's role sees it (their records,
  // without fields their role hides), with the period, filters in words and totals.
  const [downloading, setDownloading] = React.useState<"csv" | "pdf" | null>(null);
  async function download(format: "csv" | "pdf") {
    setDownloading(format);
    try {
      const response = await fetch(`/api/backend${BASE}/export?format=${format}`, { method: "POST", credentials: "same-origin", cache: "no-store", headers: { "Content-Type": "application/json" }, body });
      if (!response.ok) {
        const failed = await response.json().catch(() => null);
        throw new Error(failed?.error?.message || "The file could not be made. Please try again.");
      }
      const blob = await response.blob();
      const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "")?.[1] || `report.${format}`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "The file could not be made. Please try again.");
    } finally {
      setDownloading(null);
    }
  }

  async function pin(report: SavedReport) {
    try {
      await api(`${BASE}/reports/${report.id}/pin`, { method: "PUT", body: JSON.stringify({ pinned: !report.pinned }) });
      toast.success(report.pinned ? "Taken off your CRM Overview" : "Pinned to your CRM Overview");
      saved.reload();
    } catch (err) { toast.error(message(err)); }
  }

  const folders = React.useMemo(() => {
    const list = (saved.data ?? []).filter((r) => !search || `${r.name} ${r.folder} ${r.description}`.toLowerCase().includes(search.toLowerCase()));
    const out = new Map<string, SavedReport[]>();
    for (const r of list) out.set(r.folder || "", [...(out.get(r.folder || "") ?? []), r]);
    return [...out.entries()].sort(([a], [b]) => (a === "" ? 1 : b === "" ? -1 : a.localeCompare(b)));
  }, [saved.data, search]);
  const knownFolders = [...new Set((saved.data ?? []).map((r) => r.folder).filter(Boolean))];

  return (
    <div className="flex min-h-full flex-col">
      <style>{PRINT_STYLE}</style>
      <PageHeader
        title="Reports"
        description="Build your own report from leads, deals, customers, activities, quotes or calls: pick columns, filters, a period and how to group it, and see it as you go. Save it, share it, have it emailed, download it as CSV or PDF, or print it. Everyone sees only the records their role lets them see."
        actions={<Button onClick={startNew}><Plus className="size-4" />New report</Button>}
      />
      <div className="grid gap-4 px-4 pb-10 sm:px-6 lg:grid-cols-[260px_minmax(0,1fr)]">
        {/* Saved reports, by folder */}
        <aside className="flex flex-col gap-2 print:hidden" aria-label="Saved reports">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a saved report" className="h-8 pl-7 text-[13px]" aria-label="Find a saved report" />
          </div>
          {saved.error && <p role="alert" className="text-[12px] text-danger">{saved.error}</p>}
          {saved.loading && !saved.data && <p role="status" className="text-[12px] text-muted-foreground">Loading saved reports…</p>}
          {saved.data && saved.data.length === 0 && <p className="border border-dashed border-border px-3 py-3 text-[12px] text-muted-foreground">No saved reports yet. Build one on the right, then Save.</p>}
          {folders.map(([folder, reports]) => (
            <div key={folder || "none"} className="border border-border bg-surface">
              <p className="flex items-center gap-1.5 border-b border-border bg-surface-2 px-2.5 py-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground"><Folder className="size-3" aria-hidden />{folder || "Not in a folder"}</p>
              <ul>
                {reports.map((r) => (
                  <li key={r.id}>
                    <button type="button" onClick={() => { loaded.current = null; open(r.id); }} className={cn("flex w-full items-start gap-2 px-2.5 py-2 text-left text-[13px] hover:bg-surface-2", r.id === meta.id && "bg-accent/10")}>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium">{r.name}</span>
                        <span className="block truncate text-[11px] text-muted-foreground">{r.mine ? "Yours" : `By ${r.owner.name}`} · {VISIBILITY_LABELS[r.visibility]}{r.schedule ? " · emailed" : ""}</span>
                      </span>
                      {r.pinned && <Pin className="mt-0.5 size-3 shrink-0 text-accent" aria-label="Pinned to CRM Overview" />}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </aside>

        <div className="flex min-w-0 flex-col gap-3">
          {catalog.error && <p role="alert" className="text-sm text-danger">{catalog.error}</p>}
          {!cat && !catalog.error && <p role="status" className="text-sm text-muted-foreground">Loading…</p>}
          {cat && <>
            <BuilderForm cat={cat} spec={spec} update={update} setSpec={setSpec} />

            <div className="flex flex-wrap items-center gap-2 print:hidden">
              <div className="min-w-0 flex-1">
                <p className="truncate text-[14px] font-semibold">{meta.name || "Unsaved report"}</p>
                {current && <p className="truncate text-[11px] text-muted-foreground">
                  {current.mine ? "Yours" : `By ${current.owner.name}`} · {VISIBILITY_LABELS[current.visibility]}
                  {current.schedule && ` · emailed ${FREQUENCY_LABELS[current.schedule.frequency].toLowerCase()}`}
                  {current.schedule?.lastProblem && <span className="text-warning"> · {current.schedule.lastProblem}</span>}
                </p>}
              </div>
              {(!current || current.canEdit) && <Button size="sm" onClick={() => setDialog("save")}><Save className="size-3.5" />{current ? "Save" : "Save report"}</Button>}
              {current && <Button size="sm" variant="outline" onClick={() => void duplicate(current)}><Copy className="size-3.5" />Duplicate</Button>}
              {current?.canEdit && <Button size="sm" variant="outline" onClick={() => setDialog("schedule")}><CalendarClock className="size-3.5" />{current.schedule ? "Email schedule" : "Email it"}</Button>}
              {current && <Button size="sm" variant="outline" onClick={() => void pin(current)}>{current.pinned ? <><PinOff className="size-3.5" />Unpin</> : <><Pin className="size-3.5" />Pin to CRM Overview</>}</Button>}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="sm" variant="outline" disabled={!preview.out || Boolean(problem) || downloading !== null}><Download className="size-3.5" />{downloading ? "Preparing…" : "Download"}</Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <p className="max-w-60 px-2 py-1.5 text-[11px] text-muted-foreground">The whole report as your role sees it, with its period, filters and totals.</p>
                  <DropdownMenuItem onSelect={() => void download("csv")}><FileSpreadsheet className="size-3.5" />CSV, for a spreadsheet</DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => void download("pdf")}><FileText className="size-3.5" />PDF</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onSelect={() => window.print()}><Printer className="size-3.5" />Print this page</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              {current?.canEdit && <Button size="sm" variant="ghost" onClick={() => void remove(current)} aria-label="Delete report"><Trash2 className="size-3.5 text-danger" /></Button>}
            </div>

            <div id="report-print" aria-live="polite">
              {problem && <p className="border border-border bg-surface px-3 py-3 text-[13px] text-muted-foreground">{problem}</p>}
              {!problem && preview.error && <p role="alert" className="border border-danger/40 bg-danger/5 px-3 py-3 text-[13px] text-danger">{preview.error}</p>}
              {!problem && !preview.error && preview.out && <>
                <p className="mb-1 text-[11px] text-muted-foreground print:hidden">{preview.loading ? "Updating…" : `${preview.out.matched.toLocaleString("en-IN")} ${cat.sources[spec.source].toLowerCase()} match. Use Download above for a CSV or PDF of the whole report.`}</p>
                <ReportView key={`${spec.chart}-${preview.out.report.kind}`} report={preview.out.report} initialView={spec.chart === "table" ? "table" : "chart"} tall browserCsv={false} />
              </>}
              {!problem && !preview.error && !preview.out && <p role="status" className="text-[13px] text-muted-foreground">Working out the report…</p>}
            </div>
          </>}
        </div>
      </div>

      {dialog === "save" && cat && <SaveDialog meta={meta} current={current} folders={knownFolders} onClose={() => setDialog(null)} onSave={save} />}
      {dialog === "schedule" && current && cat && <ScheduleDialog report={current} cat={cat} me={session.user.id} onClose={() => setDialog(null)} onDone={() => { setDialog(null); saved.reload(); }} />}
    </div>
  );
}

// ── Choosing what the report shows ──
function BuilderForm({ cat, spec, update, setSpec }: { cat: Catalog; spec: ReportSpec; update: (p: Partial<ReportSpec>) => void; setSpec: (s: ReportSpec) => void }) {
  const fields = cat.fields[spec.source] ?? [];
  const byKey = new Map(fields.map((f) => [f.key, f]));
  const dateFields = fields.filter((f) => f.type === "date" || f.type === "datetime");
  const grouped = spec.groupBy.length > 0;
  const summaries = spec.summaries.length ? spec.summaries : grouped ? [{ fn: "count" as SummaryFn }] : [];
  const sortOptions: { value: string; label: string }[] = grouped
    ? [...spec.groupBy.map((g) => ({ value: g, label: byKey.get(g.split(":")[0])?.label ?? g })), ...summaries.map((s) => ({ value: summaryKey(s), label: s.fn === "count" ? "Count" : `${SUMMARY_LABELS[s.fn]} ${byKey.get(s.field ?? "")?.label.toLowerCase() ?? ""}` }))]
    : fields.map((f) => ({ value: f.key, label: f.label }));

  const setGroup = (index: number, value: string) => {
    const next = [...spec.groupBy];
    if (value === NONE) next.splice(index, 1);
    else next[index] = value;
    const groupBy = next.filter(Boolean).slice(0, 2);
    update({ groupBy, sort: null, chart: groupBy.length ? spec.chart : "table" });
  };

  return <section className="flex flex-col gap-3 border border-border bg-surface p-3 print:hidden" aria-label="Build the report">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <div className="flex flex-col gap-1">
        <Label className="text-[12px]">Source</Label>
        <Select value={spec.source} onValueChange={(v) => setSpec(blankSpec(v as ReportSource, cat))}>
          <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
          <SelectContent>{SOURCES.map((s) => <SelectItem key={s} value={s}>{cat.sources[s]}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1">
        <Label className="text-[12px]">Period by</Label>
        <Select value={spec.dateRange.field ?? cat.dateFields[spec.source]} onValueChange={(v) => update({ dateRange: { ...spec.dateRange, field: v } })}>
          <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
          <SelectContent>{dateFields.map((f) => <SelectItem key={f.key} value={f.key}>{f.label}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1">
        <Label className="text-[12px]">Period</Label>
        <Select value={spec.dateRange.preset} onValueChange={(v) => update({ dateRange: { ...spec.dateRange, preset: v as Preset } })}>
          <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
          <SelectContent>{(Object.keys(cat.presets) as Preset[]).map((p) => <SelectItem key={p} value={p}>{cat.presets[p]}</SelectItem>)}</SelectContent>
        </Select>
        {cat.fiscalYearStart === "04-01" && spec.dateRange.preset.endsWith("_fy") && <span className="text-[11px] text-muted-foreground">April to March</span>}
      </div>
      {spec.dateRange.preset === "custom" && <div className="flex flex-col gap-1">
        <Label className="text-[12px]">From and to</Label>
        <div className="flex gap-1">
          <Input type="date" className="h-8" aria-label="From" value={spec.dateRange.start ?? ""} onChange={(e) => update({ dateRange: { ...spec.dateRange, start: e.target.value || null } })} />
          <Input type="date" className="h-8" aria-label="To" value={spec.dateRange.end ?? ""} onChange={(e) => update({ dateRange: { ...spec.dateRange, end: e.target.value || null } })} />
        </div>
      </div>}
    </div>

    <Filters cat={cat} fields={fields} filters={spec.filters} onChange={(filters) => update({ filters })} />

    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {[0, 1].map((index) => {
        const value = spec.groupBy[index];
        if (index === 1 && !spec.groupBy[0]) return null;
        const name = value?.split(":")[0];
        const field = name ? byKey.get(name) : undefined;
        const isDate = field?.type === "date" || field?.type === "datetime";
        return <div key={index} className="flex flex-col gap-1">
          <Label className="text-[12px]">{index ? "Then by" : "Group by"}</Label>
          <div className="flex gap-1">
            <Select value={name ?? NONE} onValueChange={(v) => { const f = byKey.get(v); setGroup(index, v === NONE ? NONE : f && (f.type === "date" || f.type === "datetime") ? `${v}:month` : v); }}>
              <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>{index ? "Nothing more" : "No grouping (a list)"}</SelectItem>
                {fields.filter((f) => f.groupable && (f.key === name || !spec.groupBy.some((g) => g.split(":")[0] === f.key))).map((f) => <SelectItem key={f.key} value={f.key}>{f.label}</SelectItem>)}
              </SelectContent>
            </Select>
            {isDate && <Select value={value.split(":")[1] ?? "month"} onValueChange={(b) => setGroup(index, `${name}:${b}`)}>
              <SelectTrigger className="h-8 w-36" aria-label="By"><SelectValue /></SelectTrigger>
              <SelectContent>{Object.entries(cat.buckets).map(([k, label]) => <SelectItem key={k} value={k}>By {label}</SelectItem>)}</SelectContent>
            </Select>}
          </div>
        </div>;
      })}
      <div className="flex flex-col gap-1">
        <Label className="text-[12px]">Sort by</Label>
        <div className="flex gap-1">
          <Select value={spec.sort?.key ?? NONE} onValueChange={(v) => update({ sort: v === NONE ? null : { key: v, desc: spec.sort?.desc ?? true } })}>
            <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>{grouped ? "Natural order" : "Newest first"}</SelectItem>
              {sortOptions.map((o) => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}
            </SelectContent>
          </Select>
          {spec.sort && <Select value={spec.sort.desc ? "desc" : "asc"} onValueChange={(v) => update({ sort: { key: spec.sort!.key, desc: v === "desc" } })}>
            <SelectTrigger className="h-8 w-32" aria-label="Direction"><SelectValue /></SelectTrigger>
            <SelectContent><SelectItem value="desc">High to low</SelectItem><SelectItem value="asc">Low to high</SelectItem></SelectContent>
          </Select>}
        </div>
      </div>
      <div className="flex flex-col gap-1">
        <span className="text-[12px] font-medium">Show as</span>
        <div className="flex flex-wrap border border-border" role="group" aria-label="Show as">
          {CHARTS.map((c) => {
            const why = chartProblem({ ...spec, chart: c });
            return <button key={c} type="button" disabled={Boolean(why)} title={why ?? undefined} aria-pressed={spec.chart === c} onClick={() => update({ chart: c })}
              className={cn("flex-1 px-2 py-1 text-[12px] transition-colors disabled:cursor-not-allowed disabled:opacity-40", spec.chart === c ? "bg-accent/10 font-medium text-accent" : "text-muted-foreground hover:bg-surface-2")}>{CHART_LABELS[c]}</button>;
          })}
        </div>
      </div>
    </div>

    {grouped
      ? <Summaries fields={fields} summaries={summaries} onChange={(next) => update({ summaries: next, sort: null })} />
      : <Columns fields={fields} columns={spec.columns.length ? spec.columns : cat.defaults[spec.source]} onChange={(columns) => update({ columns })} />}
  </section>;
}

function Columns({ fields, columns, onChange }: { fields: FieldInfo[]; columns: string[]; onChange: (c: string[]) => void }) {
  return <fieldset className="flex flex-col gap-1">
    <legend className="text-[12px] font-medium">Columns <span className="font-normal text-muted-foreground">(in the order picked)</span></legend>
    <div className="flex flex-wrap gap-1.5">
      {fields.map((f) => {
        const on = columns.includes(f.key);
        return <button key={f.key} type="button" aria-pressed={on} onClick={() => onChange(on ? columns.filter((c) => c !== f.key) : [...columns, f.key].slice(0, 20))}
          className={cn("border px-2 py-0.5 text-[12px] transition-colors", on ? "border-accent bg-accent/10 text-accent" : "border-border text-muted-foreground hover:bg-surface-2")}>{f.label}</button>;
      })}
    </div>
  </fieldset>;
}

function Summaries({ fields, summaries, onChange }: { fields: FieldInfo[]; summaries: ReportSummary[]; onChange: (s: ReportSummary[]) => void }) {
  const figures = fields.filter((f) => f.summable);
  return <fieldset className="flex flex-col gap-1.5">
    <legend className="text-[12px] font-medium">Figures for each group</legend>
    <div className="flex flex-wrap gap-2">
      {summaries.map((s, index) => <div key={index} className="flex items-center gap-1 border border-border px-1.5 py-1">
        <Select value={s.fn} onValueChange={(fn) => { const next = [...summaries]; next[index] = fn === "count" ? { fn: "count" } : { fn: fn as SummaryFn, field: s.field ?? figures[0]?.key }; onChange(next); }}>
          <SelectTrigger className="h-7 w-28 text-[12px]" aria-label="Figure"><SelectValue /></SelectTrigger>
          <SelectContent>{(Object.keys(SUMMARY_LABELS) as SummaryFn[]).filter((fn) => fn === "count" || figures.length).map((fn) => <SelectItem key={fn} value={fn}>{SUMMARY_LABELS[fn]}</SelectItem>)}</SelectContent>
        </Select>
        {s.fn !== "count" && <Select value={s.field ?? ""} onValueChange={(field) => { const next = [...summaries]; next[index] = { ...s, field }; onChange(next); }}>
          <SelectTrigger className="h-7 w-36 text-[12px]" aria-label="Of"><SelectValue placeholder="of…" /></SelectTrigger>
          <SelectContent>{figures.map((f) => <SelectItem key={f.key} value={f.key}>{f.label}</SelectItem>)}</SelectContent>
        </Select>}
        {summaries.length > 1 && <button type="button" onClick={() => onChange(summaries.filter((_, i) => i !== index))} className="p-0.5 text-muted-foreground hover:text-danger" aria-label="Remove figure"><X className="size-3.5" /></button>}
      </div>)}
      {summaries.length < 6 && <Button type="button" size="sm" variant="outline" className="h-8" onClick={() => onChange([...summaries, figures[0] ? { fn: "sum", field: figures[0].key } : { fn: "count" }])}><Plus className="size-3.5" />Add a figure</Button>}
    </div>
    {figures.length === 0 && <p className="text-[11px] text-muted-foreground">This source has no amounts to add up; it can be counted.</p>}
  </fieldset>;
}

// ── Filters ──
function Filters({ cat, fields, filters, onChange }: { cat: Catalog; fields: FieldInfo[]; filters: ReportFilter[]; onChange: (f: ReportFilter[]) => void }) {
  const byKey = new Map(fields.map((f) => [f.key, f]));
  const set = (index: number, next: ReportFilter) => onChange(filters.map((f, i) => (i === index ? next : f)));
  return <fieldset className="flex flex-col gap-1.5">
    <legend className="text-[12px] font-medium">Filters <span className="font-normal text-muted-foreground">(all must match)</span></legend>
    {filters.map((flt, index) => {
      const field = byKey.get(flt.field) ?? fields[0];
      return <div key={index} className="flex flex-wrap items-center gap-1">
        <Select value={field.key} onValueChange={(key) => { const f = byKey.get(key)!; set(index, { field: key, op: f.ops[0], value: undefined }); }}>
          <SelectTrigger className="h-8 w-44" aria-label="Field"><SelectValue /></SelectTrigger>
          <SelectContent>{fields.map((f) => <SelectItem key={f.key} value={f.key}>{f.label}</SelectItem>)}</SelectContent>
        </Select>
        <Select value={flt.op} onValueChange={(op) => set(index, { ...flt, op: op as FilterOp, value: op === "between" ? ["", ""] : op === "in_period" ? "this_month" : flt.op === "between" || flt.op === "in_period" ? undefined : flt.value })}>
          <SelectTrigger className="h-8 w-40" aria-label="Condition"><SelectValue /></SelectTrigger>
          <SelectContent>{field.ops.map((op) => <SelectItem key={op} value={op}>{cat.ops[op]}</SelectItem>)}</SelectContent>
        </Select>
        <FilterValue cat={cat} field={field} filter={flt} onChange={(value) => set(index, { ...flt, value })} />
        <button type="button" onClick={() => onChange(filters.filter((_, i) => i !== index))} className="p-1 text-muted-foreground hover:text-danger" aria-label="Remove filter"><X className="size-3.5" /></button>
      </div>;
    })}
    {filters.length < 20 && <div><Button type="button" size="sm" variant="outline" className="h-8" onClick={() => fields[0] && onChange([...filters, { field: fields[0].key, op: fields[0].ops[0] }])}><Plus className="size-3.5" />Add a filter</Button></div>}
  </fieldset>;
}

function FilterValue({ cat, field, filter, onChange }: { cat: Catalog; field: FieldInfo; filter: ReportFilter; onChange: (v: unknown) => void }) {
  const op = filter.op;
  if (op === "empty" || op === "not_empty") return null;
  const value = filter.value;
  if (field.type === "bool") {
    return <Select value={value === false || value === "false" ? "false" : "true"} onValueChange={(v) => onChange(v === "true")}>
      <SelectTrigger className="h-8 w-24" aria-label="Value"><SelectValue /></SelectTrigger>
      <SelectContent><SelectItem value="true">Yes</SelectItem><SelectItem value="false">No</SelectItem></SelectContent>
    </Select>;
  }
  if (field.type === "enum" || field.type === "person") {
    const options = field.type === "person" ? [{ value: "me", label: "Me" }, ...cat.people] : field.options ?? [];
    const picked = Array.isArray(value) ? (value as string[]) : [];
    const label = picked.length === 0 ? "Pick…" : picked.map((v) => options.find((o) => o.value === v)?.label ?? v).join(", ");
    return <Popover>
      <PopoverTrigger asChild><Button type="button" variant="outline" size="sm" className="h-8 max-w-[16rem] justify-start truncate font-normal">{label}</Button></PopoverTrigger>
      <PopoverContent className="max-h-72 w-60 overflow-auto p-1">
        {options.map((o) => {
          const on = picked.includes(o.value);
          return <label key={o.value} className="flex cursor-pointer items-center gap-2 px-2 py-1.5 text-[13px] hover:bg-surface-2">
            <Checkbox checked={on} onCheckedChange={() => onChange(on ? picked.filter((v) => v !== o.value) : [...picked, o.value])} />{o.label}
          </label>;
        })}
      </PopoverContent>
    </Popover>;
  }
  const isDate = field.type === "date" || field.type === "datetime";
  if (isDate && op === "in_period") {
    const preset = typeof value === "string" ? value : "this_month";
    return <Select value={preset} onValueChange={onChange}>
      <SelectTrigger className="h-8 w-48" aria-label="Period"><SelectValue /></SelectTrigger>
      <SelectContent>{(Object.keys(cat.presets) as Preset[]).filter((p) => p !== "all" && p !== "custom").map((p) => <SelectItem key={p} value={p}>{cat.presets[p]}</SelectItem>)}</SelectContent>
    </Select>;
  }
  const kind = isDate ? "date" : field.type === "number" || field.type === "money" ? "number" : "text";
  if (op === "between") {
    const pair = Array.isArray(value) ? (value as string[]) : ["", ""];
    return <span className="flex items-center gap-1">
      <Input type={kind} className="h-8 w-36" aria-label="From" value={pair[0] ?? ""} onChange={(e) => onChange([e.target.value, pair[1] ?? ""])} />
      <span className="text-[12px] text-muted-foreground">and</span>
      <Input type={kind} className="h-8 w-36" aria-label="To" value={pair[1] ?? ""} onChange={(e) => onChange([pair[0] ?? "", e.target.value])} />
    </span>;
  }
  return <Input type={kind} className="h-8 w-48" aria-label="Value" placeholder={field.type === "money" ? "₹" : undefined} maxLength={200} value={typeof value === "string" || typeof value === "number" ? String(value) : ""} onChange={(e) => onChange(e.target.value)} />;
}

// ── Saving and scheduling ──
function SaveDialog({ meta, current, folders, onClose, onSave }: { meta: Meta; current: SavedReport | null; folders: string[]; onClose: () => void; onSave: (m: Meta, asCopy: boolean) => Promise<void> }) {
  const [draft, setDraft] = React.useState<Meta>(meta);
  const [busy, setBusy] = React.useState(false);
  const submit = async (asCopy: boolean) => { setBusy(true); await onSave(asCopy ? { ...draft, visibility: "private" } : draft, asCopy); setBusy(false); };
  return <Dialog open onOpenChange={(v) => !v && onClose()}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{current ? "Save report" : "Save this report"}</DialogTitle>
        <DialogDescription>Only the report&apos;s settings are saved. Whoever opens it sees the records their own role lets them see, at that moment.</DialogDescription>
      </DialogHeader>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void submit(false); }}>
        <div className="flex flex-col gap-1">
          <Label htmlFor="rb-name">Name</Label>
          <Input id="rb-name" required maxLength={120} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="Won deals by owner, this quarter" />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="rb-folder">Folder (optional)</Label>
          <Input id="rb-folder" list="rb-folders" maxLength={60} value={draft.folder} onChange={(e) => setDraft({ ...draft, folder: e.target.value })} placeholder="Monthly review" />
          <datalist id="rb-folders">{folders.map((f) => <option key={f} value={f} />)}</datalist>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="rb-desc">What it is for (optional)</Label>
          <Textarea id="rb-desc" rows={2} maxLength={500} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
        </div>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="text-sm font-medium">Who can open it</legend>
          {(Object.keys(VISIBILITY_LABELS) as Visibility[]).map((v) => <label key={v} className="flex cursor-pointer items-center gap-2 text-[13px]">
            <input type="radio" name="rb-visibility" className="accent-[var(--accent)]" checked={draft.visibility === v} onChange={() => setDraft({ ...draft, visibility: v })} />
            {v === "private" ? <Lock className="size-3.5 text-muted-foreground" aria-hidden /> : v === "team" ? <Users className="size-3.5 text-muted-foreground" aria-hidden /> : <Share2 className="size-3.5 text-muted-foreground" aria-hidden />}
            {VISIBILITY_LABELS[v]}
          </label>)}
          <p className="text-[11px] text-muted-foreground">My team: the people in your teams and those who manage you. Only you (or an admin, once shared) can change it.</p>
        </fieldset>
        <DialogFooter className="gap-2">
          {current && <Button type="button" variant="outline" disabled={busy || !draft.name.trim()} onClick={() => void submit(true)}>Save as a new report</Button>}
          <Button type="submit" disabled={busy || !draft.name.trim()}>{busy ? "Saving…" : "Save"}</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}

function ScheduleDialog({ report, cat, me, onClose, onDone }: { report: SavedReport; cat: Catalog; me: string; onClose: () => void; onDone: () => void }) {
  const [frequency, setFrequency] = React.useState<Frequency>(report.schedule?.frequency ?? "weekly");
  const [recipients, setRecipients] = React.useState<string[]>(report.schedule?.recipients ?? [me]);
  const [attach, setAttach] = React.useState<Attach>(report.schedule?.attach ?? "none");
  const [busy, setBusy] = React.useState(false);
  async function send(off: boolean) {
    setBusy(true);
    try {
      await api(`${BASE}/reports/${report.id}/schedule`, { method: "PUT", body: JSON.stringify(off ? { frequency: null } : { frequency, recipients, attach }) });
      toast.success(off ? "Emails stopped" : "Email schedule saved");
      onDone();
    } catch (err) { toast.error(message(err)); } finally { setBusy(false); }
  }
  return <Dialog open onOpenChange={(v) => !v && onClose()}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Email “{report.name}”</DialogTitle>
        <DialogDescription>Each person gets the report as their own role sees it on the day: a sales rep sees only their own records. The email has the first 25 rows and a link to the whole report, and can carry it as a CSV or PDF.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <Label>How often</Label>
          <Select value={frequency} onValueChange={(v) => setFrequency(v as Frequency)}>
            <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
            <SelectContent>{(Object.keys(FREQUENCY_LABELS) as Frequency[]).map((f) => <SelectItem key={f} value={f}>{FREQUENCY_LABELS[f]}</SelectItem>)}</SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label>Attach the report</Label>
          <Select value={attach} onValueChange={(v) => setAttach(v as Attach)}>
            <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
            <SelectContent>{(Object.keys(ATTACH_LABELS) as Attach[]).map((a) => <SelectItem key={a} value={a}>{ATTACH_LABELS[a]}</SelectItem>)}</SelectContent>
          </Select>
          {attach !== "none" && <p className="text-[11px] text-muted-foreground">Each person&apos;s file is made for their own role: only their records, without fields their role hides. Files over 10 MB are not attached; the email says so and links to the report.</p>}
        </div>
        <fieldset className="flex flex-col gap-1">
          <legend className="text-sm font-medium">Send to</legend>
          <div className="max-h-56 overflow-auto border border-border">
            {cat.members.map((m) => {
              const on = recipients.includes(m.value);
              return <label key={m.value} className="flex cursor-pointer items-center gap-2 px-2.5 py-1.5 text-[13px] hover:bg-surface-2">
                <Checkbox checked={on} onCheckedChange={() => setRecipients(on ? recipients.filter((r) => r !== m.value) : [...recipients, m.value])} />{m.label}{m.value === me && <Badge variant="outline" className="ml-auto">You</Badge>}
              </label>;
            })}
          </div>
        </fieldset>
        {report.schedule?.lastSentAt && <p className="text-[12px] text-muted-foreground">Last sent {formatDate(report.schedule.lastSentAt)}.{report.schedule.lastProblem ? ` ${report.schedule.lastProblem}` : ""}</p>}
      </div>
      <DialogFooter className="gap-2">
        {report.schedule && <Button type="button" variant="outline" disabled={busy} onClick={() => void send(true)}>Stop emails</Button>}
        <Button type="button" disabled={busy || recipients.length === 0} onClick={() => void send(false)}>{busy ? "Saving…" : "Save schedule"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** A pinned report on the CRM Overview: worked out for whoever is looking. */
export function PinnedReport({ report }: { report: SavedReport }) {
  const run = useApi<RunOut>(`${BASE}/reports/${report.id}/run`);
  return <div className="min-w-0">
    <div className="flex items-center justify-between gap-2">
      <p className="truncate text-[12px] font-medium text-muted-foreground">Pinned report</p>
      <Link href={`/reports?report=${report.id}`} className="text-[12px] text-accent hover:underline">Open in Reports</Link>
    </div>
    {run.error && <p role="alert" className="mt-2 text-[12px] text-danger">{run.error}</p>}
    {run.loading && !run.data && <p role="status" className="mt-2 text-[12px] text-muted-foreground">Working out “{report.name}”…</p>}
    {run.data && <ReportView report={run.data.report} initialView={report.spec.chart === "table" ? "table" : "chart"} />}
  </div>;
}
