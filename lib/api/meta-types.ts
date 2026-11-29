/** Meta in Plugins: Lead Ads Pages and forms, Messenger and Instagram channels (backend plugins/meta_*). */

export type MetaPurpose = "leads" | "messenger" | "instagram";

export interface MetaStatus {
  leads: boolean;
  messaging: boolean;
  whatsapp: boolean;
  reason: string;
  graphVersion: string;
  redirectUri: string;
  humanAgent: boolean;
  permissions: Record<string, string[]>;
}

export interface MetaForm { id: string; name: string; status: string }

export interface MetaPage {
  pageId: string;
  name: string;
  canLeads: boolean;
  canMessage: boolean;
  instagram: string | null;
  leads: boolean;
  formIds: string[];
  forms: MetaForm[];
  status: "active" | "needs_attention" | "removed";
  lastError: string | null;
  backfilled: number;
  backfillDone: boolean;
}

export interface MetaChannel { connectionId: string | null; channel: string; name: string; ok: boolean; detail: string }

export interface MetaFinish { purpose: MetaPurpose; connectionId: string | null; pages: MetaPage[]; channels: MetaChannel[] }

export interface MetaBackfill { received: number; more: boolean; detail: string }

export interface MetaPagesSaved { pages: MetaPage[]; backfill: MetaBackfill | null }
