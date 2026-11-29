/** Bring your data: the guided importer and CRM migrations (backend janus_api/imports/). */

export type ImportObject = "companies" | "customers" | "leads" | "deals" | "activities";
export type ImportStatus =
  | "analysing" | "fetching" | "mapping" | "previewing" | "ready" | "importing"
  | "completed" | "completed_with_errors" | "failed" | "undoing" | "undone" | "cancelled";

export interface ImportField { key: string; label: string }

export interface ImportSystem {
  key: string;
  name: string;
  plugin: string;
  objects: ImportObject[];
  defaultObject: ImportObject;
  exportSteps: string[];
  /** How it connects for a direct pull: "oauth" (Zoho, HubSpot), "api_key" (LeadSquared), or none. */
  api: "oauth" | "api_key" | null;
  apiAvailable: boolean;
  apiNote: string;
}

export interface ImportCatalog {
  systems: ImportSystem[];
  objects: { key: ImportObject; label: string; fields: ImportField[] }[];
  maxRows: number;
  maxBytes: number;
  undoDays: number;
}

export interface PartCounts { created: number; merged: number; skipped: number; errors: number; warnings: number }
export interface ImportChoice { value: string; count: number; target: string | null; matched: boolean }

export interface DataImport {
  id: string;
  system: string;
  systemName: string;
  origin: "file" | "api";
  connectionId: string | null;
  crmId: string | null;
  crmName: string | null;
  status: ImportStatus;
  statusLabel: string;
  fileName: string;
  objects: ImportObject[];
  rowsTotal: number;
  rowsDone: number;
  counts: PartCounts[];
  created: Record<string, number>;
  undo: { deleted: number; kept: number; keptBy?: Record<string, number> } | null;
  error: string | null;
  createdBy: string | null;
  createdAt: string;
  finishedAt: string | null;
  undoUntil: string | null;
  undoneAt: string | null;
  canUndo: boolean;
}

export interface ImportPart {
  object: ImportObject;
  label: string;
  headers: string[];
  sample: string[][];
  rows: number;
  mapping: Record<string, string>;
  note: string;
}

export interface DataImportDetail extends DataImport {
  parts: ImportPart[];
  preview: (PartCounts & { owners: ImportChoice[]; stages: ImportChoice[] })[];
  options: {
    dedupe?: "merge" | "skip";
    defaultOwnerId?: string;
    customerStage?: string;
    ownerMap?: Record<string, string>;
    stageMap?: Record<string, Record<string, string>>;
  };
  stageTargets: { leads: ImportField[]; deals: ImportField[] };
  members: ImportField[];
  fetchNote: string;
}

export interface ImportIssue { id: string; part: number; rowNumber: number; severity: "error" | "warning" | "skipped"; message: string; row: string[] }

export interface ImportConnection {
  id: string;
  plugin: string;
  label: string;
  status: string;
  health: "connected" | "needs_attention" | "disconnected";
  healthReason: string;
  detail: string;
  lastError: string | null;
  lastEventAt: string | null;
  createdAt: string;
}

export const WORKING: ImportStatus[] = ["analysing", "fetching", "previewing", "importing", "undoing"];
