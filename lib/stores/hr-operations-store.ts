"use client";

import { create } from "zustand";
import { scoped } from "@/lib/company/company";
import { hrStorage } from "@/lib/stores/hr-browser";
import { createJSONStorage, persist } from "zustand/middleware";
import type { HrAssetRequest, HrLoan, HrRosterRow, HrShift, HrShiftSwap, HrTaxDeclaration, HrTrainingAssignment, HrTrainingProgram } from "@/lib/types";

/** A step in HR's log. Who (`actorId`, `actorName`) and when are the server's; `uploadedBy` marks one from before it kept them. */
export interface HrOperationAudit { id: string; recordId: string; actorId: string; actorName?: string; uploadedBy?: string; action: string; reason: string; at: string }
/** One kind of leave HR offers. `days: null` means no yearly limit. `approval: "default"` follows the company chain. */
export interface HrLeaveTypeConfig { id: string; name: string; days: number | null; paid: boolean; active: boolean; approval: "default" | "manager" | "manager_hr" | "hr"; documentAfterDays: number | null }
/** HR adding or removing days from someone's balance, with a reason. Negative days take days away. */
export interface HrLeaveAdjustment { id: string; employeeId: string; typeId: string; days: number; reason: string; by: string; at: string }
export interface HrPolicySettings {
  yearStart: string; leaveTypes: HrLeaveTypeConfig[]; escalateAfterDays: number; promotionOwnerApproval: boolean;
  approvalChain: "manager" | "manager_hr"; workWeek: string[]; shiftStart: string;
  shiftEnd: string; graceMinutes: number; payrollDay: number; reminderDays: number;
  notifications: boolean; delegation: Record<string, { employeeId: string; until: string }>;
}
export interface HrReview { id: string; employeeId: string; cycle: string; goal: string; dueAt: string; progress: number; rating: number | null; feedback: string; status: "draft" | "in_review" | "completed" }
export interface HrRegularisation { id: string; employeeId: string; date: string; checkIn: string | null; checkOut: string | null; /** "permission" is a short, approved absence during a worked day (for example a bank visit). */ kind?: "regularisation" | "permission"; fromTime?: string; toTime?: string; reason: string; status: "pending" | "approved" | "rejected"; requestedAt: string; decidedBy?: string; decidedAt?: string; decisionReason?: string }
export interface HrPolicyQuestion { id: string; employeeId: string; question: string; note: string; answerGiven: string | null; sources: string[]; gap: boolean; status: "open" | "answered"; createdAt: string; reply?: string; repliedBy?: string; repliedAt?: string }
export interface HrLetterRequest { id: string; employeeId: string; type: string; purpose: string; addressedTo: string; note: string; status: "pending" | "completed" | "declined"; createdAt: string; decidedBy?: string; decidedAt?: string; reply?: string; documentId?: string }
export interface HrHoliday { id: string; date: string; name: string; kind: "company" | "optional" }
export interface ExpenseEvidence { description: string; date: string; filename?: string; mime?: string; /** The receipt on the server (lib/hr/files.ts). */ fileKey?: string; /** A receipt from before files were kept there. */ dataUrl?: string }
type HrList = "loans" | "assetRequests" | "trainingPrograms" | "trainings" | "roster" | "shiftSwaps" | "taxDeclarations";
interface HrOperationsState {
  settings: HrPolicySettings; audit: HrOperationAudit[]; evidence: Record<string, ExpenseEvidence>; filingReferences: Record<string, string>; reviews: HrReview[]; regularisations: HrRegularisation[]; policyQuestions: HrPolicyQuestion[]; customHolidays: HrHoliday[]; removedHolidays: string[]; letterRequests: HrLetterRequest[]; leaveAdjustments: HrLeaveAdjustment[];
  loans: HrLoan[]; assetRequests: HrAssetRequest[]; trainingPrograms: HrTrainingProgram[]; trainings: HrTrainingAssignment[]; /** Unset until HR changes the usual shifts. */ shifts?: HrShift[]; roster: HrRosterRow[]; shiftSwaps: HrShiftSwap[]; taxDeclarations: HrTaxDeclaration[];
  /** Adds a record to one of the lists above, or replaces the one with its id. */
  put: <K extends HrList>(list: K, record: HrOperationsState[K][number]) => void;
  saveShifts: (shifts: HrShift[]) => void;
  saveSettings: (settings: HrPolicySettings) => void;
  log: (entry: Omit<HrOperationAudit, "id" | "at">) => void;
  saveEvidence: (id: string, evidence: ExpenseEvidence) => void;
  saveFiling: (id: string, reference: string) => void;
  saveReview: (review: HrReview) => void;
  addRegularisation: (request: HrRegularisation) => void;
  addPolicyQuestion: (question: HrPolicyQuestion) => void;
  addHoliday: (holiday: HrHoliday) => void;
  addLeaveAdjustment: (adjustment: HrLeaveAdjustment) => void;
  addLetterRequest: (request: HrLetterRequest) => void;
  decideLetterRequest: (id: string, patch: Pick<HrLetterRequest, "status" | "decidedBy" | "reply" | "documentId">) => void;
  withdrawRegularisation: (id: string) => void;
  removeHoliday: (id: string) => void;
  replyPolicyQuestion: (id: string, reply: string, repliedBy: string) => void;
  decideRegularisation: (id: string, patch: Pick<HrRegularisation, "status" | "decidedBy" | "decisionReason">) => void;
}
export const defaultLeaveTypes = (): HrLeaveTypeConfig[] => [
  { id: "earned", name: "Earned leave", days: 18, paid: true, active: true, approval: "default", documentAfterDays: null },
  { id: "casual", name: "Casual leave", days: 6, paid: true, active: true, approval: "default", documentAfterDays: null },
  { id: "sick", name: "Sick leave", days: 6, paid: true, active: true, approval: "default", documentAfterDays: 2 },
  { id: "unpaid", name: "Unpaid leave", days: null, paid: false, active: true, approval: "default", documentAfterDays: null },
];

export const useHrOperationsStore = create<HrOperationsState>()(persist((set) => ({
  settings: { yearStart: "04-01", leaveTypes: defaultLeaveTypes(), escalateAfterDays: 3, promotionOwnerApproval: true, approvalChain: "manager_hr", workWeek: ["Mon", "Tue", "Wed", "Thu", "Fri"], shiftStart: "09:00", shiftEnd: "18:00", graceMinutes: 15, payrollDay: 28, reminderDays: 3, notifications: true, delegation: {} },
  audit: [],
  evidence: {} as Record<string, ExpenseEvidence>,
  filingReferences: {},
  reviews: [],
  regularisations: [],
  policyQuestions: [],
  customHolidays: [],
  leaveAdjustments: [],
  addLeaveAdjustment: (adjustment) => set((state) => ({ leaveAdjustments: [adjustment, ...state.leaveAdjustments] })),
  letterRequests: [],
  addLetterRequest: (request) => set((state) => ({ letterRequests: [request, ...state.letterRequests] })),
  decideLetterRequest: (id, patch) => set((state) => ({ letterRequests: state.letterRequests.map((item) => item.id === id ? { ...item, ...patch, decidedAt: new Date().toISOString() } : item) })),
  withdrawRegularisation: (id) => set((state) => ({ regularisations: state.regularisations.filter((item) => item.id !== id) })),
  removedHolidays: [],
  addHoliday: (holiday) => set((state) => ({ customHolidays: [...state.customHolidays.filter((item) => item.id !== holiday.id), holiday] })),
  removeHoliday: (id) => set((state) => state.customHolidays.some((item) => item.id === id) ? { customHolidays: state.customHolidays.filter((item) => item.id !== id) } : { removedHolidays: [...state.removedHolidays, id] }),
  addPolicyQuestion: (question) => set((state) => ({ policyQuestions: [question, ...state.policyQuestions] })),
  replyPolicyQuestion: (id, reply, repliedBy) => set((state) => ({ policyQuestions: state.policyQuestions.map((item) => item.id === id ? { ...item, status: "answered", reply, repliedBy, repliedAt: new Date().toISOString() } : item) })),
  loans: [], assetRequests: [], trainingPrograms: [], trainings: [], roster: [], shiftSwaps: [], taxDeclarations: [],
  put: (list, record) => set((state) => {
    const rows = state[list] as { id: string }[];
    return { [list]: rows.some((item) => item.id === record.id) ? rows.map((item) => item.id === record.id ? record : item) : [record, ...rows] } as Partial<HrOperationsState>;
  }),
  saveShifts: (shifts) => set({ shifts }),
  saveSettings: (settings) => set({ settings }),
  addRegularisation: (request) => set((state) => ({ regularisations: [request, ...state.regularisations] })),
  decideRegularisation: (id, patch) => set((state) => ({ regularisations: state.regularisations.map((item) => item.id === id ? { ...item, ...patch, decidedAt: new Date().toISOString() } : item) })),
  log: (entry) => set((state) => ({ audit: [{ ...entry, id: crypto.randomUUID(), at: new Date().toISOString() }, ...state.audit] })),
  saveEvidence: (id, evidence) => set((state) => ({ evidence: { ...state.evidence, [id]: evidence } })),
  saveFiling: (id, reference) => set((state) => ({ filingReferences: { ...state.filingReferences, [id]: reference } })),
  saveReview: (review) => set((state) => ({ reviews: state.reviews.some((item) => item.id === review.id) ? state.reviews.map((item) => item.id === review.id ? review : item) : [...state.reviews, review] })),
}), {
  name: scoped("janus.hr-operations-demo.v1"),
  version: 2,
  storage: createJSONStorage(() => hrStorage),
  // Version 2 made leave types configurable. Keep the entitlement numbers HR had already set.
  migrate: (persisted) => {
    const state = persisted as Partial<HrOperationsState> & { settings?: Partial<HrPolicySettings> & { earnedDays?: number; casualDays?: number; sickDays?: number } };
    const old = state.settings;
    if (old && !old.leaveTypes) {
      const types = defaultLeaveTypes().map((type) => type.id === "earned" && old.earnedDays !== undefined ? { ...type, days: old.earnedDays } : type.id === "casual" && old.casualDays !== undefined ? { ...type, days: old.casualDays } : type.id === "sick" && old.sickDays !== undefined ? { ...type, days: old.sickDays } : type);
      state.settings = { ...old, leaveTypes: types, escalateAfterDays: old.escalateAfterDays ?? 3, promotionOwnerApproval: old.promotionOwnerApproval ?? true } as HrPolicySettings;
    }
    return state as HrOperationsState;
  },
}));
