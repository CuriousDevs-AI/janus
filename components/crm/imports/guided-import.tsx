"use client";

import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, Download, FileSpreadsheet, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { api, apiFetch, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import {
  WORKING,
  type DataImport,
  type DataImportDetail,
  type ImportCatalog,
  type ImportIssue,
  type ImportObject,
} from "@/lib/api/imports-types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { cn } from "@/lib/utils";
import { formatDate, formatNumber } from "@/lib/format";

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";
const n = (value: number) => formatNumber(value);

/** Saves the error report the API made (rows that failed or were skipped, with their cells). */
export async function downloadReport(importId: string) {
  const response = await apiFetch(`/imports/${importId}/errors`);
  if (!response.ok) throw new Error("Could not download the report. Try again.");
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `janus-import-${importId}-report.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

/**
 * The guided importer: choose a file (or open an import fetched from another CRM), check the
 * columns Janus guessed, run the dry run, map owners and stages, import in the background and,
 * if needed, undo the whole import. Everything heavy runs on the server; this follows along.
 */
export function GuidedImport({
  open,
  onOpenChange,
  system = "generic",
  object,
  crmId,
  importId,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  system?: string;
  object?: ImportObject;
  crmId?: string | null;
  importId?: string | null;
  onDone?: () => void;
}) {
  const catalog = useApi<ImportCatalog>(open ? "/imports/catalog" : null);
  const crms = useApi<CrmWorkspace[]>(open ? "/crm-workspaces" : null);
  // An import made here (an upload) or the one the caller opened (from the history).
  const [made, setMade] = useState<string | null>(null);
  const current = made ?? importId ?? null;
  const [loaded, setLoaded] = useState<DataImportDetail | null>(null);
  const detail = loaded && loaded.id === current ? loaded : null;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);

  // Follow the import while the server works on it.
  useEffect(() => {
    if (!open || !current) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const next = await api<DataImportDetail>(`/imports/${current}`);
        if (stop) return;
        setLoaded(next);
        if (WORKING.includes(next.status)) timer = setTimeout(() => void load(), 1500);
      } catch (e) {
        if (!stop) setError(message(e));
      }
    };
    void load();
    return () => { stop = true; if (timer) clearTimeout(timer); };
  }, [open, current, tick]);

  // After any change the server moves the import on; follow it again from there.
  const refresh = (next: DataImportDetail | DataImport) => {
    setError("");
    setMade(next.id);
    setTick((t) => t + 1);
  };

  function close(next: boolean) {
    if (!next) {
      if (detail && ["completed", "completed_with_errors", "undone", "cancelled"].includes(detail.status)) onDone?.();
      setError("");
      setLoaded(null);
      setMade(null);
    }
    onOpenChange(next);
  }

  const spec = catalog.data?.systems.find((s) => s.key === (detail?.system ?? system));
  const title = detail ? `Import from ${detail.systemName}` : `Import from ${spec?.name ?? "a file"}`;

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {detail
              ? `${detail.fileName}${detail.crmName ? ` · into ${detail.crmName}` : ""} · ${detail.statusLabel}`
              : `CSV or Excel, up to ${n(catalog.data?.maxRows ?? 200000)} rows. Nothing is written until you have checked the dry run, and the whole import can be undone for ${catalog.data?.undoDays ?? 7} days.`}
          </DialogDescription>
        </DialogHeader>

        {/* After the workspaces are known: a file is uploaded as soon as it is chosen, into the one shown. */}
        {!current && catalog.data && !crms.loading && (
          <Choose
            catalog={catalog.data}
            crms={(crms.data ?? []).filter((c) => c.active)}
            system={system}
            object={object}
            crmId={crmId ?? null}
            busy={busy}
            onUpload={async (args) => {
              setBusy(true);
              setError("");
              try {
                const params = new URLSearchParams({ system: args.system, object: args.object, fileName: args.file.name.slice(0, 200) });
                if (args.crmId) params.set("crmId", args.crmId);
                const xlsx = /\.xls[xm]$/i.test(args.file.name);
                const made = await api<DataImport>(`/imports?${params.toString()}`, {
                  method: "POST",
                  headers: { "Content-Type": xlsx ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" : "text/csv" },
                  body: args.file,
                });
                refresh(made);
              } catch (e) {
                setError(message(e));
              } finally {
                setBusy(false);
              }
            }}
          />
        )}
        {current && !detail && !error && <p role="status" className="py-6 text-center text-sm text-muted-foreground">Loading…</p>}
        {detail && <Body detail={detail} onChanged={refresh} setError={setError} />}
        {error && <p role="alert" className="mt-2 text-xs text-danger">{error}</p>}
        {(!detail || !["mapping", "ready"].includes(detail.status)) && (
          <DialogFooter>
            <Button variant="secondary" onClick={() => close(false)}>{detail && WORKING.includes(detail.status) ? "Close (it keeps running)" : "Close"}</Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Choose({
  catalog,
  crms,
  system,
  object,
  crmId,
  busy,
  onUpload,
}: {
  catalog: ImportCatalog;
  crms: CrmWorkspace[];
  system: string;
  object?: ImportObject;
  crmId: string | null;
  busy: boolean;
  onUpload: (args: { system: string; object: ImportObject; crmId: string | null; file: File }) => Promise<void>;
}) {
  const [from, setFrom] = useState(system);
  const spec = catalog.systems.find((s) => s.key === from) ?? catalog.systems[0];
  const [picked, setWhat] = useState<ImportObject>(object ?? spec.defaultObject);
  const what = spec.objects.includes(picked) ? picked : spec.defaultObject;
  const [crm, setCrm] = useState(crmId ?? crms.find((c) => c.isDefault)?.id ?? crms[0]?.id ?? "");
  const labels = Object.fromEntries(catalog.objects.map((o) => [o.key, o.label]));
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="grid gap-1.5">
          <Label htmlFor="import-from">Where the file comes from</Label>
          <select id="import-from" className={selectClass} value={from} onChange={(e) => setFrom(e.target.value)}>
            {catalog.systems.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
          </select>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="import-what">What is in it</Label>
          <select id="import-what" className={selectClass} value={what} onChange={(e) => setWhat(e.target.value as ImportObject)}>
            {spec.objects.map((o) => <option key={o} value={o}>{labels[o]}</option>)}
          </select>
        </div>
        {crms.length > 1 && (
          <div className="grid gap-1.5">
            <Label htmlFor="import-crm">Into</Label>
            <select id="import-crm" className={selectClass} value={crm} onChange={(e) => setCrm(e.target.value)}>
              {crms.map((c) => <option key={c.id} value={c.id}>{c.name}{c.isDefault ? " (default)" : ""}</option>)}
            </select>
          </div>
        )}
      </div>
      {spec.exportSteps.length > 0 && (
        <div className="border border-border bg-surface-2 p-3">
          <p className="mb-1 text-xs font-medium">Getting the file out of {spec.name}</p>
          <ol className="list-decimal space-y-0.5 pl-4 text-xs text-muted-foreground">
            {spec.exportSteps.map((step) => <li key={step}>{step}</li>)}
          </ol>
        </div>
      )}
      <label className={cn("flex cursor-pointer flex-col items-center gap-2 border border-dashed border-border p-8 text-center hover:bg-surface-2/50", busy && "pointer-events-none opacity-60")}>
        {busy ? <Loader2 className="size-6 animate-spin text-accent" /> : <FileSpreadsheet className="size-6 text-muted-foreground" />}
        <span className="text-sm font-medium">{busy ? "Uploading…" : "Choose a CSV or Excel file"}</span>
        <span className="text-xs text-muted-foreground">Up to {n(catalog.maxRows)} rows and {Math.round(catalog.maxBytes / 1048576)} MB. Column names in English or Hindi are fine.</span>
        <input
          type="file"
          accept=".csv,.xlsx,.xlsm,.txt,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          className="sr-only"
          disabled={busy}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (!file) return;
            if (file.size > catalog.maxBytes) { toast.error("The file is larger than 50 MB. Split it and import each part."); return; }
            void onUpload({ system: from, object: what, crmId: crm || null, file });
          }}
        />
      </label>
    </div>
  );
}

function Body({ detail, onChanged, setError }: { detail: DataImportDetail; onChanged: (d: DataImportDetail | DataImport) => void; setError: (m: string) => void }) {
  if (["analysing", "fetching", "previewing"].includes(detail.status)) {
    const words = detail.status === "analysing" ? "Reading the file…" : detail.status === "previewing" ? "Checking every row (nothing is written yet)…" : detail.fetchNote || "Fetching…";
    return (
      <div className="flex flex-col items-center gap-3 py-8 text-sm">
        <Loader2 className="size-6 animate-spin text-accent" />
        <p>{words}</p>
        <p className="text-xs text-muted-foreground">You can close this; it keeps going and shows in the import history.</p>
      </div>
    );
  }
  if (detail.status === "mapping" || detail.status === "ready") return <Review detail={detail} onChanged={onChanged} setError={setError} />;
  return <Result detail={detail} onChanged={onChanged} setError={setError} />;
}

function Review({ detail, onChanged, setError }: { detail: DataImportDetail; onChanged: (d: DataImportDetail | DataImport) => void; setError: (m: string) => void }) {
  const catalog = useApi<ImportCatalog>("/imports/catalog");
  const fieldsFor = useMemo(() => Object.fromEntries((catalog.data?.objects ?? []).map((o) => [o.key, o.fields])), [catalog.data]);
  const [mappings, setMappings] = useState(() => detail.parts.map((p) => ({ ...p.mapping })));
  const [dedupe, setDedupe] = useState(detail.options.dedupe ?? "merge");
  const [defaultOwner, setDefaultOwner] = useState(detail.options.defaultOwnerId ?? "me");
  const [customerStage, setCustomerStage] = useState(detail.options.customerStage ?? "converted");
  const [ownerMap, setOwnerMap] = useState<Record<string, string>>(detail.options.ownerMap ?? {});
  const [stageMap, setStageMap] = useState<Record<string, Record<string, string>>>(detail.options.stageMap ?? {});
  const [dirty, setDirty] = useState(detail.status === "mapping");
  const [busy, setBusy] = useState(false);
  const [issues, setIssues] = useState<ImportIssue[] | null>(null);
  const ready = detail.status === "ready";
  const total = detail.preview.reduce((sum, p) => sum + p.created + p.merged, 0);

  useEffect(() => {
    if (!ready) return;
    api<ImportIssue[]>(`/imports/${detail.id}/issues?limit=50`).then(setIssues).catch(() => setIssues([]));
  }, [ready, detail.id]);

  const touch = <T,>(set: (v: T) => void) => (v: T) => { set(v); setDirty(true); };

  async function save() {
    setBusy(true);
    try {
      const next = await api<DataImportDetail>(`/imports/${detail.id}`, {
        method: "PUT",
        body: JSON.stringify({ mappings, dedupe, defaultOwnerId: defaultOwner, customerStage, ownerMap, stageMap, saveTemplate: true }),
      });
      setDirty(false);
      onChanged(next);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function start() {
    setBusy(true);
    try {
      onChanged(await api<DataImport>(`/imports/${detail.id}/start`, { method: "POST" }));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    try { onChanged(await api<DataImport>(`/imports/${detail.id}/cancel`, { method: "POST" })); } catch (e) { setError(message(e)); }
  }

  const hasCustomers = detail.parts.some((p) => p.object === "customers");
  return (
    <div className="flex flex-col gap-5">
      {detail.parts.map((part, index) => {
        const preview = detail.preview[index];
        const fields = fieldsFor[part.object] ?? [];
        const stageKind = part.object === "deals" ? "deals" : part.object === "leads" ? "leads" : null;
        return (
          <section key={`${part.object}-${index}`} className="flex flex-col gap-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {part.label} · {n(part.rows)} row{part.rows === 1 ? "" : "s"}
            </h3>
            {part.note && <p className="text-xs text-warning">{part.note}</p>}
            {part.rows > 0 && (
              <div className="max-h-[38vh] overflow-auto border border-border">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-surface-2">
                    <tr><th className="px-2 py-1.5 font-medium">Column</th><th className="px-2 py-1.5 font-medium">Goes to</th><th className="px-2 py-1.5 font-medium">Example</th></tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {part.headers.map((header, column) => (
                      <tr key={`${header}-${column}`}>
                        <td className="px-2 py-1 font-medium">{header}</td>
                        <td className="px-2 py-1">
                          <select
                            aria-label={`Field for ${header}`}
                            className={cn(selectClass, "h-7")}
                            value={mappings[index]?.[header] ?? ""}
                            onChange={(e) => touch(setMappings)(mappings.map((m, i) => (i === index ? { ...m, [header]: e.target.value } : m)))}
                          >
                            <option value="">Leave out</option>
                            {fields.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
                          </select>
                        </td>
                        <td className="max-w-[220px] truncate px-2 py-1 text-muted-foreground">{part.sample.map((r) => r[column]).find(Boolean) ?? ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {ready && preview && (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Count label="New" value={preview.created} />
                  <Count label="Joins an existing record" value={preview.merged} />
                  <Count label="Skipped" value={preview.skipped} />
                  <Count label="Cannot be imported" value={preview.errors} tone={preview.errors ? "danger" : undefined} />
                </div>
                {preview.warnings > 0 && <p className="text-xs text-muted-foreground">{n(preview.warnings)} rows come in with a warning (for example a phone number that is not valid, left out).</p>}
                {preview.owners.length > 0 && (
                  <Mapper
                    title="Owners"
                    hint="Matched by email or name to people in this company. Unmatched owners go to the default owner."
                    choices={preview.owners}
                    targets={[{ key: "", label: "Default owner" }, { key: "none", label: "Nobody (unassigned)" }, ...detail.members]}
                    value={(v) => ownerMap[v.toLowerCase()] ?? (preview.owners.find((o) => o.value === v)?.target ?? "")}
                    onChange={(v, t) => touch(setOwnerMap)({ ...ownerMap, [v.toLowerCase()]: t })}
                  />
                )}
                {stageKind && preview.stages.length > 0 && (
                  <Mapper
                    title={stageKind === "deals" ? "Deal stages (this CRM's pipeline)" : "Lead stages"}
                    hint="Janus guessed these from the names; change any that are wrong."
                    choices={preview.stages}
                    targets={detail.stageTargets[stageKind]}
                    value={(v) => stageMap[stageKind]?.[v.toLowerCase()] ?? (preview.stages.find((s) => s.value === v)?.target ?? "")}
                    onChange={(v, t) => touch(setStageMap)({ ...stageMap, [stageKind]: { ...(stageMap[stageKind] ?? {}), [v.toLowerCase()]: t } })}
                  />
                )}
              </>
            )}
          </section>
        );
      })}

      <section className="grid gap-3 border border-border p-3 sm:grid-cols-3">
        <div className="grid gap-1.5">
          <Label htmlFor="import-dedupe">Already in Janus (same phone or email)</Label>
          <select id="import-dedupe" className={selectClass} value={dedupe} onChange={(e) => touch(setDedupe)(e.target.value as "merge" | "skip")}>
            <option value="merge">Merge: fill in what Janus does not have</option>
            <option value="skip">Skip the row</option>
          </select>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="import-owner">Default owner</Label>
          <select id="import-owner" className={selectClass} value={defaultOwner} onChange={(e) => touch(setDefaultOwner)(e.target.value)}>
            <option value="me">The person importing</option>
            <option value="none">Nobody (unassigned)</option>
            {detail.members.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
          </select>
        </div>
        {hasCustomers && (
          <div className="grid gap-1.5">
            <Label htmlFor="import-customer-stage">Customers are filed as</Label>
            <select id="import-customer-stage" className={selectClass} value={customerStage} onChange={(e) => touch(setCustomerStage)(e.target.value)}>
              <option value="converted">Customers (converted)</option>
              <option value="qualified">Qualified leads</option>
              <option value="contacted">Contacted leads</option>
              <option value="new">New leads</option>
            </select>
          </div>
        )}
        <p className="text-[11px] text-muted-foreground sm:col-span-3">Merging never overwrites what your team already has. The mapping is saved for the next {detail.systemName} file.</p>
      </section>

      {ready && issues && issues.length > 0 && (
        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Rows to look at</h3>
            <Button size="sm" variant="ghost" onClick={() => void downloadReport(detail.id).catch((e) => setError(message(e)))}><Download className="size-3.5" />Full report</Button>
          </div>
          <IssueTable issues={issues} />
        </section>
      )}

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-3">
        <Button variant="ghost" onClick={() => void cancel()}>Cancel import</Button>
        <Button variant={ready && !dirty ? "secondary" : "default"} disabled={busy} onClick={() => void save()}>
          {busy && dirty ? "Checking…" : ready ? "Save and check again" : "Check every row (dry run)"}
        </Button>
        {ready && (
          <Button disabled={busy || dirty || total === 0} onClick={() => void start()}>
            Import {n(total)} row{total === 1 ? "" : "s"}
          </Button>
        )}
      </div>
      {ready && dirty && <p className="text-right text-[11px] text-muted-foreground">You changed something: check again before importing.</p>}
    </div>
  );
}

function Count({ label, value, tone }: { label: string; value: number; tone?: "danger" }) {
  return (
    <div className="border border-border p-2">
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <p className={cn("text-base font-semibold tabular-nums", tone === "danger" && "text-danger")}>{n(value)}</p>
    </div>
  );
}

function Mapper({ title, hint, choices, targets, value, onChange }: {
  title: string;
  hint: string;
  choices: { value: string; count: number }[];
  targets: { key: string; label: string }[];
  value: (v: string) => string;
  onChange: (v: string, target: string) => void;
}) {
  return (
    <div className="flex flex-col gap-1.5 border border-border p-2">
      <p className="text-xs font-medium">{title}</p>
      <p className="text-[11px] text-muted-foreground">{hint}</p>
      <div className="grid max-h-56 gap-1.5 overflow-auto">
        {choices.map((choice) => (
          <div key={choice.value} className="grid grid-cols-[1fr_1fr] items-center gap-2 text-xs">
            <span className="truncate">{choice.value} <span className="text-muted-foreground">({n(choice.count)})</span></span>
            <select aria-label={`${title}: ${choice.value}`} className={cn(selectClass, "h-7")} value={value(choice.value)} onChange={(e) => onChange(choice.value, e.target.value)}>
              {targets.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
            </select>
          </div>
        ))}
      </div>
    </div>
  );
}

const SEVERITY: Record<string, string> = { error: "Cannot be imported", skipped: "Skipped", warning: "Warning" };

function IssueTable({ issues }: { issues: ImportIssue[] }) {
  return (
    <div className="max-h-56 overflow-auto border border-border">
      <table className="w-full text-left text-xs">
        <thead className="sticky top-0 bg-surface-2"><tr><th className="px-2 py-1.5 font-medium">Row</th><th className="px-2 py-1.5 font-medium">Result</th><th className="px-2 py-1.5 font-medium">Why</th></tr></thead>
        <tbody className="divide-y divide-border">
          {issues.map((issue) => (
            <tr key={issue.id}>
              <td className="px-2 py-1 tabular-nums">{issue.rowNumber}</td>
              <td className={cn("px-2 py-1", issue.severity === "error" && "text-danger")}>{SEVERITY[issue.severity]}</td>
              <td className="px-2 py-1">{issue.message}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Result({ detail, onChanged, setError }: { detail: DataImportDetail; onChanged: (d: DataImportDetail | DataImport) => void; setError: (m: string) => void }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const totals = detail.counts.reduce((sum, c) => ({
    created: sum.created + c.created, merged: sum.merged + c.merged, skipped: sum.skipped + c.skipped, errors: sum.errors + c.errors,
  }), { created: 0, merged: 0, skipped: 0, errors: 0 });
  const percent = detail.rowsTotal ? Math.round((detail.rowsDone / detail.rowsTotal) * 100) : 0;

  async function undo() {
    setBusy(true);
    try {
      onChanged(await api<DataImport>(`/imports/${detail.id}/undo`, { method: "POST" }));
      setConfirming(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  if (detail.status === "failed") {
    return <p role="alert" className="flex items-start gap-2 border border-danger/40 p-3 text-sm"><AlertTriangle className="mt-0.5 size-4 text-danger" />{detail.error || "The import failed."}</p>;
  }
  if (detail.status === "importing" || detail.status === "undoing") {
    return (
      <div className="flex flex-col gap-3 py-6 text-sm">
        <p>{detail.status === "importing" ? `Importing… ${n(detail.rowsDone)} of ${n(detail.rowsTotal)} rows` : "Undoing the import…"}</p>
        {detail.status === "importing" && <Progress value={percent} aria-label="Import progress" />}
        <p className="text-xs text-muted-foreground">You can close this; it keeps going and shows in the import history.</p>
      </div>
    );
  }
  if (detail.status === "undone") {
    const kept = detail.undo?.kept ?? 0;
    return (
      <p className="flex items-start gap-2 text-sm">
        <CheckCircle2 className="mt-0.5 size-4 text-success" />
        Undone: {n(detail.undo?.deleted ?? 0)} records removed and filled-in details put back.
        {kept > 0 && ` ${n(kept)} were kept because your team has worked on them since (a note, a call or a deal).`}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="flex items-start gap-2">
        {totals.errors ? <AlertTriangle className="mt-0.5 size-4 text-warning" /> : <CheckCircle2 className="mt-0.5 size-4 text-success" />}
        {detail.status === "cancelled" ? "Stopped. " : ""}
        {n(totals.created)} new, {n(totals.merged)} joined existing records, {n(totals.skipped)} skipped, {n(totals.errors)} could not be imported.
      </p>
      {Object.keys(detail.created).length > 0 && (
        <p className="text-xs text-muted-foreground">
          Made: {Object.entries(detail.created).filter(([k, v]) => v > 0 && k in TABLE_WORDS).map(([k, v]) => `${n(v)} ${TABLE_WORDS[k] ?? k}`).join(", ")}.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" onClick={() => void downloadReport(detail.id).catch((e) => setError(message(e)))}><Download className="size-3.5" />Download the report</Button>
        {detail.canUndo && !confirming && <Button size="sm" variant="destructive" onClick={() => setConfirming(true)}>Undo this import</Button>}
      </div>
      {confirming && (
        <div className="flex flex-col gap-2 border border-danger/40 p-3 text-xs">
          <p>Undo removes every customer, lead, deal, note and activity this import made, and puts back details it filled in. Records your team has worked on since are kept. This cannot be reversed.</p>
          <div className="flex gap-2">
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>Keep the import</Button>
            <Button size="sm" variant="destructive" disabled={busy} onClick={() => void undo()}>Undo it</Button>
          </div>
        </div>
      )}
      {detail.undoUntil && detail.canUndo && <p className="text-[11px] text-muted-foreground">It can be undone until {formatDate(detail.undoUntil, { day: "numeric", month: "short" })}.</p>}
    </div>
  );
}

const TABLE_WORDS: Record<string, string> = {
  contacts: "customers",
  crm_accounts: "companies",
  leads: "leads",
  deals: "deals",
  crm_activities: "activities",
  lead_notes: "lead notes",
  customer_notes: "customer notes",
};
