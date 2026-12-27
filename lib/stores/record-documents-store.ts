"use client";

import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { followStore, workspaceStorage } from "@/lib/stores/workspace-storage";
import { scoped } from "@/lib/company/company";
import { newId } from "@/lib/stores/new-id";

export const DOCUMENT_KINDS = [
  "Proposal", "Contract", "Agreement", "Invoice copy", "Receipt",
  "Delivery challan", "ID proof", "PO / Work order", "NDA",
  "Meeting notes", "Presentation", "Specification", "Report", "Other",
] as const;
export type DocumentKind = (typeof DOCUMENT_KINDS)[number];
export type RecordKind = "invoice" | "dispatch" | "credit-note" | "lead" | "deal" | "customer";
/**
 * Leads, deals and customers keep their documents on the server with the record
 * (components/crm/crm-documents.tsx, /attachments/{type}/{id}); migration 0182 moved their old
 * entries out of this store. This store is for invoices, dispatches and credit notes.
 */
const CRM_KINDS: RecordKind[] = ["lead", "deal", "customer"];

/**
 * The permission that changes each record, and so adds and removes its documents, as the server
 * decides (backend state/router.py DOCUMENT_PERMISSIONS).
 */
export const DOCUMENT_PERMISSION: Partial<Record<RecordKind, string>> = {
  invoice: "billing:manage",
  "credit-note": "billing:manage",
  dispatch: "stock:adjust",
};

export interface RecordDocument {
  id: string;
  recordKind: RecordKind;
  recordId: string;
  name: string;
  kind: DocumentKind;
  link: string;
  notes: string;
  addedBy: string;
  date: string;
}

interface RecordDocumentsState {
  documents: RecordDocument[];
  addDocument: (input: Omit<RecordDocument, "id" | "date">, date: string) => string | null;
  removeDocument: (id: string) => void;
}

const validLink = (link: string) => !link.trim() || /^https?:\/\/\S+$/.test(link.trim());

export const useRecordDocumentsStore = create<RecordDocumentsState>()(
  persist(
    (set, get) => ({
      documents: [],
      addDocument: (input, date) => {
        if (CRM_KINDS.includes(input.recordKind)) return "Add this document on the record itself.";
        if (input.name.trim().length < 3) return "Enter the document name (at least 3 characters).";
        if (input.link && !validLink(input.link)) return "Enter a valid link starting with https://, or leave it empty.";
        if (input.link && get().documents.some((d) => d.recordKind === input.recordKind && d.recordId === input.recordId && d.link === input.link.trim())) return "This link is already attached to the record.";
        const document: RecordDocument = {
          ...input,
          id: newId("doc"),
          name: input.name.trim(),
          link: input.link.trim(),
          notes: (input.notes ?? "").trim(),
          date,
        };
        set((state) => ({ documents: [document, ...state.documents] }));
        return null;
      },
      removeDocument: (id) => {
        set((state) => ({ documents: state.documents.filter((d) => d.id !== id) }));
      },
    }),
    {
      name: scoped("janus.record-documents.v1"),
      storage: createJSONStorage(() => workspaceStorage),
      // Version 1: CRM records' documents left this store for the server (migration 0182); an
      // older copy kept in a browser drops them rather than saving them back.
      version: 1,
      migrate: (persisted) => {
        const state = (persisted ?? {}) as { documents?: RecordDocument[] };
        return { ...state, documents: (state.documents ?? []).filter((d) => !CRM_KINDS.includes(d.recordKind)) } as RecordDocumentsState;
      },
    },
  ),
);

followStore(useRecordDocumentsStore);

export function documentsFor(documents: RecordDocument[], recordKind: RecordKind, recordId: string) {
  return documents.filter((d) => d.recordKind === recordKind && d.recordId === recordId);
}
