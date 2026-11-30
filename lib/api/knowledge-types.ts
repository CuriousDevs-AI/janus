/** Knowledge: the company's own facts that ground every AI answer (backend janus_api/knowledge). */

export type KnowledgeSourceType = "file" | "url" | "text" | "fact";
export type KnowledgeStatus = "processing" | "ready" | "failed" | "outdated" | "needs_review";

export type KnowledgePerson = { id: string; name: string };

/** The workspace a source belongs to, or the whole company (backend knowledge/areas.py). */
export type KnowledgeArea = "company" | "crm-sales" | "customer-support" | "hr-people" | "hr-private" | "finance-accounting" | "projects-delivery" | "operations-inventory" | "it-infrastructure";
export type KnowledgeAreaOption = { id: KnowledgeArea; label: string; canManage: boolean };

export type KnowledgeSource = {
  id: string;
  type: KnowledgeSourceType;
  name: string;
  area: KnowledgeArea;
  areaLabel: string;
  /** Whether the reader manages this source's workspace. */
  canManage: boolean;
  /** pdf, docx, xlsx, csv, txt or html. */
  format: string | null;
  status: KnowledgeStatus;
  /** Why it failed, in plain words. */
  error: string | null;
  /** Never quoted to customers; still used inside the company. */
  internal: boolean;
  url: string | null;
  filename: string | null;
  sizeBytes: number | null;
  passages: number;
  version: number;
  usedIn30Days: number;
  createdBy: KnowledgePerson | null;
  updatedBy: KnowledgePerson | null;
  createdAt: string;
  updatedAt: string;
  refreshedAt: string | null;
};

export type KnowledgePassage = { id: string; index: number; where: string | null; text: string };

export type KnowledgeSourceDetail = KnowledgeSource & {
  content: string | null;
  passageList: KnowledgePassage[];
  passagesShown: number;
};

export type KnowledgeLimits = {
  maxFileBytes: number;
  usedBytes: number;
  maxCompanyBytes: number;
  sources: number;
  maxSources: number;
  requireReview: boolean;
  canManage: boolean;
  aiConfigured: boolean;
};

/** areas: the workspaces this list covers, and which of them the reader may add to. */
export type KnowledgeSources = { sources: KnowledgeSource[]; limits: KnowledgeLimits; areas: KnowledgeAreaOption[] };

export type KnowledgeHit = {
  sourceId: string;
  sourceName: string;
  sourceType: KnowledgeSourceType;
  passageId: string;
  where: string | null;
  url: string | null;
  internal: boolean;
  area: KnowledgeArea;
  text: string;
  score: number;
  /** By its words (or a close spelling), by meaning (embeddings), or both. */
  match?: "words" | "meaning" | "both";
};

export type KnowledgeSearch = { q: string; words: string[]; hits: KnowledgeHit[]; semantic?: boolean };

/** Search by meaning (GET /knowledge/semantic): on with which embedding model, or what it needs. */
export type KnowledgeSemantic = { on: boolean; provider: string | null; model: string | null; embedded: number; total: number; failed: number; error: string | null; providers: string[] };

/** S1, S2 … for knowledge passages; P1 … for catalogue products. */
export type KnowledgeCitation = {
  ref: string;
  kind: "knowledge" | "product";
  name: string;
  where: string | null;
  sourceId: string | null;
  passageId: string | null;
};

export type KnowledgeAnswer = KnowledgeSearch & {
  answer: string | null;
  reason: "not_found" | "ai_not_configured" | null;
  sources: KnowledgeCitation[];
};

export type ChatSuggestion = { text: string; sources: KnowledgeCitation[] };
