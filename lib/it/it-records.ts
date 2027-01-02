"use client";

import { api, message } from "@/lib/api/client";
import { TODAY, type ITChange, useITStore } from "@/lib/stores/it-store";

/**
 * IT change requests are recorded on the server: the server numbers them, checks who may decide, and
 * writes the audit row. The screen keeps a copy of what the server returned.
 */

interface ServerChange {
  id: string;
  number: string;
  title: string;
  risk: ITChange["risk"];
  status: ITChange["status"];
  requested_by: string;
  decided_by: string | null;
  raised_on: string;
}

const toLocal = (row: ServerChange): ITChange => ({
  id: row.id,
  number: row.number,
  title: row.title,
  risk: row.risk,
  status: row.status,
  requestedBy: row.requested_by,
  decidedBy: row.decided_by,
  raisedOn: row.raised_on,
});

function keep(change: ITChange, logText?: string, by?: string) {
  useITStore.setState((state) => {
    const changes = state.changes.some((item) => item.id === change.id)
      ? state.changes.map((item) => (item.id === change.id ? change : item))
      : [change, ...state.changes];
    if (!logText || !by) return { changes };
    const entry = { id: `log-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, at: TODAY, ts: new Date().toISOString(), by, text: logText };
    return { changes, log: [entry, ...state.log] };
  });
}

/** Loads the company's IT changes from the server, newest first. */
export async function syncITChanges(): Promise<void> {
  const rows = await api<ServerChange[]>("/it/changes");
  useITStore.setState({ changes: rows.map(toLocal) });
}

export async function requestITChange(input: { title: string; risk: ITChange["risk"] }, by: string): Promise<string | null> {
  try {
    const change = toLocal(await api<ServerChange>("/it/changes", { method: "POST", body: JSON.stringify(input) }));
    keep(change, `Requested ${change.number}: ${change.title}`, by);
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

export async function decideITChange(id: string, approve: boolean, by: string): Promise<string | null> {
  try {
    const change = toLocal(await api<ServerChange>(`/it/changes/${encodeURIComponent(id)}/decision`, { method: "POST", body: JSON.stringify({ approve }) }));
    keep(change, `${approve ? "Approved" : "Rejected"} ${change.number}`, by);
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

export async function completeITChange(id: string, by: string): Promise<string | null> {
  try {
    const change = toLocal(await api<ServerChange>(`/it/changes/${encodeURIComponent(id)}/complete`, { method: "POST" }));
    keep(change, `${change.number} carried out`, by);
    return null;
  } catch (error: unknown) {
    return message(error);
  }
}

/** Someone's request for software, approved by two people (for the manager, then for IT) who are not them. */
export interface SoftwareRequest {
  id: string;
  number: string;
  requester: string;
  raised_by: string | null;
  software: string;
  reason: string;
  status: "pending" | "manager_approved" | "it_approved" | "provisioned" | "rejected";
  raised_on: string;
  manager: string | null;
  it: string | null;
  rejected_by: string | null;
  /** Why the person signed in cannot decide it now; null when they can. */
  blocked: string | null;
}

/** An IT policy. `mine` is when the person signed in acknowledged it; `acknowledged` is filled for IT only. */
export interface ITPolicy {
  id: string;
  name: string;
  version: string;
  effective_on: string;
  body: string;
  mine: string | null;
  acknowledged: { name: string; at: string | null }[];
}

/** Sends one step to the server. Returns the refusal message, or null. */
const send = (path: string, body?: unknown): Promise<string | null> =>
  api(path, { method: "POST", ...(body === undefined ? {} : { body: JSON.stringify(body) }) }).then(() => null, message);

export const requestSoftware = (input: { requester_id: string; software: string; reason: string }) => send("/it/software-requests", input);
export const decideSoftware = (id: string, approve: boolean) => send(`/it/software-requests/${encodeURIComponent(id)}/decision`, { approve });
export const provisionSoftware = (id: string) => send(`/it/software-requests/${encodeURIComponent(id)}/provision`);
export const publishITPolicy = (input: { name: string; version: string; effective_on: string; body: string }) => send("/it/policies", input);
/** For the person signed in: nobody acknowledges for someone else. */
export const acknowledgeITPolicy = (id: string) => send(`/it/policies/${encodeURIComponent(id)}/acknowledge`);
