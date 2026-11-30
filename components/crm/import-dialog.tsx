"use client";

import { useEffect, useMemo, useState } from "react";
import { CheckCircle, FileSpreadsheet, Loader2, AlertTriangle } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { formatNumber } from "@/lib/format";

/** Janus fields a column can fill; the server pipeline knows the same names. */
const FIELDS = [
  { value: "name", label: "Name", guess: /^(full\s*)?name|contact|customer/i },
  { value: "phone", label: "Phone", guess: /phone|mobile|whats\s*app|contact\s*no/i },
  { value: "email", label: "Email", guess: /e-?mail/i },
  { value: "company", label: "Company", guess: /company|business|firm|organi[sz]ation/i },
  { value: "requirement", label: "Requirement", guess: /requirement|enquiry|inquiry|need|product|message|notes?|remarks?/i },
  { value: "campaign", label: "Campaign", guess: /campaign|utm/i },
  { value: "owner_email", label: "Owner's email", guess: /owner|assigned|sales\s*rep/i },
] as const;
const SKIP = "skip";
const MAX_BYTES = 5 * 1024 * 1024;
const MAX_ROWS = 1000;

/** Why a row failed, in words, from the pipeline's reason codes. */
const REASONS: Record<string, string> = {
  missing_contact_identity: "No phone or email",
  invalid_phone: "Phone number is not valid",
  invalid_email: "Email is not valid",
  contact_identity_conflict: "Phone and email belong to two different customers",
  unknown_owner: "Owner email is not a member of this company",
  invalid_contact_fields: "Some details are not valid",
  invalid_field_type: "A cell could not be read",
};

/** RFC 4180 CSV: quoted fields, commas and line breaks inside quotes, doubled quotes, a BOM. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  const src = text.replace(/^﻿/, "");
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"' && src[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ",") { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i++;
      row.push(cell); cell = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = [];
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((c) => c.trim() !== "")) rows.push(row);
  return rows;
}

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 64);
}

interface ImportStatus {
  id: string;
  totalRows: number;
  pendingRows: number;
  processedRows: number;
  failedRows: number;
  status: "processing" | "completed" | "completed_with_errors";
}
interface RowResult { rowNumber: number | null; status: string; reason: string | null; result: string | null }

type Step = "upload" | "map" | "importing" | "done";

/**
 * Leads from a spreadsheet, through the same server pipeline as every other source: duplicates
 * merge into existing customers, round-robin applies when no owner is named, and each row's result
 * is kept. Up to 1,000 rows and 5 MB per file.
 */
export function ImportDialog({
  open,
  onOpenChange,
  onDone,
  crmId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDone?: () => void;
  crmId?: string | null;
}) {
  const [step, setStep] = useState<Step>("upload");
  const [fileName, setFileName] = useState("leads.csv");
  const [text, setText] = useState("");
  const [table, setTable] = useState<string[][]>([]);
  const [mapping, setMapping] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [source, setSource] = useState<string | null>(null);
  const [status, setStatus] = useState<ImportStatus | null>(null);
  const [failed, setFailed] = useState<RowResult[]>([]);

  const headers = table[0] ?? [];
  const dataRows = table.length - 1;
  const chosen = mapping.filter((m) => m !== SKIP);
  const duplicateTarget = chosen.length !== new Set(chosen).size;
  const reachable = chosen.includes("phone") || chosen.includes("email");

  function reset() {
    setStep("upload"); setText(""); setTable([]); setMapping([]); setError("");
    setSource(null); setStatus(null); setFailed([]);
  }

  function close(next: boolean) {
    if (!next) {
      if (step === "done") onDone?.();
      reset();
    }
    onOpenChange(next);
  }

  async function pick(file: File) {
    setError("");
    if (file.size > MAX_BYTES) return setError("The file is larger than 5 MB. Split it and import each part.");
    const content = await file.text();
    const parsed = parseCsv(content);
    if (parsed.length < 2) return setError("The file needs a header row and at least one lead.");
    if (parsed.length - 1 > MAX_ROWS) return setError(`The file has ${parsed.length - 1} rows. Import at most ${MAX_ROWS} at a time.`);
    setFileName(file.name.slice(0, 120));
    setText(content);
    setTable(parsed);
    // A first guess from the column names; the person can change every one.
    const used = new Set<string>();
    setMapping(parsed[0].map((h) => {
      const hit = FIELDS.find((f) => !used.has(f.value) && f.guess.test(h));
      if (hit) used.add(hit.value);
      return hit?.value ?? SKIP;
    }));
    setStep("map");
  }

  async function start() {
    setError("");
    setStep("importing");
    try {
      const fieldMapping = headers
        .map((rawField, i) => ({ rawField, mapsTo: mapping[i] }))
        .filter((m) => m.mapsTo !== SKIP);
      const { sourceId } = await api<{ sourceId: string }>("/sources/csv-import", {
        method: "PUT",
        body: JSON.stringify({ fieldMapping, crmId: crmId ? Number(crmId) : null }),
      });
      setSource(sourceId);
      // The file's own hash makes retrying the same file safe: it is never imported twice.
      const receipt = await api<ImportStatus>(`/sources/${sourceId}/imports?fileName=${encodeURIComponent(fileName)}`, {
        method: "POST",
        headers: { "Content-Type": "text/csv", "Idempotency-Key": `leads:${await sha256(text)}` },
        body: text,
      });
      setStatus(receipt);
    } catch (e) {
      setError(message(e));
      setStep("map");
    }
  }

  // Follow the import until every row has a result, then list the rows that failed.
  useEffect(() => {
    if (step !== "importing" || !source || !status) return;
    if (status.status !== "processing") {
      void (async () => {
        if (status.failedRows > 0) {
          const rows = await api<RowResult[]>(`/sources/${source}/imports/${status.id}/rows?limit=100`).catch(() => []);
          setFailed(rows.filter((r) => r.status === "failed"));
        }
        setStep("done");
      })();
      return;
    }
    const timer = setTimeout(async () => {
      try {
        setStatus(await api<ImportStatus>(`/sources/${source}/imports/${status.id}`));
      } catch (e) {
        setError(message(e));
      }
    }, 1500);
    return () => clearTimeout(timer);
  }, [step, source, status]);

  const preview = useMemo(() => table.slice(1, 6), [table]);
  const done = status ? status.processedRows + status.failedRows : 0;

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Import leads</DialogTitle>
          <DialogDescription>
            A CSV file (Excel: Save as CSV UTF-8). Customers already in Janus are matched by phone or email, not duplicated.
          </DialogDescription>
        </DialogHeader>

        {step === "upload" && (
          <label className="flex cursor-pointer flex-col items-center gap-2 border border-dashed border-border p-8 text-center hover:bg-surface-2/50">
            <FileSpreadsheet className="size-6 text-muted-foreground" />
            <span className="text-sm font-medium">Choose a CSV file</span>
            <span className="text-xs text-muted-foreground">Up to {formatNumber(MAX_ROWS)} leads and 5 MB</span>
            <input type="file" accept=".csv,text/csv" className="sr-only" onChange={(e) => e.target.files?.[0] && void pick(e.target.files[0])} />
          </label>
        )}

        {step === "map" && (
          <div className="space-y-3">
            <p className="text-xs text-muted-foreground">{fileName} · {dataRows} lead{dataRows === 1 ? "" : "s"}. Match each column to a Janus field.</p>
            <div className="max-h-[50vh] overflow-auto border border-border">
              <table className="w-full text-left text-xs">
                <thead className="sticky top-0 bg-surface-2">
                  <tr>
                    <th className="px-3 py-2 font-medium">Column</th>
                    <th className="px-3 py-2 font-medium">Goes to</th>
                    <th className="px-3 py-2 font-medium">Example</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {headers.map((h, i) => (
                    <tr key={`${h}-${i}`}>
                      <td className="px-3 py-1.5 font-medium">{h}</td>
                      <td className="px-3 py-1.5">
                        <select
                          aria-label={`Field for ${h}`}
                          value={mapping[i] ?? SKIP}
                          onChange={(e) => setMapping((m) => m.map((v, j) => (j === i ? e.target.value : v)))}
                          className="h-7 w-full border border-input bg-surface-2 px-1.5"
                        >
                          <option value={SKIP}>Skip</option>
                          {FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
                        </select>
                      </td>
                      <td className="max-w-[200px] truncate px-3 py-1.5 text-muted-foreground">{preview.map((r) => r[i]).find(Boolean) ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!reachable && <p className="text-xs text-warning">Match a column to Phone or Email so each lead can be reached.</p>}
            {duplicateTarget && <p className="text-xs text-warning">Each Janus field can come from one column only.</p>}
          </div>
        )}

        {step === "importing" && (
          <div className="flex flex-col items-center gap-3 py-6 text-sm">
            <Loader2 className="size-6 animate-spin text-accent" />
            <p>{status ? `Importing… ${done} of ${status.totalRows}` : "Uploading…"}</p>
            {status && (
              <div className="h-1.5 w-64 bg-surface-3">
                <div className="h-full bg-accent transition-all" style={{ width: `${status.totalRows ? (done / status.totalRows) * 100 : 0}%` }} />
              </div>
            )}
          </div>
        )}

        {step === "done" && status && (
          <div className="space-y-3 text-sm">
            <p className="flex items-center gap-2">
              {status.failedRows ? <AlertTriangle className="size-4 text-warning" /> : <CheckCircle className="size-4 text-success" />}
              {status.processedRows} of {status.totalRows} imported
              {status.failedRows ? `, ${status.failedRows} not imported` : ""}.
            </p>
            {failed.length > 0 && (
              <div className="max-h-56 overflow-auto border border-border">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-surface-2"><tr><th className="px-3 py-1.5 font-medium">Row</th><th className="px-3 py-1.5 font-medium">Why</th></tr></thead>
                  <tbody className="divide-y divide-border">
                    {failed.map((r, i) => (
                      <tr key={i}>
                        <td className="px-3 py-1.5 tabular-nums">{r.rowNumber ?? "—"}</td>
                        <td className="px-3 py-1.5">{(r.reason && REASONS[r.reason]) || r.reason || "Could not be imported"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {error && <p role="alert" className="text-xs text-danger">{error}</p>}

        <DialogFooter>
          {step === "map" && <Button variant="secondary" onClick={reset}>Choose another file</Button>}
          {step === "map" && (
            <Button disabled={!reachable || duplicateTarget} onClick={() => void start()}>
              Import {dataRows} lead{dataRows === 1 ? "" : "s"}
            </Button>
          )}
          {step === "done" && <Button onClick={() => close(false)}>Done</Button>}
          {(step === "upload" || step === "importing") && <Button variant="secondary" onClick={() => close(false)}>Close</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
