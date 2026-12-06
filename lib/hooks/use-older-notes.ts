"use client";

import * as React from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";

/** One page of notes, as the API gives it (crm/notes.py PAGE). */
export const NOTES_PAGE = 50;

/** The after_id for the page past these rows, or null when they were the last page. */
export function notesCursor(rows: { id: string }[] | undefined, pageSize = NOTES_PAGE): string | null {
  return rows && rows.length === pageSize ? rows[rows.length - 1].id : null;
}

/**
 * Notes older than a record's first page, read on demand with the API's after_id cursor (the
 * customer, lead and deal pages share it). When the first page changes (a note added, a reload),
 * what was loaded past it is dropped, so nothing shows twice.
 */
export function useOlderNotes<T extends { id: string }>(path: string, after: string | null, pageSize = NOTES_PAGE) {
  const key = `${path}|${after ?? ""}`;
  const [state, setState] = React.useState<{ key: string; rows: T[]; next: string | null }>({ key, rows: [], next: after });
  const [loading, setLoading] = React.useState(false);
  const current = state.key === key ? state : { key, rows: [] as T[], next: after };

  async function loadOlder() {
    if (!current.next || loading) return;
    setLoading(true);
    try {
      const page = await api<T[]>(`${path}?limit=${pageSize}&after_id=${current.next}`);
      setState({ key, rows: [...current.rows, ...page], next: notesCursor(page, pageSize) });
    } catch (error) {
      toast.error(message(error));
    } finally {
      setLoading(false);
    }
  }

  return { older: current.rows, hasOlder: current.next !== null, loading, loadOlder };
}
