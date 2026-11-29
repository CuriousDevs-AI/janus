"use client";

import { createContext, useContext, useState, useCallback, useMemo } from "react";
import type { CrmBrief } from "@/lib/api/types";

const STORAGE_KEY = "janus:activeCrmId";

function readStored(): string | null {
  try { return localStorage.getItem(STORAGE_KEY); } catch { return null; }
}

function writeStored(id: string | null) {
  try {
    if (id) localStorage.setItem(STORAGE_KEY, id);
    else localStorage.removeItem(STORAGE_KEY);
  } catch {}
}

export interface CrmContextValue {
  crms: CrmBrief[];
  activeCrm: CrmBrief | null;
  selectedId: string | null;
  selectCrm: (id: string | null) => void;
  multiCrm: boolean;
  isAdmin: boolean;
  crmParam: string;
  crmQueryParam: string;
}

const CrmContext = createContext<CrmContextValue | null>(null);

export function CrmProvider({ crms, permissions, children }: {
  crms: CrmBrief[];
  permissions: string[];
  children: React.ReactNode;
}) {
  const isAdmin = permissions.includes("*") || permissions.includes("settings:manage");
  const multiCrm = crms.length > 1;

  // One choice for every CRM & Sales page: a CRM's id, or null for every CRM this person may see.
  // Kept per browser; a link's ?crm= sets it (see components/crm/crm-picker.tsx).
  const [chosenId, setSelectedId] = useState<string | null>(() => {
    if (crms.length <= 1) return crms[0]?.id ?? null;
    const stored = readStored();
    if (stored && crms.some((c) => c.id === stored)) return stored;
    return null;
  });

  // With one CRM it is always that one; a CRM chosen before that was archived, or that this
  // person no longer has, falls back to all.
  const selectedId = crms.length === 1 ? crms[0].id : chosenId && crms.some((c) => c.id === chosenId) ? chosenId : null;
  const activeCrm = crms.find((c) => c.id === selectedId) ?? null;

  const selectCrm = useCallback((id: string | null) => {
    setSelectedId(id);
    writeStored(id ?? "all");
  }, []);

  const crmParam = useMemo(() => {
    if (!multiCrm) return "";
    if (!selectedId) return "";
    return `&crm_id=${selectedId}`;
  }, [multiCrm, selectedId]);

  const crmQueryParam = useMemo(() => {
    if (!multiCrm || !selectedId) return "";
    return `crm_id=${selectedId}`;
  }, [multiCrm, selectedId]);

  const value = useMemo<CrmContextValue>(() => ({
    crms, activeCrm, selectedId, selectCrm, multiCrm, isAdmin, crmParam, crmQueryParam,
  }), [crms, activeCrm, selectedId, selectCrm, multiCrm, isAdmin, crmParam, crmQueryParam]);

  return <CrmContext.Provider value={value}>{children}</CrmContext.Provider>;
}

export function useCrmContext(): CrmContextValue {
  const ctx = useContext(CrmContext);
  if (!ctx) {
    return {
      crms: [], activeCrm: null, selectedId: null,
      selectCrm: () => {}, multiCrm: false, isAdmin: false,
      crmParam: "", crmQueryParam: "",
    };
  }
  return ctx;
}
